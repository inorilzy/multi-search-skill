//! Managed CLI login sessions for OAuth and an existing Chrome profile. This module starts,
//! follows and cancels the owned child using fixed JSONL argv. Only OAuth may emit browser URLs;
//! the Chrome method owns its CDP connection and page inside Core.
//!
//! Lifecycle mirrors `execution.rs`: one owned child process per session, a monitor thread that
//! polls it, and an id-based status/cancel protocol. `OwnedProcess` owns the platform cleanup
//! (Windows Job Object / Unix process group), so cancel and app shutdown end the whole CLI tree.
use crate::process::OwnedProcess;
use crate::{credential_commands, RuntimeEnvironment};
use serde::Serialize;
use serde_json::Value;
use std::{
    path::Path,
    sync::{
        atomic::{AtomicBool, AtomicU64, Ordering},
        Arc, Mutex,
    },
    thread,
    time::{Duration, Instant},
};

/// The CLI enforces its own 300-second authorization limit; extra room covers interpreter startup
/// and the final event.
const LOGIN_TIMEOUT: Duration = Duration::from_secs(330);
const POLL_INTERVAL: Duration = Duration::from_millis(20);
/// Grace period after a `complete` event so a post-login balance probe (`BALANCE_TOTAL_TIMEOUT_SECONDS`
/// = 15s) can finish flushing `balance-cache.json` and exit naturally before the tree is reaped.
const COMPLETE_EXIT_GRACE: Duration = Duration::from_secs(20);
/// Only hosts the plugin catalog declares for its OAuth flow may be handed to the OS browser.
const OAUTH_HOSTS: &[&str] = &["www.firecrawl.dev", "platform.parallel.ai"];

pub(crate) type BrowserOpener = Arc<dyn Fn(&str) -> Result<(), String> + Send + Sync>;

#[derive(Clone, Debug, Serialize, PartialEq, Eq)]
#[cfg_attr(feature = "ts", derive(ts_rs::TS))]
#[cfg_attr(feature = "ts", ts(export_to = "types.d.ts"))]
pub struct OAuthLoginStatus {
    pub id: u64,
    pub provider: String,
    /// `starting`, `waiting`, `complete`, `error` or `cancelled`; UI must fall back to the raw string.
    pub phase: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    #[cfg_attr(feature = "ts", ts(optional))]
    pub url: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    #[cfg_attr(feature = "ts", ts(optional))]
    pub user_code: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    #[cfg_attr(feature = "ts", ts(optional))]
    pub message: Option<String>,
    /// True when an OAuth login saved an account credential but the user still needs a search key.
    #[serde(skip_serializing_if = "Option::is_none")]
    #[cfg_attr(feature = "ts", ts(optional))]
    pub needs_search_key: Option<bool>,
    /// True when a higher-priority cookie file path shadows the newly saved Chrome session.
    #[serde(skip_serializing_if = "Option::is_none")]
    #[cfg_attr(feature = "ts", ts(optional))]
    pub path_conflict: Option<bool>,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum LoginMethod {
    OAuth,
    Chrome,
}

struct OAuthLogin {
    state: OAuthLoginStatus,
    method: LoginMethod,
    process: Option<OwnedProcess>,
    started: Instant,
    /// Byte offset of the last complete stdout line already parsed.
    cursor: usize,
    secrets: Vec<String>,
    environment: Option<RuntimeEnvironment>,
}

/// The id-counter and single-session slot live with `DesktopManager`, like the test-search
/// execution slot. One login may run at a time; a finished session stays readable until the next
/// start replaces it.
pub struct OAuthLogins {
    slot: Mutex<Option<Arc<Mutex<OAuthLogin>>>>,
    next_id: AtomicU64,
    closed: AtomicBool,
    opener: BrowserOpener,
    complete_grace: Duration,
}

impl Default for OAuthLogins {
    fn default() -> Self {
        Self::with_opener(Arc::new(|url: &str| credential_commands::open_browser(url)))
    }
}

impl OAuthLogins {
    pub(crate) fn with_opener(opener: BrowserOpener) -> Self {
        Self {
            slot: Mutex::new(None),
            next_id: AtomicU64::new(1),
            closed: AtomicBool::new(false),
            opener,
            complete_grace: COMPLETE_EXIT_GRACE,
        }
    }

