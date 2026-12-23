use crate::diagnostics::CliDiscovery;
use crate::install::InstallManager;
use crate::{process::OwnedProcess, provider, RuntimeEnvironment};
use rusqlite::OptionalExtension;
use std::sync::atomic::{AtomicBool, AtomicU64};
use std::sync::Arc as StdArc;
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use std::{
    path::PathBuf,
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

/// Credentials the CLI's body-fetch stage may use when body fetching is enabled: generic scrape
/// backends plus platform scrapers (any non-Twitter source can return an X/Twitter URL that
/// dispatches to the Twitter platform scraper in `scrape_url_smart`).
const FETCH_CREDENTIALS: &[&str] = &[
    "JINA_API_KEY", "JINA_KEY", "EXA_API_KEY", "FIRECRAWL_API_KEY", "TAVILY_API_KEY",
    "TWITTER_COOKIES_PATH",
];

/// Credential variable names one search may receive: the selected sources' own keys (or the
/// route's sources from the current settings when none are selected), fetch-stage credentials
/// only when body fetching is enabled, and the model-reranking key only when enabled. Every other
/// key stays out of the child environment.
/// Route members come from the settings view (not the compiled catalog's routes) so custom routes
/// and built-in routes whose sources were edited pass the keys of the sources the CLI will run.
pub(crate) fn search_credentials(
    settings: &crate::settings::SettingsView,
    route: &str,
    sources: &[String],
    body_fetch_enabled: bool,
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
    let mut names: Vec<String> = if body_fetch_enabled {
        FETCH_CREDENTIALS.iter().map(|name| (*name).to_string()).collect()
    } else {
        Vec::new()
    };
    for source in selected {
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

/// Default body-fetch stage timeout in `multi_search_mcp/src/search_web.py` (`scrape_timeout`).
const DEFAULT_SCRAPE_TIMEOUT_SECS: u64 = 60;
/// Cap on config-supplied `scrape_timeout` so an oversized setting keeps the watchdog bounded.
const MAX_SCRAPE_TIMEOUT_SECS: u64 = 300;
/// Default model-rerank stage timeout in `multi_search_mcp/src/search/rerank.py`.
const DEFAULT_RERANK_TIMEOUT_SECS: u64 = 10;
/// Headroom for CLI process startup, config/keys loading, RRF fusion, and JSON output.
const STARTUP_OVERHEAD_SECS: u64 = 10;
/// Hard ceiling for the desktop search watchdog across all CLI stages combined.
const MAX_SEARCH_EXECUTION_TIMEOUT_SECS: u64 = 600;

/// Calibrated desktop watchdog budget for `multi-search search` (search + optional rerank +
/// body fetch + startup/teardown headroom), bounded against numeric overflow and runaway configs.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(crate) struct SearchTimeoutBudget {
    pub(crate) search_secs: u64,
    pub(crate) rerank_secs: u64,
    pub(crate) fetch_secs: u64,
    pub(crate) overhead_secs: u64,
    pub(crate) total_secs: u64,
}

impl SearchTimeoutBudget {
    pub(crate) fn compute(search_timeout: u32, rerank_timeout: u64, fetch_timeout: u64) -> Self {
        let search_secs = u64::from(search_timeout);
        let rerank_secs = rerank_timeout.min(u64::from(crate::settings::RANKING_RERANK_TIMEOUT_MAX));
        let fetch_secs = fetch_timeout.min(MAX_SCRAPE_TIMEOUT_SECS);
        let overhead_secs = STARTUP_OVERHEAD_SECS;
        let total_secs = search_secs
            .saturating_add(rerank_secs)
            .saturating_add(fetch_secs)
            .saturating_add(overhead_secs)
            .min(MAX_SEARCH_EXECUTION_TIMEOUT_SECS);
        Self {
            search_secs,
            rerank_secs,
            fetch_secs,
            overhead_secs,
            total_secs,
        }
    }

    pub(crate) fn duration(self) -> Duration {
        Duration::from_secs(self.total_secs)
    }
}

pub(crate) fn expand_tilde(raw: &str, environment: &RuntimeEnvironment) -> PathBuf {
    if raw == "~" {
        if let Some(home) = crate::config_db::home_directory(&environment.variables) {
            return home;
        }
    } else if let Some(rest) = raw.strip_prefix("~/").or_else(|| raw.strip_prefix("~\\")) {
        if let Some(home) = crate::config_db::home_directory(&environment.variables) {
            return home.join(rest);
        }
    }
    PathBuf::from(raw)
}

fn read_json_object_file(path: &std::path::Path) -> Option<Map<String, Value>> {
    let text = std::fs::read_to_string(path).ok()?;
    let text = text.trim_start_matches('\u{feff}');
    match serde_json::from_str::<Value>(text).ok()? {
        Value::Object(map) => Some(map),
        _ => None,
    }
}

/// Read the active CLI config object following `multi_search_mcp/src/support/config.py` precedence:
/// 1. `MULTI_SEARCH_CONFIG` explicit JSON file,
/// 2. `config.sqlite` (`settings` row, if already present — never creating a new DB),
/// 3. `~/.multi-search/multi-search-config.json` user JSON config,
/// 4. empty object (CLI defaults).
fn effective_cli_config(environment: &RuntimeEnvironment) -> Map<String, Value> {
    if let Some(env_path) = environment
        .variables
        .get(crate::settings::CLI_CONFIG_ENV)
        .filter(|value| !value.is_empty())
    {
        return read_json_object_file(&expand_tilde(env_path, environment)).unwrap_or_default();
    }
    if let Some(db_path) = crate::config_db::path(&environment.variables) {
        if db_path.exists() {
            if let Ok(connection) = crate::config_db::open(&db_path) {
                let row: Option<String> = connection
                    .query_row("SELECT data FROM settings WHERE id=1", [], |r| r.get(0))
                    .optional()
                    .ok()
                    .flatten();
                if let Some(text) = row {
                    return match serde_json::from_str::<Value>(&text) {
                        Ok(Value::Object(map)) => map,
                        _ => Map::new(),
                    };
                }
            } else {
                // An unreadable database fails closed in the CLI; do not fall through to JSON.
                return Map::new();
            }
        }
    }
    if let Some(user_path) = crate::settings::user_config_path(environment) {
        if user_path.exists() {
            return read_json_object_file(&user_path).unwrap_or_default();
        }
    }
    Map::new()
}

/// Mirror `RerankPolicy.from_config` (`multi_search_mcp/src/search/rerank.py`):
/// only a valid enabled `rrf_model` block incurs a rerank stage timeout.
fn configured_rerank_timeout(config: &Map<String, Value>) -> u64 {
    let Some(ranking) = config.get("ranking").and_then(Value::as_object) else {
        return 0;
    };
    if ranking.get("mode").and_then(Value::as_str) != Some("rrf_model") {
        return 0;
    }
    let has_base_url = ranking
        .get("base_url")
        .and_then(Value::as_str)
        .is_some_and(|s| !s.trim().is_empty() && s == s.trim() && (s.starts_with("http://") || s.starts_with("https://")));
    let has_model = ranking
        .get("model")
        .and_then(Value::as_str)
        .is_some_and(|s| !s.trim().is_empty() && s == s.trim());
    if !has_base_url || !has_model {
        return 0;
    }
    match ranking.get("rerank_timeout") {
        None => DEFAULT_RERANK_TIMEOUT_SECS,
        Some(Value::Number(number)) => {
            let Some(seconds) = number.as_f64() else {
                return 0;
            };
            let min = f64::from(crate::settings::RANKING_RERANK_TIMEOUT_MIN);
            let max = f64::from(crate::settings::RANKING_RERANK_TIMEOUT_MAX);
            if seconds.is_finite() && (min..=max).contains(&seconds) {
                seconds.ceil() as u64
            } else {
                0
            }
        }
        Some(_) => 0,
    }
}

/// Mirror `resolve_nonnegative(None, config, "scrape_timeout", 60)` (`search_web.py:86`)
/// with an upper cap so a huge configured integer stays bounded.
fn configured_scrape_timeout(config: &Map<String, Value>) -> u64 {
    match config.get("scrape_timeout") {
        None | Some(Value::Null) => DEFAULT_SCRAPE_TIMEOUT_SECS,
        Some(Value::Number(number)) => {
            if let Some(u) = number.as_u64() {
                u.min(MAX_SCRAPE_TIMEOUT_SECS)
            } else if let Some(i) = number.as_i64() {
                if i <= 0 {
                    0
                } else {
                    (i as u64).min(MAX_SCRAPE_TIMEOUT_SECS)
                }
            } else if let Some(f) = number.as_f64() {
                if !f.is_finite() || f <= 0.0 {
                    0
                } else {
                    f.min(MAX_SCRAPE_TIMEOUT_SECS as f64).ceil() as u64
                }
            } else if number.to_string().starts_with('-') {
                0
            } else {
                MAX_SCRAPE_TIMEOUT_SECS
            }
        }
        Some(Value::String(text)) => {
            let trimmed = text.trim();
            if let Ok(value) = trimmed.parse::<i128>() {
                if value <= 0 {
                    0
                } else {
                    (value as u64).min(MAX_SCRAPE_TIMEOUT_SECS)
                }
            } else {
                let digits = trimmed
                    .strip_prefix('+')
                    .or_else(|| trimmed.strip_prefix('-'))
                    .unwrap_or(trimmed);
                if !digits.is_empty() && digits.bytes().all(|b| b.is_ascii_digit()) {
                    if trimmed.starts_with('-') {
                        0
                    } else {
                        MAX_SCRAPE_TIMEOUT_SECS
                    }
                } else {
                    0
                }
            }
        }
        Some(Value::Bool(flag)) => u64::from(*flag),
        Some(_) => 0,
    }
}

pub(crate) fn search_timeout_budget(
    search_timeout: u32,
    environment: &RuntimeEnvironment,
) -> SearchTimeoutBudget {
    let config = effective_cli_config(environment);
    let rerank_secs = configured_rerank_timeout(&config);
    let fetch_secs = configured_scrape_timeout(&config);
    SearchTimeoutBudget::compute(search_timeout, rerank_secs, fetch_secs)
}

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
    pub fn start_search(&self, options: SearchOptions) -> Result<u64, String> {
        self.start_search_inner(options, None)
    }

    #[cfg(test)]
    pub(crate) fn start_search_with_timeout(
        &self,
        options: SearchOptions,
        timeout: Duration,
    ) -> Result<u64, String> {
        self.start_search_inner(options, Some(timeout))
    }

    fn start_search_inner(
        &self,
        mut options: SearchOptions,
        timeout_override: Option<Duration>,
    ) -> Result<u64, String> {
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
        let budget = search_timeout_budget(options.timeout, self.environment);
        let body_fetch_enabled = budget.fetch_secs > 0;
        let credentials =
            search_credentials(&settings, &options.route, &options.sources, body_fetch_enabled);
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
        let execution_timeout = timeout_override.unwrap_or_else(|| budget.duration());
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
            timeout: execution_timeout,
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
                let lines: Vec<String> = output.stderr.lines().map(str::to_string).collect();
                let (events, _) = split_progress(&lines, &run.secrets);
                if !events.is_empty() {
                    run.state.progress = events.into_iter().take(PROGRESS_LIMIT).collect();
                }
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

#[cfg(test)]
#[path = "../tests/m08_budget.rs"]
mod m08_budget;
