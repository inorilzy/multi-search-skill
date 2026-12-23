//! Structured dashboard IPC over the existing owned CLI login sessions. Core owns Chrome/CDP and
//! credential storage; native code retains only the provider's session id for polling/cancellation
//! and forwards scrubbed completion notices and path-conflict metadata to the UI.
use crate::{DesktopManager, OAuthLoginStatus, RuntimeEnvironment};
use serde::Serialize;
use std::{
    collections::BTreeMap,
    sync::{
        atomic::{AtomicBool, Ordering},
        Mutex,
    },
    time::Duration,
};

#[derive(Clone, Debug, Serialize, PartialEq, Eq)]
#[cfg_attr(feature = "ts", derive(ts_rs::TS))]
#[cfg_attr(feature = "ts", ts(export_to = "types.d.ts"))]
pub struct DashboardLoginResult {
    pub completed: bool,
    /// True when a higher-priority cookie path shadows the newly saved Chrome session.
    #[serde(skip_serializing_if = "Option::is_none")]
    #[cfg_attr(feature = "ts", ts(optional))]
    pub path_conflict: Option<bool>,
    /// Secret-scrubbed completion note from the CLI, when present.
    #[serde(skip_serializing_if = "Option::is_none")]
    #[cfg_attr(feature = "ts", ts(optional))]
    pub message: Option<String>,
    /// Active X credential source after login: `env`, `settings`, or `keys_file`.
    #[serde(skip_serializing_if = "Option::is_none")]
    #[cfg_attr(feature = "ts", ts(optional))]
    pub effective_source: Option<String>,
}

impl DashboardLoginResult {
    fn cancelled() -> Self {
        Self {
            completed: false,
            path_conflict: None,
            message: None,
            effective_source: None,
        }
    }
}

#[derive(Default)]
pub struct DashboardLogins {
    sessions: Mutex<BTreeMap<String, u64>>,
    closed: AtomicBool,
}

impl DashboardLogins {
    // Both IPC callers run on blocking workers; the UI thread never waits on a CLI process.
    pub fn login(&self, manager: &DesktopManager, provider: &str) -> Result<DashboardLoginResult, String> {
        let provider = crate::oauth_login::validate_chrome_provider(provider)?;
        let id = {
            let mut sessions = self
                .sessions
                .lock()
                .unwrap_or_else(std::sync::PoisonError::into_inner);
            if self.closed.load(Ordering::Acquire) {
                return Err("桌面管理器已关闭".into());
            }
            if sessions.contains_key(&provider) {
                return Err("此服务商已有 Chrome 登录正在进行".into());
            }
            // Keep cancellation ordered with startup, including managed-CLI discovery.
            let id = manager.chrome_login_start(&provider)?;
            sessions.insert(provider.clone(), id);
            id
        };
        let result = loop {
            if self.closed.load(Ordering::Acquire) {
                let _ = manager.oauth_login_cancel(id);
                break Ok(DashboardLoginResult::cancelled());
            }
            match manager.oauth_login_poll(id) {
                Ok(status) => {
                    if let Some(result) = terminal_result(&status, &manager.environment) {
                        break result;
                    }
                }
                Err(error) => break Err(error),
            }
            std::thread::sleep(Duration::from_millis(50));
        };
        let mut sessions = self
            .sessions
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner);
        if sessions.get(&provider) == Some(&id) {
            sessions.remove(&provider);
        }
        drop(sessions);
        if matches!(&result, Ok(outcome) if outcome.completed) {
            manager.invalidate_key_sources();
        }
        result
    }

    pub fn cancel(&self, manager: &DesktopManager, provider: &str) -> Result<(), String> {
        let provider = crate::oauth_login::validate_chrome_provider(provider)?;
        let sessions = self
            .sessions
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner);
        if let Some(id) = sessions.get(&provider) {
            manager.oauth_login_cancel(*id)?;
        }
        Ok(())
    }

    pub fn shutdown(&self) {
        self.closed.store(true, Ordering::Release);
        // Pollers exit/cancel their owned id. DesktopManager::shutdown also reaps the shared child.
    }
}

#[derive(Debug, PartialEq, Eq)]
enum TwitterSourceResolution {
    Env,
    Settings,
    UnreadableConfig,
    KeysFile,
}