    #[cfg(test)]
    pub(crate) fn with_complete_grace(mut self, grace: Duration) -> Self {
        self.complete_grace = grace;
        self
    }

    /// Start one login. `provider` is a plugin id resolved by the shared catalog; the caller has
    /// already resolved the managed CLI path (never a frontend value).
    pub(crate) fn start(
        &self,
        environment: &RuntimeEnvironment,
        cli: &Path,
        provider: &str,
    ) -> Result<u64, String> {
        let provider = validate_provider(provider)?;
        self.start_method(environment, cli, &provider, LoginMethod::OAuth)
    }

    pub(crate) fn start_chrome(
        &self,
        environment: &RuntimeEnvironment,
        cli: &Path,
        provider: &str,
    ) -> Result<u64, String> {
        let provider = validate_chrome_provider(provider)?;
        self.start_method(environment, cli, &provider, LoginMethod::Chrome)
    }

    fn start_method(
        &self,
        environment: &RuntimeEnvironment,
        cli: &Path,
        provider: &str,
        method: LoginMethod,
    ) -> Result<u64, String> {
        let mut stale_process: Option<OwnedProcess> = None;
        loop {
            if let Some(process) = stale_process.take() {
                let _ = process.finish(None, false);
            }
            if self.closed.load(Ordering::Acquire) {
                return Err("桌面管理器已关闭".into());
            }
            let mut slot = self
                .slot
                .lock()
                .unwrap_or_else(std::sync::PoisonError::into_inner);
            // Shutdown may have landed while this caller waited for the slot lock: never spawn a
            // child that the app no longer knows about.
            if self.closed.load(Ordering::Acquire) {
                return Err("桌面管理器已关闭".into());
            }
            if let Some(existing) = slot.as_ref() {
                let mut prev = existing
                    .lock()
                    .unwrap_or_else(std::sync::PoisonError::into_inner);
                if is_active_phase(&prev.state.phase) {
                    return Err("已有浏览器登录正在进行".into());
                }
                // Reap any leftover post-complete balance probe before starting a new login so
                // two CLI login processes never race on shared cache/credential files.
                if let Some(process) = prev.process.take() {
                    stale_process = Some(process);
                    drop(prev);
                    drop(slot);
                    continue;
                }
            }
            let args = match method {
                LoginMethod::OAuth => login_args(provider),
                LoginMethod::Chrome => method_args(provider, LoginMethod::Chrome),
            };
            // X Chrome login checks TWITTER_COOKIES_PATH to report whether an env cookie path
            // shadows the newly saved keys.json session; no other login receives env credentials.
            let credentials: &[&str] = match (method, provider) {
                (LoginMethod::Chrome, "twitter") => &["TWITTER_COOKIES_PATH"],
                _ => &[],
            };
            let process = OwnedProcess::spawn(cli, &args, environment, credentials)
                .map_err(|_| "无法启动 CLI")?;
            let id = self.next_id.fetch_add(1, Ordering::Relaxed);
            let login = Arc::new(Mutex::new(OAuthLogin {
                state: OAuthLoginStatus {
                    id,
                    provider: provider.to_string(),
                    phase: "starting".into(),
                    url: None,
                    user_code: None,
                    message: None,
                    needs_search_key: None,
                    path_conflict: None,
                },
                method,
                process: Some(process),
                started: Instant::now(),
                cursor: 0,
                secrets: crate::redaction::secrets(environment),
                environment: Some(environment.clone()),
            }));
            *slot = Some(login.clone());
            drop(slot);
            let opener = self.opener.clone();
            let complete_grace = self.complete_grace;
            thread::spawn(move || monitor(login, opener, complete_grace));
            return Ok(id);
        }
    }

