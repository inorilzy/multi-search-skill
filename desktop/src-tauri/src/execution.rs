use crate::diagnostics::CliDiscovery;
use crate::install::InstallManager;
use crate::{process::OwnedProcess, provider, RuntimeEnvironment};
use std::sync::atomic::{AtomicBool, AtomicU64};
use std::sync::Arc as StdArc;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::{
    sync::{Arc, Mutex},
    thread,
    time::{Duration, Instant},
};

#[derive(Clone, Deserialize)]
#[cfg_attr(feature = "ts", derive(ts_rs::TS))]
#[cfg_attr(feature = "ts", ts(export_to = "types.d.ts"))]
pub struct SearchOptions {
    pub query: String,
    pub route: String,
    pub sources: Vec<String>,
    pub timeout: u32,
}
/// Whether `name` may be passed to CLI `--source`. The allowlist is the union
/// of every canonical source, its `cli_source` spelling, and its registered
/// aliases — all derived from `provider::PROVIDERS`. Mirrors the Python
/// `ALL_SOURCE_NAMES` ∪ `SOURCE_ALIASES` set; a contract test asserts parity.
pub(crate) fn is_allowed_source(name: &str) -> bool {
    provider::is_allowed_source(name)
}

/// The CLI accepts integer strings as well as numeric scrape_timeout values.
/// This fallback is used only with a CLI predating search_stage_budgets.
pub(crate) fn body_timeout(value: Option<&Value>) -> u64 {
    match value {
        Some(Value::String(s)) => s.trim().parse::<i64>().ok().map(|v| v.max(0) as u64),
        Some(Value::Number(n)) => n.as_f64().map(|v| v as u64),
        Some(Value::Bool(b)) => Some(u64::from(*b)),
        _ => None,
    }
    .unwrap_or(60)
}

/// --timeout bounds retrieval, not the whole process. Prefer the CLI's own resolved
/// budgets (including CLI-only config). Keep the original startup/exit allowance.
fn search_watchdog(search: u32, doctor: &Value, fallback_rerank: u32, fallback_fetch: u64) -> Duration {
    let budgets = &doctor["search_stage_budgets"];
    let rerank = budgets["rerank_s"]
        .as_f64()
        .filter(|s| (0.0..=60.0).contains(s))
        .map(|s| s.ceil() as u64)
        .unwrap_or(u64::from(fallback_rerank));
    let fetch = budgets["fetch_s"].as_u64().unwrap_or(fallback_fetch);
    Duration::from_secs((u64::from(search) + rerank + 10).saturating_add(fetch))
}

#[cfg(test)]
mod watchdog_tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn process_budget_includes_serial_stages_after_retrieval() {
        let doctor = json!({"search_stage_budgets": {"rerank_s": 12.5, "fetch_s": 95}});
        assert_eq!(search_watchdog(5, &doctor, 0, 60).as_secs(), 123);
        let disabled = json!({"search_stage_budgets": {"rerank_s": 0, "fetch_s": 0}});
        assert_eq!(search_watchdog(5, &disabled, 10, 60).as_secs(), 15);
    }

    #[test]
    fn older_cli_still_has_time_for_default_and_custom_fetch_budgets() {
        let old = json!({});
        assert_eq!(search_watchdog(5, &old, 0, body_timeout(None)).as_secs(), 75);
        let custom = body_timeout(Some(&json!("120")));
        assert_eq!(search_watchdog(5, &old, 30, custom).as_secs(), 165);
        assert_eq!(body_timeout(Some(&json!(-1))), 0);
        assert_eq!(search_watchdog(90, &old, 60, u64::MAX).as_secs(), u64::MAX);
    }
}

/// Keys the CLI's body-fetch stage may use for any search (Jina reader plus the scrape backends).
const FETCH_CREDENTIALS: &[&str] = &[
    "JINA_API_KEY", "JINA_KEY", "EXA_API_KEY", "FIRECRAWL_API_KEY", "TAVILY_API_KEY",
];

