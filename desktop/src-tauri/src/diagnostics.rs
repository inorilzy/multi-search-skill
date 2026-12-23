use crate::user_path::PathStore;
use serde::Serialize;
use std::{collections::BTreeMap, path::PathBuf, sync::Arc};

/// Explicit system boundary: production snapshots the environment; tests supply a disposable one.
#[derive(Clone)]
pub struct RuntimeEnvironment {
    pub app_path: Vec<PathBuf>,
    pub user_path: Vec<PathBuf>,
    pub variables: BTreeMap<String, String>,
    pub cwd: PathBuf,
}

#[derive(Clone, Serialize)]
#[cfg_attr(feature = "ts", derive(ts_rs::TS))]
#[cfg_attr(feature = "ts", ts(export_to = "types.d.ts"))]
pub struct Discovery {
    /// One of `ready`, `missing`, `not_executable`, `version_failed`, `unavailable`, or a new value added later; UI must fall back to a raw string.
    pub status: String,
    pub path: Option<String>,
    pub version: Option<String>,
    pub reason: String,
}

#[derive(Clone, Serialize)]
#[cfg_attr(feature = "ts", derive(ts_rs::TS))]
#[cfg_attr(feature = "ts", ts(export_to = "types.d.ts"))]
pub struct CliStatus {
    pub app: Discovery,
    pub user: Discovery,
    pub restart_required: bool,
    /// The CLI the desktop itself will run for searches and tests: the verified managed
    /// install first, then the app PATH, then the fresh user PATH. The UI enables actions from this
    /// row only, so its ready state always matches what will actually execute.
    pub execution: Discovery,
    /// True when `execution` is the verified managed install.
    pub managed: bool,
}

/// The CLI's file name on this platform. The managed bundle ships a Windows executable; on Unix
/// the same CLI is installed as a plain `multi-search` script, so discovery must look for that.
pub const CLI_FILE_NAME: &str = if cfg!(windows) { "multi-search.exe" } else { "multi-search" };

/// Store text → PATH entries: `%VAR%` expansion is a registry concept and
/// applies only on Windows; POSIX profile values are already literal paths.
#[cfg(windows)]
fn expand_path_value(text: &str, variables: &BTreeMap<String, String>) -> String {
    crate::windows_util::expand(text, variables)
}
#[cfg(not(windows))]
fn expand_path_value(text: &str, _variables: &BTreeMap<String, String>) -> String {
    text.to_string()
}

fn find_cli(paths: &[PathBuf]) -> Option<PathBuf> {
    paths
        .iter()
        .filter(|p| p.is_absolute())
        .map(|p| p.join(CLI_FILE_NAME))
        .find(|p| p.is_file())
}

/// Selects the ready CLI that Skill install, status, and update should check.
///
/// Prefers the user PATH row so platforms with PATH registration (and Linux users who already
/// have a CLI on PATH) validate the executable their host shell will run. Only when no
/// user-PATH registration backend is readable (Linux, or an unsupported macOS shell) may a
/// verified, ready managed CLI stand in so install, status, and update stay consistent.
pub(crate) fn select_skill_cli(
    status: &CliStatus,
    user_path_store_readable: bool,
) -> Option<&Discovery> {
    let ready = |row: &Discovery| {
        row.status == "ready" && row.path.as_deref().is_some_and(|path| !path.is_empty())
    };
    if ready(&status.user) {
        Some(&status.user)
    } else if status.managed && ready(&status.execution) && !user_path_store_readable {
        Some(&status.execution)
    } else {
        None
    }
}

/// CLI discovery and execution-path selection. Stateless: every method takes
/// the environment it should inspect, so this domain owns no shared state.
pub(crate) struct CliDiscovery<'a> {
    pub(crate) environment: &'a RuntimeEnvironment,
    pub(crate) user_path_store: Option<&'a Arc<dyn PathStore>>,
    /// The verified managed install, when this tool installed one. Discovery never accepts a
    /// caller-supplied executable: the frontend cannot pick a program.
    pub(crate) managed: Option<PathBuf>,
    /// Shared answer of `execution_path`, so each CLI run does not first re-probe `--version`.
    pub(crate) execution_cache: Option<&'a crate::manager::ExecutionCache>,
}

impl<'a> CliDiscovery<'a> {
    pub(crate) fn new(
        environment: &'a RuntimeEnvironment,
        user_path_store: Option<&'a Arc<dyn PathStore>>,
        managed: Option<PathBuf>,
    ) -> Self {
        Self {
            environment,
            user_path_store,
            managed,
            execution_cache: None,
        }
    }