    pub(crate) fn poll(&self, id: u64) -> Result<OAuthLoginStatus, String> {
        let login = self
            .slot
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
            .as_ref()
            .cloned()
            .ok_or("没有正在进行的浏览器登录")?;
        let run = login.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
        if run.state.id != id {
            return Err("未知的登录".into());
        }
        Ok(run.state.clone())
    }

    /// Cancel is also the app-shutdown path: taking the process under the state lock makes the
    /// monitor stop without a second owner, and `finish` reaps the whole owned process tree.
    pub(crate) fn cancel(&self, id: u64) -> Result<OAuthLoginStatus, String> {
        let login = self
            .slot
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
            .as_ref()
            .cloned()
            .ok_or("没有正在进行的浏览器登录")?;
        let mut run = login.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
        if run.state.id != id {
            return Err("未知的登录".into());
        }
        if !is_active_phase(&run.state.phase) {
            let process = run.process.take();
            let state = run.state.clone();
            drop(run);
            if let Some(process) = process {
                let _ = process.finish(None, false);
            }
            return Ok(state);
        }
        run.state.phase = "cancelled".into();
        run.state.message = None;
        run.state.needs_search_key = None;
        run.state.path_conflict = None;
        let process = run.process.take();
        drop(run);
        if let Some(process) = process {
            let _ = process.finish(None, false);
        }
        let run = login.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
        Ok(run.state.clone())
    }