/// Credential variable names one search may receive: the selected sources' own keys (or the
/// route's sources from the current settings when none are selected) plus the fetch-stage keys.
/// Model reranking also needs its key. Every other key stays out of the child environment.
/// Route members come from the settings view (not the compiled catalog's routes) so custom routes
/// and built-in routes whose sources were edited pass the keys of the sources the CLI will run.
pub(crate) fn search_credentials(
    settings: &crate::settings::SettingsView,
    route: &str,
    sources: &[String],
) -> Vec<String> {
    let catalog = crate::source_catalog::catalog();
    let selected: Vec<String> = if sources.is_empty() {
        settings
            .routes
            .get(route)
            .map(|entry| entry.sources.clone())
            .unwrap_or_default()
    } else {
        sources
            .iter()
            .filter_map(|name| catalog.source(name))
            .map(|entry| entry.name.clone())
            .collect()
    };
    let mut names: Vec<String> = FETCH_CREDENTIALS.iter().map(|name| (*name).to_string()).collect();
    for source in selected {
        if source == "twitter" {
            names.push("TWITTER_COOKIES_PATH".into());
        }
        if let Some(entry) = catalog.source(&source) {
            names.extend(entry.env.iter().cloned());
        }
    }
    if settings.ranking.mode == "rrf_model" {
        names.push(crate::settings::SYSTEMONE_KEY_ENV.into());
    }
    names.sort_unstable();
    names.dedup();
    names
}

#[derive(Clone, Serialize)]
#[cfg_attr(feature = "ts", derive(ts_rs::TS))]
#[cfg_attr(feature = "ts", ts(export_to = "types.d.ts"))]
pub struct ExecutionStatus {
    pub id: u64,
    /// One of `running`, `success`, `empty`, `partial`, `failed`, `cancelled`, `timed_out`, or a new value added later; UI must fall back to a raw string.
    pub status: String,
    pub exit_code: Option<i32>,
    pub payload: Option<Value>,
    pub error: String,
    /// Stage events (`@@progress` lines) in arrival order; empty for a CLI without the protocol.
    pub progress: Vec<Value>,
}

/// Line prefix of the CLI progress protocol (`multi_search_mcp.src.support.debug_log`).
pub(crate) const PROGRESS_PREFIX: &str = "@@progress ";
/// Mirrors the CLI's own cap so a misbehaving child cannot grow the poll payload without bound.
const PROGRESS_LIMIT: usize = 2_000;

/// Parse progress events out of stderr lines. Every other line is returned as ordinary stderr.
pub(crate) fn split_progress(lines: &[String], secrets: &[String]) -> (Vec<Value>, Vec<String>) {
    let mut events = Vec::new();
    let mut rest = Vec::new();
    for line in lines {
        match line.strip_prefix(PROGRESS_PREFIX) {
            Some(json) => {
                if let Ok(mut value) = serde_json::from_str::<Value>(json) {
                    if value.is_object() {
                        crate::redaction::scrub_json(&mut value, secrets);
                        events.push(value);
                    }
                }
            }
            None => rest.push(line.clone()),
        }
    }
    (events, rest)
}
pub(crate) struct Execution {
    pub state: ExecutionStatus,
    process: Option<OwnedProcess>,
    started: Instant,
    timeout: Duration,
    secrets: Vec<String>,
    stderr_cursor: usize,
}