    /// Discovery never takes a caller-supplied executable: the UI can only observe the managed
    /// install and what the app and user PATH resolve to.
    pub(crate) fn detect(&self) -> CliStatus {
        let secrets = crate::redaction::secrets(self.environment);
        let store_readable = self.user_path_store_readable();
        let paths = self.current_user_paths();
        let mut user_environment = self.environment.clone();
        if let Ok(path) = std::env::join_paths(&paths) {
            user_environment
                .variables
                .insert("PATH".into(), path.to_string_lossy().into_owned());
        }
        let app_path = find_cli(&self.environment.app_path);
        let user_path = find_cli(&paths);
        let managed_path = match &self.managed {
            Some(path) if path.is_file() => Some(path.clone()),
            _ => None,
        };
        // Each `--version` probe starts a Python runtime (~0.3 s). The app, user and managed
        // rows usually name the same executable, so probe each distinct file once, and run
        // the distinct ones in parallel instead of one after another.
        let user_discovery = CliDiscovery::new(&user_environment, None, None);
        let (app, mut user, managed_probe) = std::thread::scope(|scope| {
            let app_task = scope.spawn(|| self.probe(app_path.clone(), &secrets));
            let user_task = (user_path != app_path)
                .then(|| scope.spawn(|| user_discovery.probe(user_path.clone(), &secrets)));
            let managed_task = managed_path
                .as_ref()
                .filter(|path| Some(*path) != app_path.as_ref() && Some(*path) != user_path.as_ref())
                .map(|path| scope.spawn(|| self.probe(Some(path.clone()), &secrets)));
            let app = app_task.join().expect("app probe thread");
            let user = match user_task {
                Some(task) => task.join().expect("user probe thread"),
                None => app.clone(),
            };
            let managed = managed_task.map(|task| task.join().expect("managed probe thread"));
            (app, user, managed)
        });
        // Truthful labelling: this row reflects the *registered* PATH entry,
        // not an executed login shell (which could run arbitrary config).
        // A shell we cannot inspect may still resolve differently — say so
        // instead of implying we verified the user's interactive PATH.
        if store_readable && user.status == "ready" {
            user.reason = "反映已注册的用户 PATH 配置块；未执行登录 Shell 验证。\
                若交互终端结果不同，请检查是否存在其他 PATH 配置。"
                .into();
        }
        let restart_required = app.status != "ready" && user.status == "ready";
        let (execution, managed) = match &managed_path {
            // A verified managed install always wins, so a same-named file earlier on PATH
            // cannot shadow it.
            Some(path) => {
                let probed = managed_probe.unwrap_or_else(|| {
                    if Some(path) == app_path.as_ref() { app.clone() } else { user.clone() }
                });
                (probed, true)
            }
            None if app.status == "ready" => (app.clone(), false),
            None if user.status == "ready" => (user.clone(), false),
            None => (app.clone(), false),
        };
        CliStatus {
            app,
            user,
            restart_required,
            execution,
            managed,
        }
    }

    /// Core's own per-provider credential-source report (`doctor --format json`).
    ///
    /// The credential page displays this answer instead of re-deriving the
    /// effective source; the same Core code loads keys for a real search, so the
    /// UI, `doctor`, and `search` cannot disagree. An empty map (CLI missing,
    /// timeout, or CLI without `--format json`) makes callers show `unavailable`
    /// rather than a locally guessed source.
    #[cfg_attr(not(feature = "native-window"), allow(dead_code))]
    pub(crate) fn key_sources(
        &self,
    ) -> BTreeMap<String, crate::credential_commands::CoreKeySource> {
        let Ok(cli) = self.execution_path() else {
            return BTreeMap::new();
        };
        let args = ["doctor", "--format", "json"].map(str::to_string);
        // Forward the same provider key variables the desktop sees, so Core's
        // `env` rows match what this process would load. Values stay in the child
        // environment (never argv) and doctor prints booleans only.
        let names: Vec<String> = crate::source_catalog::catalog()
            .env
            .providers
            .values()
            .flatten()
            .cloned()
            .collect();
        let credentials: Vec<&str> = names.iter().map(String::as_str).collect();
        let Ok(output) = crate::process::bounded_with(
            &cli,
            &args,
            self.environment,
            &credentials,
            std::time::Duration::from_secs(10),
        ) else {
            return BTreeMap::new();
        };
        if output.timed_out {
            return BTreeMap::new();
        }
        serde_json::from_str::<serde_json::Value>(&output.stdout)
            .map(|payload| crate::credential_commands::core_key_sources(&payload))
            .unwrap_or_default()
    }