    pub(crate) fn shutdown(&self) {
        self.closed.store(true, Ordering::Release);
        let login = self
            .slot
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
            .as_ref()
            .cloned();
        if let Some(login) = login {
            let id = login
                .lock()
                .unwrap_or_else(std::sync::PoisonError::into_inner)
                .state
                .id;
            let _ = self.cancel(id);
        }
    }
}

/// Provider ids are the plugin ids from the shared catalog, and only those that declare an
/// `oauth` auth method are accepted. This runs before a child is spawned.
pub(crate) fn validate_provider(provider: &str) -> Result<String, String> {
    let trimmed = provider.trim();
    let plugin = crate::source_catalog::catalog()
        .plugin(trimmed)
        .ok_or("不支持浏览器登录的服务商")?;
    if !plugin.auth_methods.iter().any(|method| method.method_type == "oauth") {
        return Err("不支持浏览器登录的服务商".into());
    }
    Ok(plugin.id.clone())
}

/// Existing-profile sharing is restricted to providers that declare a `web` login method in the
/// shared catalog. A catalog entry without that declaration never gains Chrome access.
pub(crate) fn validate_chrome_provider(provider: &str) -> Result<String, String> {
    let plugin = crate::source_catalog::catalog().plugin(provider);
    if !matches!(provider, "brave" | "exa" | "twitter") || !plugin.is_some_and(|plugin| {
        plugin.auth_methods.iter().any(|method| method.method_type == "web")
    }) {
        return Err("不支持此服务商的 Chrome 登录".into());
    }
    Ok(provider.into())
}

/// The exact argv for one login session. Fixed here; the frontend supplies only the provider id.
pub(crate) fn login_args(provider: &str) -> Vec<String> {
    method_args(provider, LoginMethod::OAuth)
}

fn method_args(provider: &str, method: LoginMethod) -> Vec<String> {
    vec![
        "login".into(),
        provider.into(),
        "--method".into(),
        match method { LoginMethod::OAuth => "oauth", LoginMethod::Chrome => "chrome" }.into(),
        "--format".into(),
        "jsonl".into(),
        "--no-browser".into(),
    ]
}

/// Only `https://` URLs on the two catalog-declared hosts may reach the OS browser. Rejecting
/// userinfo and ports keeps `https://evil.example@www.firecrawl.dev/` from passing a host check.
pub(crate) fn validate_open_url(url: &str) -> Result<(), String> {
    if !url.starts_with("https://") {
        return Err("登录地址必须为 HTTPS".into());
    }
    if url.chars().any(|c| c.is_control() || c.is_whitespace()) {
        return Err("登录地址包含无效字符".into());
    }
    let authority = url[8..].split(['/', '?', '#']).next().unwrap_or_default();
    if authority.is_empty() || authority.contains('@') || authority.contains(':') {
        return Err("登录地址无效".into());
    }
    if !OAUTH_HOSTS
        .iter()
        .any(|host| authority.eq_ignore_ascii_case(host))
    {
        return Err("登录地址的主机不在允许清单中".into());
    }
    Ok(())
}

#[derive(Debug, PartialEq, Eq)]
enum LoginEvent {
    OpenUrl { url: String, user_code: Option<String> },
    Waiting,
    Complete {
        message: Option<String>,
        needs_search_key: Option<bool>,
        path_conflict: Option<bool>,
    },
    Error { message: String },
    /// Something the user should read that does not end the login (e.g. a key could not be created).
    Notice { message: String },
}

fn parse_event(line: &str) -> Result<Option<LoginEvent>, String> {
    let line = line.trim();
    if line.is_empty() {
        return Ok(None);
    }
    let invalid = || "CLI 返回了无法解析的登录事件。".to_string();
    let value: Value = serde_json::from_str(line).map_err(|_| invalid())?;
    let kind = value.get("event").and_then(Value::as_str).ok_or_else(invalid)?;
    let text = |name: &str| {
        value
            .get(name)
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|text| !text.is_empty())
            .map(str::to_string)
    };
    match kind {
        "open_url" => {
            let url = text("url").ok_or_else(|| "CLI 返回的登录事件缺少地址。".to_string())?;
            Ok(Some(LoginEvent::OpenUrl {
                url,
                user_code: text("user_code"),
            }))
        }
        "waiting" => Ok(Some(LoginEvent::Waiting)),
        "complete" => Ok(Some(LoginEvent::Complete {
            message: text("message"),
            needs_search_key: value.get("needs_search_key").and_then(Value::as_bool),
            path_conflict: value.get("path_conflict").and_then(Value::as_bool),
        })),
        "notice" => Ok(text("message").map(|message| LoginEvent::Notice { message })),
        "error" => Ok(Some(LoginEvent::Error {
            message: text("message").unwrap_or_else(|| "登录失败。".into()),
        })),
        // Forward compatibility: an event this desktop does not know yet is ignored.
        _ => Ok(None),
    }
}

fn is_active_phase(phase: &str) -> bool {
    matches!(phase, "starting" | "waiting")
}

fn is_secret_delimiter(ch: char) -> bool {
    ch.is_whitespace() || matches!(ch, ';' | ',' | '"' | '\'' | ')' | ']' | '}' | '。' | '，' | '；' | '（' | '）')
}

fn is_boundary_before(text: &str, byte_index: usize) -> bool {
    match text[..byte_index].chars().next_back() {
        None => true,
        Some(ch) => !(ch.is_ascii_alphanumeric() || ch == '_' || ch == '-'),
    }
}

fn skip_secret_value(text: &str, start: usize) -> usize {
    for (offset, ch) in text[start..].char_indices() {
        if is_secret_delimiter(ch) {
            return start + offset;
        }
    }
    text.len()
}