impl Execution {
    fn complete(&mut self, code: i32, output: crate::process::Output) {
        self.state.exit_code = Some(code);
        if output.truncated {
            self.state.status = "failed".into();
            self.state.error = "CLI 输出超过 4 MiB 上限，已被截断".into();
            return;
        }
        match serde_json::from_str::<Value>(&output.stdout) {
            Ok(mut payload) if payload.is_object() => {
                crate::redaction::scrub_json(&mut payload, &self.secrets);
                let outcome = payload["outcome"].as_str().unwrap_or("failed");
                self.state.status = if code != 0 {
                    "failed"
                } else if ["success", "empty", "partial"].contains(&outcome) {
                    outcome
                } else {
                    "failed"
                }
                .into();
                self.state.payload = Some(payload);
            }
            _ => {
                self.state.status = "failed".into();
                self.state.error = "CLI 未返回有效的 JSON 结果".into();
            }
        }
        // The finished stderr is authoritative: it also holds lines the poll loop had not read.
        let lines: Vec<String> = output.stderr.lines().map(str::to_string).collect();
        let (events, rest) = split_progress(&lines, &self.secrets);
        if !events.is_empty() {
            self.state.progress = events.into_iter().take(PROGRESS_LIMIT).collect();
        }
        let stderr = rest.join("\n");
        if !stderr.trim().is_empty() {
            self.state.error = crate::redaction::scrub(&stderr, &self.secrets);
        }
    }
}
/// Shared execution state owned by `DesktopManager` (the slot, id counter and
/// closed flag). The manager itself lives in `manager.rs`; this type only
/// holds the state its methods need.
pub(crate) struct ExecutionManager<'a> {
    pub(crate) environment: &'a RuntimeEnvironment,
    pub(crate) execution_slot: &'a Mutex<Option<StdArc<Mutex<Execution>>>>,
    pub(crate) next_id: &'a AtomicU64,
    pub(crate) closed: &'a AtomicBool,
    pub(crate) discovery: CliDiscovery<'a>,
    #[allow(dead_code)]
    pub(crate) install: InstallManager<'a>,
}