    /// The executable every UI-triggered CLI run uses. Never chosen by the frontend.
    ///
    /// A ready answer is reused while the same managed install is selected and the file is still
    /// there; a failure is never reused, so a fixed CLI is picked up on the next call.
    pub(crate) fn execution_path(&self) -> Result<PathBuf, String> {
        let Some(cache) = self.execution_cache else {
            return Self::selected_path(self.detect().execution);
        };
        cache
            .get_checked_or(
                || Self::selected_path(self.detect().execution).map(|path| (self.managed.clone(), path)),
                Result::is_ok,
                |cached| matches!(cached, Ok((managed, path)) if *managed == self.managed && path.is_file()),
            )
            .map(|(_, path)| path)
    }

    /// Remember the execution row of a fresh `detect`, so the next CLI run need not probe again.
    pub(crate) fn remember_execution(&self, status: &CliStatus) {
        if let (Some(cache), Ok(path)) = (self.execution_cache, Self::selected_path(status.execution.clone())) {
            cache.put(Ok((self.managed.clone(), path)));
        }
    }

    fn selected_path(selected: Discovery) -> Result<PathBuf, String> {
        if selected.status != "ready" {
            return Err(selected.reason);
        }
        selected
            .path
            .map(PathBuf::from)
            .ok_or_else(|| "CLI 路径不可用".into())
    }

    /// Selects the CLI for Skill install, status, and update compatibility checks.
    ///
    /// Returns the selected ready `Discovery`, or the user row's status when no eligible CLI is
    /// available.
    pub(crate) fn skill_cli(&self) -> Result<Discovery, String> {
        let status = self.detect();
        select_skill_cli(&status, self.user_path_store_readable())
            .cloned()
            .ok_or(status.user.status)
    }

    /// Whether the connected user-PATH store can be read. Linux attaches an unsupported store
    /// because it has no registration backend; discovery then falls back to the process PATH.
    pub(crate) fn user_path_store_readable(&self) -> bool {
        self.user_path_store
            .as_ref()
            .is_some_and(|store| store.read().is_ok())
    }

    pub(crate) fn current_user_paths(&self) -> Vec<PathBuf> {
        let Some(store) = self.user_path_store else {
            return self.environment.user_path.clone();
        };
        let Ok(value) = store.read() else {
            return self.environment.user_path.clone();
        };
        let mut paths = self.environment.user_path.clone();
        // The production base is the machine PATH, not a stale snapshot of the user's PATH.
        // Registry values may carry `%VAR%` on Windows; POSIX profile entries are literal.
        let text = expand_path_value(&value.text, &self.environment.variables);
        paths.extend(std::env::split_paths(&text));
        paths
    }