fn scrub_inline_secrets(text: &str) -> String {
    const KV_KEYS: &[&str] = &[
        "auth_token",
        "ct0",
        "cookie",
        "access_token",
        "refresh_token",
        "api_key",
        "session_token",
        "id_token",
        "twid",
    ];
    const HEADER_KEYS: &[&str] = &["authorization", "set-cookie", "cookie"];

    let normalized: String = text
        .chars()
        .map(|ch| if ch.is_control() { ' ' } else { ch })
        .collect();
    let trimmed = normalized.trim();
    let bytes = trimmed.as_bytes();
    let mut out = String::with_capacity(trimmed.len());
    let mut i = 0;
    while i < bytes.len() {
        if is_boundary_before(trimmed, i) {
            let rest = &trimmed[i..];
            if let Some(key) = KV_KEYS.iter().find(|key| {
                rest.len() > key.len()
                    && rest.is_char_boundary(key.len())
                    && rest[..key.len()].eq_ignore_ascii_case(key)
                    && rest.as_bytes()[key.len()] == b'='
            }) {
                let val_start = i + key.len() + 1;
                let val_end = skip_secret_value(trimmed, val_start);
                out.push_str(&trimmed[i..val_start]);
                out.push_str("[REDACTED]");
                i = val_end;
                continue;
            }
            if let Some(header) = HEADER_KEYS.iter().find(|header| {
                rest.len() > header.len()
                    && rest.is_char_boundary(header.len())
                    && rest[..header.len()].eq_ignore_ascii_case(header)
                    && rest.as_bytes()[header.len()] == b':'
            }) {
                let mut val_start = i + header.len() + 1;
                while val_start < bytes.len() && bytes[val_start] == b' ' {
                    val_start += 1;
                }
                let mut val_end = skip_secret_value(trimmed, val_start);
                if trimmed[val_start..val_end].eq_ignore_ascii_case("bearer")
                    && val_end < bytes.len()
                    && bytes[val_end] == b' '
                {
                    let mut tok_start = val_end;
                    while tok_start < bytes.len() && bytes[tok_start] == b' ' {
                        tok_start += 1;
                    }
                    val_end = skip_secret_value(trimmed, tok_start);
                }
                out.push_str(&trimmed[i..val_start]);
                out.push_str("[REDACTED]");
                i = val_end;
                continue;
            }
            if rest.len() > 7
                && rest.is_char_boundary(6)
                && rest[..6].eq_ignore_ascii_case("bearer")
                && rest.as_bytes()[6] == b' '
            {
                let mut tok_start = i + 6;
                while tok_start < bytes.len() && bytes[tok_start] == b' ' {
                    tok_start += 1;
                }
                let tok_end = skip_secret_value(trimmed, tok_start);
                if tok_end > tok_start {
                    out.push_str(&trimmed[i..tok_start]);
                    out.push_str("[REDACTED]");
                    i = tok_end;
                    continue;
                }
            }
        }
        let ch = trimmed[i..].chars().next().expect("valid utf-8 boundary");
        out.push(ch);
        i += ch.len_utf8();
    }
    out
}

fn scrub_event_message(run: &OAuthLogin, message: &str) -> String {
    // Refresh secrets from disk/env so credentials just persisted by the login child are scrubbed too.
    let scrubbed = match &run.environment {
        Some(environment) => {
            let fresh = crate::redaction::secrets(environment);
            let first = crate::redaction::scrub(message, &fresh);
            crate::redaction::scrub(&first, &run.secrets)
        }
        None => crate::redaction::scrub(message, &run.secrets),
    };
    scrub_inline_secrets(&scrubbed)
}

/// Apply one parsed event. Returns true when it ends the session.
fn apply_event(run: &mut OAuthLogin, event: LoginEvent, opener: &BrowserOpener) -> bool {
    match event {
        LoginEvent::OpenUrl { url, user_code } => {
            if run.method == LoginMethod::Chrome {
                run.state.phase = "error".into();
                run.state.message = Some("Chrome 登录返回了不支持的浏览器跳转事件。".into());
                return true;
            }
            run.state.url = Some(url.clone());
            if user_code.is_some() {
                run.state.user_code = user_code;
            }
            // Whitelist rejection is a terminal error: never fall back to another address.
            if let Err(message) = validate_open_url(&url) {
                run.state.phase = "error".into();
                run.state.message = Some(message);
                return true;
            }
            if let Err(message) = opener(&url) {
                run.state.phase = "error".into();
                run.state.message = Some(format!("无法打开系统浏览器：{message}"));
                return true;
            }
            false
        }
        LoginEvent::Waiting => {
            if run.state.phase == "starting" {
                run.state.phase = "waiting".into();
            }
            false
        }
        LoginEvent::Complete {
            message,
            needs_search_key,
            path_conflict,
        } => {
            run.state.phase = "complete".into();
            if let Some(message) = message {
                let safe = scrub_event_message(run, &message);
                if !safe.is_empty() {
                    run.state.message = Some(safe);
                }
            }
            run.state.needs_search_key = needs_search_key;
            run.state.path_conflict = path_conflict;
            true
        }
        LoginEvent::Error { message } => {
            run.state.phase = "error".into();
            run.state.message = Some(scrub_event_message(run, &message));
            true
        }
        LoginEvent::Notice { message } => {
            run.state.message = Some(scrub_event_message(run, &message));
            false
        }
    }
}