impl ExecutionManager<'_> {
    pub fn start_search(&self, mut options: SearchOptions) -> Result<u64, String> {
        if self.closed.load(std::sync::atomic::Ordering::Acquire) {
            return Err("桌面管理器已关闭".into());
        }
        if options.query.trim().is_empty()
            || options.query.len() > 2000
            || options.query.contains('\0')
        {
            return Err("请输入 1 到 2000 字节的搜索词".into());
        }
        // `web` 继续作为内置 `default` 的兼容别名，但不能被定义为路由 ID。
        // 其他 ID 必须存在于 CLI 当前读取的配置中，既支持自定义分组，也避免任意路由参数。
        if options.route == "web" {
            options.route = "default".into();
        }
        let settings = crate::settings::view(&self.environment);
        // 可编辑范围与 CLI 最长路由默认值一致（`all=90`）；没有全局超时时，诊断页显式传入
        // 当前路由的精确预览值也接受。其他超出范围的值一律拒绝。
        let legacy_preview_timeout = !settings.timeout_configured
            && settings.effective_timeouts.get(&options.route) == Some(&options.timeout);
        if settings.status == "config_unreadable"
            || !settings.routes.contains_key(&options.route)
            || (!(crate::settings::TIMEOUT_MIN..=crate::settings::TIMEOUT_MAX).contains(&options.timeout)
                && !legacy_preview_timeout)
            || options.sources.len() > 16
            || options.sources.iter().any(|s| !is_allowed_source(s))
        {
            return Err("不支持的搜索选项".into());
        }
        // Never a caller-supplied executable: discovery resolves the managed install, then PATH.
        let cli = self.discovery.execution_path()?;
        let doctor = crate::credential_commands::storage_cli_doctor(self.environment, &cli)?;
        let progress = crate::credential_commands::supports_search_progress(&doctor);
        let fallback_rerank = if settings.ranking.mode == "rrf_model" {
            settings.ranking.rerank_timeout
        } else {
            0
        };
        let timeout = search_watchdog(options.timeout, &doctor, fallback_rerank, settings.scrape_timeout);
        let mut slot = self
            .execution_slot
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner);
        if self.closed.load(std::sync::atomic::Ordering::Acquire) {
            return Err("桌面管理器已关闭".into());
        }
        if slot
            .as_ref()
            .is_some_and(|s| s.lock().unwrap_or_else(std::sync::PoisonError::into_inner).state.status == "running")
        {
            return Err("已有测试搜索正在运行".into());
        }
        let credentials = search_credentials(&settings, &options.route, &options.sources);
        let credential_names: Vec<&str> = credentials.iter().map(String::as_str).collect();
        let id = self
            .next_id
            .fetch_add(1, std::sync::atomic::Ordering::Relaxed);
        let mut args = vec![
            "search".into(),
            format!("--route={}", options.route),
            "--timeout".into(),
            options.timeout.to_string(),
            "--format".into(),
            "json".into(),
        ];
        if progress {
            args.push("--progress-events".into());
        }
        for source in options.sources {
            args.push("--source".into());
            args.push(source);
        }
        args.push("--".into());
        args.push(options.query);
        let process = OwnedProcess::spawn(&cli, &args, &self.environment, &credential_names)
            .map_err(|_| "无法启动 CLI")?;
        let execution = Arc::new(Mutex::new(Execution {
            state: ExecutionStatus {
                id,
                status: "running".into(),
                exit_code: None,
                payload: None,
                error: String::new(),
                progress: Vec::new(),
            },
            process: Some(process),
            started: Instant::now(),
            timeout,
            secrets: crate::redaction::secrets(&self.environment),
            stderr_cursor: 0,
        }));
        *slot = Some(execution.clone());
        thread::spawn(move || loop {
            let mut run = execution.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
            if run.state.status != "running" { break; }
            let mut cursor = run.stderr_cursor;
            let Some(process) = run.process.as_mut() else {
                drop(run);
                thread::sleep(Duration::from_millis(10));
                continue;
            };
            let lines = process.take_stderr_lines(&mut cursor);
            let finished = process.poll();
            run.stderr_cursor = cursor;
            if !lines.is_empty() {
                let (events, _) = split_progress(&lines, &run.secrets);
                let room = PROGRESS_LIMIT.saturating_sub(run.state.progress.len());
                run.state.progress.extend(events.into_iter().take(room));
            }
            let timed_out = run.started.elapsed() >= run.timeout;
            if matches!(finished, Ok(None)) && !timed_out {
                drop(run);
                thread::sleep(Duration::from_millis(20));
                continue;
            }
            let code = finished.ok().flatten();
            let process = run.process.take().unwrap();
            drop(run); // wait/join must never hold the execution state lock.
            let output = process.finish(code, timed_out);
            let mut run = execution.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
            if let Some(code) = code { run.complete(code, output); }
            else {
                run.state.status = if timed_out { "timed_out" } else { "failed" }.into();
                run.state.error = if timed_out { "CLI 超过测试执行时限" } else { "无法读取 CLI 进程状态" }.into();
            }
            break;
        });
        Ok(id)
    }
    pub fn cancel_search(&self, id: u64) -> Result<ExecutionStatus, String> {
        let execution = self.execution_slot.lock().unwrap_or_else(std::sync::PoisonError::into_inner)
            .as_ref().cloned().ok_or("没有正在执行的搜索")?;
        loop {
            let mut run = execution.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
            if run.state.id != id { return Err("未知的执行".into()); }
            if run.state.status != "running" { return Ok(run.state.clone()); }
            let Some(mut process) = run.process.take() else {
                drop(run);
                thread::sleep(Duration::from_millis(10));
                continue;
            };
            let code = process.poll().ok().flatten();
            drop(run);
            let output = process.finish(code, false);
            let mut run = execution.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
            if let Some(code) = code { run.complete(code, output); }
            else { run.state.status = "cancelled".into(); }
            return Ok(run.state.clone());
        }
    }

    pub fn shutdown(&self) {
        self.closed.store(true, std::sync::atomic::Ordering::Release);
        let execution = self.execution_slot.lock().unwrap_or_else(std::sync::PoisonError::into_inner).as_ref().cloned();
        if let Some(execution) = execution {
            let id = execution.lock().unwrap_or_else(std::sync::PoisonError::into_inner).state.id;
            let _ = self.cancel_search(id);
        }
    }

    pub fn execution(&self, id: u64) -> Result<ExecutionStatus, String> {
        let slot = self
            .execution_slot
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner);
        let state = slot
            .as_ref()
            .ok_or("没有正在执行的搜索")?
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
            .state
            .clone();
        if state.id != id {
            return Err("未知的执行".into());
        }
        Ok(state)
    }
}