    fn probe(&self, path: Option<PathBuf>, secrets: &[String]) -> Discovery {
        let Some(path) = path else {
            return Discovery {
                status: "missing".into(),
                path: None,
                version: None,
                reason: format!("当前环境的 PATH 中未找到 {CLI_FILE_NAME}"),
            };
        };
        let mut result = Discovery {
            status: "unavailable".into(),
            path: Some(path.to_string_lossy().into_owned()),
            version: None,
            reason: String::new(),
        };
        if !path.is_absolute()
            || path
                .file_name()
                .and_then(|n| n.to_str())
                .map(|s| s.eq_ignore_ascii_case(CLI_FILE_NAME))
                != Some(true)
        {
            result.reason = format!("请选择 {CLI_FILE_NAME} 的绝对路径");
            return result;
        }
        match crate::process::bounded(
            &path,
            &["--version".into()],
            self.environment,
            std::time::Duration::from_secs(3),
        ) {
            Err(error) => {
                result.status = "not_executable".into();
                result.reason = format!("已找到 CLI，但无法启动：{error}。请检查文件权限与运行时是否完整。");
            }
            Ok(output) => {
                let version = output
                    .stdout
                    .trim()
                    .strip_prefix("multi-search ")
                    .map(str::to_string);
                if !output.timed_out
                    && output.code == Some(0)
                    && version.as_ref().is_some_and(|s| {
                        !s.is_empty() && s.len() < 80 && !s.contains(char::is_whitespace)
                    })
                {
                    result.status = "ready".into();
                    result.version = version.map(|value| crate::redaction::scrub(&value, secrets));
                } else {
                    result.status = "version_failed".into();
                    result.reason = if output.timed_out {
                        "已找到 CLI，但版本检查超过 3 秒。请检查 CLI 运行时，或更新 CLI 后重新检测。".into()
                    } else {
                        let detail = crate::redaction::scrub(output.stderr.trim(), secrets);
                        let detail: String = detail.chars().take(400).collect();
                        format!(
                            "已找到 CLI，但 --version 未返回有效版本（退出码 {}）。请更新 CLI 后重新检测。{}",
                            output.code.map(|code| code.to_string()).unwrap_or_else(|| "未知".into()),
                            if detail.is_empty() { String::new() } else { format!("\n{detail}") },
                        )
                    };
                }
            }
        }
        result
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn row(status: &str, path: Option<&str>) -> Discovery {
        Discovery {
            status: status.into(),
            path: path.map(str::to_string),
            version: (status == "ready").then(|| "0.4.3".into()),
            reason: String::new(),
        }
    }

    fn status(user: Discovery, execution: Discovery, managed: bool) -> CliStatus {
        CliStatus {
            app: row("missing", None),
            user,
            restart_required: false,
            execution,
            managed,
        }
    }

    #[test]
    fn select_skill_cli_prefers_ready_user_path_over_managed_cli() {
        let cli_status = status(
            row("ready", Some("/usr/local/bin/multi-search")),
            row("ready", Some("/home/u/.local/share/MultiSearch/cli/bin/multi-search")),
            true,
        );
        for store_readable in [false, true] {
            let selected = select_skill_cli(&cli_status, store_readable)
                .expect("ready user PATH CLI must be selected");
            assert_eq!(
                selected.path.as_deref(),
                Some("/usr/local/bin/multi-search")
            );
        }
    }

    #[test]
    fn select_skill_cli_falls_back_to_managed_execution_only_when_store_unreadable() {
        let cli_status = status(
            row("missing", None),
            row("ready", Some("/home/u/.local/share/MultiSearch/cli/bin/multi-search")),
            true,
        );
        let selected = select_skill_cli(&cli_status, false)
            .expect("unreadable user PATH store must allow verified managed CLI");
        assert_eq!(
            selected.path.as_deref(),
            Some("/home/u/.local/share/MultiSearch/cli/bin/multi-search")
        );
        assert!(
            select_skill_cli(&cli_status, true).is_none(),
            "readable user PATH store must still require user PATH registration"
        );
    }

    #[test]
    fn select_skill_cli_rejects_unmanaged_execution_fallback() {
        let cli_status = status(
            row("missing", None),
            row("ready", Some("/app/bin/multi-search")),
            false,
        );
        assert!(select_skill_cli(&cli_status, false).is_none());
        assert!(select_skill_cli(&cli_status, true).is_none());
    }

    #[test]
    fn select_skill_cli_rejects_unready_managed_cli_and_empty_paths() {
        for bad_status in ["missing", "not_executable", "version_failed", "unavailable"] {
            let cli_status = status(
                row("missing", None),
                row(
                    bad_status,
                    Some("/home/u/.local/share/MultiSearch/cli/bin/multi-search"),
                ),
                true,
            );
            assert!(
                select_skill_cli(&cli_status, false).is_none(),
                "managed status {bad_status} must not be selected"
            );
        }
        let empty_user = status(
            row("ready", Some("")),
            row("ready", Some("/home/u/.local/share/MultiSearch/cli/bin/multi-search")),
            true,
        );
        assert_eq!(
            select_skill_cli(&empty_user, false).and_then(|d| d.path.as_deref()),
            Some("/home/u/.local/share/MultiSearch/cli/bin/multi-search")
        );
        let missing_exec_path = status(row("missing", None), row("ready", None), true);
        assert!(select_skill_cli(&missing_exec_path, false).is_none());
    }

    #[test]
    fn select_skill_cli_falls_back_when_user_path_cli_failed_version_check() {
        let cli_status = status(
            row("version_failed", Some("/usr/local/bin/multi-search")),
            row("ready", Some("/home/u/.local/share/MultiSearch/cli/bin/multi-search")),
            true,
        );
        assert_eq!(
            select_skill_cli(&cli_status, false).and_then(|d| d.path.as_deref()),
            Some("/home/u/.local/share/MultiSearch/cli/bin/multi-search")
        );
        assert!(select_skill_cli(&cli_status, true).is_none());
    }
}