fn monitor(login: Arc<Mutex<OAuthLogin>>, opener: BrowserOpener, complete_grace: Duration) {
    let mut complete_deadline: Option<Instant> = None;
    loop {
        let mut run = login.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
        if run.process.is_none() {
            break;
        }
        if let Some(deadline) = complete_deadline {
            // Login already succeeded and saved credentials: allow the CLI to finish any
            // post-complete work (e.g. Firecrawl balance probe) up to `complete_grace`, and never
            // overwrite the completed state or its M07 metadata.
            if Instant::now() >= deadline {
                let process = run.process.take();
                drop(run);
                if let Some(process) = process {
                    let _ = process.finish(None, false);
                }
                break;
            }
            match run.process.as_mut().expect("checked above").poll() {
                Ok(Some(code)) => {
                    let process = run.process.take().expect("checked above");
                    drop(run);
                    let _ = process.finish(Some(code), false);
                    break;
                }
                Err(_) => {
                    let process = run.process.take();
                    drop(run);
                    if let Some(process) = process {
                        let _ = process.finish(None, false);
                    }
                    break;
                }
                Ok(None) => {
                    drop(run);
                    thread::sleep(POLL_INTERVAL);
                    continue;
                }
            }
        }
        if run.started.elapsed() >= LOGIN_TIMEOUT {
            run.state.phase = "error".into();
            run.state.message = Some("登录超时，请重试。".into());
            let process = run.process.take();
            drop(run);
            if let Some(process) = process {
                let _ = process.finish(None, false);
            }
            break;
        }
        let lines = {
            let run = &mut *run;
            let Some(process) = run.process.as_ref() else {
                break;
            };
            process.take_stdout_lines(&mut run.cursor)
        };
        let mut terminal = false;
        for line in lines {
            match parse_event(&line) {
                Ok(Some(event)) => {
                    if apply_event(&mut run, event, &opener) {
                        terminal = true;
                        break;
                    }
                }
                Ok(None) => {}
                Err(message) => {
                    run.state.phase = "error".into();
                    run.state.message = Some(message);
                    terminal = true;
                    break;
                }
            }
        }
        if terminal {
            if run.state.phase == "complete" {
                complete_deadline = Some(Instant::now() + complete_grace);
                drop(run);
                continue;
            }
            let process = run.process.take();
            drop(run);
            if let Some(process) = process {
                let _ = process.finish(None, false);
            }
            break;
        }
        let finished = run.process.as_mut().expect("checked above").poll();
        match finished {
            Ok(Some(code)) => {
                let process = run.process.take().expect("checked above");
                drop(run);
                // Join both readers before deciding: the complete event may be the last line
                // written before the child exited.
                let output = process.finish(Some(code), false);
                let mut run = login.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
                if !is_active_phase(&run.state.phase) {
                    break;
                }
                let mut terminal = false;
                let mut cursor = run.cursor;
                for line in finish_lines(output.stdout.as_bytes(), &mut cursor) {
                    match parse_event(&line) {
                        Ok(Some(event)) => {
                            if apply_event(&mut run, event, &opener) {
                                terminal = true;
                                break;
                            }
                        }
                        Ok(None) => {}
                        Err(message) => {
                            run.state.phase = "error".into();
                            run.state.message = Some(message);
                            terminal = true;
                            break;
                        }
                    }
                }
                run.cursor = cursor;
                if !terminal && is_active_phase(&run.state.phase) {
                    run.state.phase = "error".into();
                    run.state.message = Some(exit_message(code, &output, &run.secrets));
                }
                break;
            }
            Ok(None) => {}
            Err(_) => {
                run.state.phase = "error".into();
                run.state.message = Some("无法读取登录进程状态".into());
                let process = run.process.take();
                drop(run);
                if let Some(process) = process {
                    let _ = process.finish(None, false);
                }
                break;
            }
        }
        drop(run);
        thread::sleep(POLL_INTERVAL);
    }
}