fn resolve_twitter_source(environment: &RuntimeEnvironment) -> TwitterSourceResolution {
    if environment.variables.iter().any(|(name, value)| {
        name.eq_ignore_ascii_case("TWITTER_COOKIES_PATH") && !value.trim().is_empty()
    }) {
        return TwitterSourceResolution::Env;
    }
    let settings = crate::settings::view(environment);
    if settings
        .twitter_cookies_path
        .as_deref()
        .is_some_and(|path| !path.trim().is_empty())
    {
        return TwitterSourceResolution::Settings;
    }
    if settings.status == "config_unreadable" {
        return TwitterSourceResolution::UnreadableConfig;
    }
    TwitterSourceResolution::KeysFile
}

fn terminal_result(
    status: &OAuthLoginStatus,
    environment: &RuntimeEnvironment,
) -> Option<Result<DashboardLoginResult, String>> {
    match status.phase.as_str() {
        "starting" | "waiting" => None,
        "complete" => {
            if status.provider == "twitter" {
                let (path_conflict, effective_source) = match resolve_twitter_source(environment) {
                    TwitterSourceResolution::Env => (Some(true), Some("env".into())),
                    TwitterSourceResolution::Settings => (Some(true), Some("settings".into())),
                    TwitterSourceResolution::UnreadableConfig => (Some(true), None),
                    TwitterSourceResolution::KeysFile => {
                        if status.path_conflict == Some(true) {
                            (Some(true), None)
                        } else {
                            (Some(false), Some("keys_file".into()))
                        }
                    }
                };
                return Some(Ok(DashboardLoginResult {
                    completed: true,
                    path_conflict,
                    message: status.message.clone(),
                    effective_source,
                }));
            }
            Some(Ok(DashboardLoginResult {
                completed: true,
                path_conflict: status.path_conflict,
                message: status.message.clone(),
                effective_source: None,
            }))
        }
        "cancelled" => Some(Ok(DashboardLoginResult::cancelled())),
        "error" => Some(Err(status
            .message
            .clone()
            .unwrap_or_else(|| "Chrome 登录失败，请重试。".into()))),
        _ => Some(Err("CLI 返回了未知的 Chrome 登录状态。".into())),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn manager() -> DesktopManager {
        DesktopManager::new(crate::RuntimeEnvironment {
            app_path: vec![],
            user_path: vec![],
            variables: BTreeMap::new(),
            cwd: std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")),
        })
    }

    fn status(phase: &str) -> OAuthLoginStatus {
        OAuthLoginStatus {
            id: 1,
            provider: "brave".into(),
            phase: phase.into(),
            url: None,
            user_code: None,
            message: None,
            needs_search_key: None,
            path_conflict: None,
        }
    }

    #[test]
    fn completion_and_cancellation_preserve_structured_fields() {
        let env = manager().environment;
        assert_eq!(terminal_result(&status("starting"), &env), None);
        assert_eq!(terminal_result(&status("waiting"), &env), None);
        assert_eq!(
            terminal_result(&status("complete"), &env),
            Some(Ok(DashboardLoginResult {
                completed: true,
                path_conflict: None,
                message: None,
                effective_source: None,
            }))
        );
        assert_eq!(
            terminal_result(&status("cancelled"), &env),
            Some(Ok(DashboardLoginResult::cancelled()))
        );
        let mut error = status("error");
        error.message = Some("Chrome 连接授权被拒绝。".into());
        assert_eq!(
            terminal_result(&error, &env),
            Some(Err("Chrome 连接授权被拒绝。".into()))
        );
        assert!(terminal_result(&status("unknown"), &env).unwrap().is_err());
    }

    #[test]
    fn cancel_is_provider_scoped_and_never_shuts_down_the_app() {
        let manager = manager();
        let logins = DashboardLogins::default();
        logins.sessions.lock().unwrap().insert("brave".into(), 7);
        assert!(logins.cancel(&manager, "unknown").is_err());
        assert!(logins.cancel(&manager, "exa").is_ok());
        assert_eq!(logins.sessions.lock().unwrap().get("brave"), Some(&7));
        assert!(!manager.closed.load(Ordering::Acquire));
    }

    #[test]
    fn duplicate_and_closed_sessions_fail_before_cli_discovery() {
        let manager = manager();
        let logins = DashboardLogins::default();
        logins.sessions.lock().unwrap().insert("brave".into(), 7);
        assert_eq!(
            logins.login(&manager, "brave").unwrap_err(),
            "此服务商已有 Chrome 登录正在进行"
        );
        logins.shutdown();
        assert_eq!(
            logins.login(&manager, "exa").unwrap_err(),
            "桌面管理器已关闭"
        );
        assert!(!manager.closed.load(Ordering::Acquire));
    }
}