fn finish_lines(bytes: &[u8], cursor: &mut usize) -> Vec<String> {
    if *cursor >= bytes.len() {
        return Vec::new();
    }
    let chunk = &bytes[*cursor..];
    *cursor = bytes.len();
    String::from_utf8_lossy(chunk)
        .lines()
        .map(str::to_string)
        .collect()
}

fn exit_message(code: i32, output: &crate::process::Output, secrets: &[String]) -> String {
    let stderr = output.stderr.trim();
    if stderr.is_empty() {
        format!("登录进程已退出（退出码 {code}），未返回完成事件。")
    } else {
        crate::redaction::scrub(stderr, secrets)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_declared_oauth_providers_are_accepted() {
        assert_eq!(validate_provider(" firecrawl ").unwrap(), "firecrawl");
        assert_eq!(validate_provider("parallel").unwrap(), "parallel");
        for bad in ["", "tavily", "exa", "../firecrawl", "github_repos", "unknown"] {
            assert_eq!(validate_provider(bad).unwrap_err(), "不支持浏览器登录的服务商");
        }
    }

    #[test]
    fn argv_is_fixed_and_never_opens_a_browser_in_the_cli() {
        assert_eq!(
            login_args("parallel"),
            vec![
                "login",
                "parallel",
                "--method",
                "oauth",
                "--format",
                "jsonl",
                "--no-browser"
            ]
        );
    }

    #[test]
    fn chrome_requires_an_allowlisted_provider_and_web_declaration() {
        assert_eq!(validate_chrome_provider("brave").unwrap(), "brave");
        assert_eq!(validate_chrome_provider("exa").unwrap(), "exa");
        assert_eq!(validate_chrome_provider("twitter").unwrap(), "twitter");
        for provider in ["", " brave ", "Brave", "exa_admin", "brave_dashboard", "parallel", "firecrawl", "Twitter", "../exa"] {
            assert!(validate_chrome_provider(provider).is_err());
        }
        assert_eq!(method_args("exa", LoginMethod::Chrome), vec![
            "login", "exa", "--method", "chrome", "--format", "jsonl", "--no-browser"
        ]);
    }

    fn chrome_run() -> OAuthLogin {
        OAuthLogin {
            state: OAuthLoginStatus { id: 1, provider: "brave".into(), phase: "starting".into(),
                url: None, user_code: None, message: None, needs_search_key: None, path_conflict: None },
            method: LoginMethod::Chrome, process: None, started: Instant::now(), cursor: 0, secrets: vec![],
            environment: None,
        }
    }

    #[test]
    fn chrome_events_never_open_a_native_browser() {
        let opener: BrowserOpener = Arc::new(|_| panic!("Chrome login must not open an OS browser"));
        let mut run = chrome_run();
        assert!(!apply_event(&mut run, LoginEvent::Notice { message: "请允许 Chrome 连接。".into() }, &opener));
        assert!(!apply_event(&mut run, LoginEvent::Waiting, &opener));
        assert_eq!(run.state.phase, "waiting");
        assert!(apply_event(&mut run, LoginEvent::Complete {
            message: None,
            needs_search_key: None,
            path_conflict: None,
        }, &opener));
        assert_eq!(run.state.phase, "complete");
        let mut unexpected = chrome_run();
        assert!(apply_event(&mut unexpected, LoginEvent::OpenUrl {
            url: "https://www.firecrawl.dev/cli-auth".into(), user_code: None,
        }, &opener));
        assert_eq!(unexpected.state.phase, "error");
        assert!(unexpected.state.url.is_none());
    }

    #[test]
    fn chrome_cancellation_is_terminal_and_shutdown_rejects_new_children() {
        let logins = OAuthLogins::with_opener(Arc::new(|_| panic!("unexpected browser open")));
        *logins.slot.lock().unwrap() = Some(Arc::new(Mutex::new(chrome_run())));
        assert_eq!(logins.cancel(1).unwrap().phase, "cancelled");
        assert_eq!(logins.poll(1).unwrap().phase, "cancelled");
        assert!(!logins.closed.load(Ordering::Acquire));
        logins.shutdown();
        let environment = RuntimeEnvironment {
            app_path: vec![], user_path: vec![], variables: Default::default(),
            cwd: std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")),
        };
        assert_eq!(logins.start_chrome(&environment, Path::new("not-a-cli"), "brave").unwrap_err(), "桌面管理器已关闭");
        assert_eq!(logins.poll(1).unwrap().phase, "cancelled");
    }

    #[test]
    fn only_allowlisted_https_urls_may_be_opened() {
        assert!(validate_open_url("https://www.firecrawl.dev/cli-auth?code_challenge=x#session").is_ok());
        assert!(validate_open_url("https://platform.parallel.ai/device").is_ok());
        for bad in [
            "http://www.firecrawl.dev/cli-auth",
            "https://evil.example/cli-auth",
            "https://www.firecrawl.dev.evil.example/cli-auth",
            "https://user@www.firecrawl.dev/cli-auth",
            "https://platform.parallel.ai:8443/device",
            "https:///missing-host",
            "file:///tmp/login",
            "",
            " https://www.firecrawl.dev/cli-auth",
        ] {
            assert!(validate_open_url(bad).is_err(), "{bad} must be rejected");
        }
    }

    #[test]
    fn jsonl_events_are_parsed_and_unknown_ones_are_ignored() {
        assert_eq!(
            parse_event(r#"{"event":"open_url","url":"https://www.firecrawl.dev/x","user_code":"AB-12"}"#)
                .unwrap(),
            Some(LoginEvent::OpenUrl {
                url: "https://www.firecrawl.dev/x".into(),
                user_code: Some("AB-12".into())
            })
        );
        assert_eq!(parse_event(r#"{"event":"waiting"}"#).unwrap(), Some(LoginEvent::Waiting));
        assert_eq!(
            parse_event(r#"{"event":"notice","message":"已登录，但自动创建搜索 Key 失败"}"#).unwrap(),
            Some(LoginEvent::Notice { message: "已登录，但自动创建搜索 Key 失败".into() })
        );
        assert_eq!(parse_event(r#"{"event":"notice"}"#).unwrap(), None, "an empty notice is ignored");
        assert_eq!(
            parse_event(r#"{"event":"complete","credential":"firecrawl"}"#).unwrap(),
            Some(LoginEvent::Complete {
                message: None,
                needs_search_key: None,
                path_conflict: None,
            })
        );
        assert_eq!(
            parse_event(r#"{"event":"error","error_kind":"provider","message":"授权被拒绝。"}"#)
                .unwrap(),
            Some(LoginEvent::Error { message: "授权被拒绝。".into() })
        );
        assert_eq!(parse_event(r#"{"event":"future","value":1}"#).unwrap(), None);
        assert_eq!(parse_event("").unwrap(), None);
        assert!(parse_event("not-json").is_err());
        assert!(parse_event(r#"{"event":"open_url"}"#).is_err());
    }
}
