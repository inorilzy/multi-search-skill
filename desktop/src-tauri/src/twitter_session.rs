//! X session status through the managed CLI only. Core resolves the cookie source, validates the
//! session metadata and optionally verifies the cookie with xkit; this module validates the fixed
//! command contract and exposes fingerprint/status fields, never cookie plaintext.
use crate::RuntimeEnvironment;
use serde::{Deserialize, Serialize};
use std::path::Path;
use std::time::Duration;

/// Verification may wait for one xkit request (Core caps it at 20 s); extra room covers interpreter
/// startup and JSON serialization.
const SESSION_TIMEOUT: Duration = Duration::from_secs(30);

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
#[cfg_attr(feature = "ts", derive(ts_rs::TS))]
#[cfg_attr(feature = "ts", ts(export_to = "types.d.ts"))]
pub struct TwitterSessionStatus {
    pub configured: bool,
    /// Cookie source as Core resolved it: `env`, `settings`, `keys_file` or `none`.
    pub source: String,
    /// Home-shortened path from Core, or `None` when no file is configured.
    pub path_display: Option<String>,
    /// Irreversible short fingerprint of `auth_token`; never the value itself.
    pub auth_token_fp: Option<String>,
    /// Irreversible short fingerprint of `ct0`; never the value itself.
    pub ct0_fp: Option<String>,
    pub screen_name: Option<String>,
    pub user_id: Option<String>,
    pub name: Option<String>,
    /// Seconds since the epoch, or `None` when the source has no expiry.
    pub auth_token_expires_at: Option<i64>,
    /// Seconds since the epoch of the last successful verification.
    pub verified_at: Option<i64>,
    /// `valid`, `invalid`, `unverified`, `missing`, `error`, or a new value added later.
    pub status: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    #[cfg_attr(feature = "ts", ts(optional))]
    pub error: Option<String>,
    /// Login method recorded next to the cookies when its fingerprints still match: `chrome`.
    #[serde(skip_serializing_if = "Option::is_none")]
    #[cfg_attr(feature = "ts", ts(optional))]
    pub session_source: Option<String>,
}

/// The exact argv for one session lookup. The frontend supplies only the boolean verification flag.
pub(crate) fn args(verify: bool) -> Vec<String> {
    let mut args = vec!["session".into(), "status".into(), "twitter".into()];
    if verify {
        args.push("--verify".into());
    }
    args.extend(["--format".into(), "json".into()]);
    args
}

/// Parse the CLI's JSON payload. Unknown fields are ignored so a new Core field cannot break an
/// older desktop; cookie values are not part of the contract and are never copied into the view.
pub(crate) fn parse_session_status(stdout: &str) -> Result<TwitterSessionStatus, String> {
    let trimmed = stdout.trim();
    if trimmed.is_empty() {
        return Err("CLI 未返回有效的 X 会话状态。".into());
    }
    serde_json::from_str(trimmed).map_err(|_| "CLI 未返回有效的 X 会话状态。".to_string())
}

/// Turn a finished CLI run into a view. Kept separate from process spawning so timeout,
/// truncation and invalid-output branches are testable without a real CLI.
pub(crate) fn interpret_parts(
    timed_out: bool,
    code: Option<i32>,
    truncated: bool,
    stdout: &str,
) -> Result<TwitterSessionStatus, String> {
    if timed_out {
        return Err("读取 X 会话状态超时，请稍后重试。".into());
    }
    if truncated {
        return Err("CLI 返回的 X 会话状态过大，无法读取。".into());
    }
    if code != Some(0) {
        return Err("读取 X 会话状态失败，请检查 CLI 后重试。".into());
    }
    parse_session_status(stdout)
}

fn metadata_source(
    environment: &RuntimeEnvironment,
    status: &TwitterSessionStatus,
) -> Option<String> {
    // The session record lives beside keys.json. It is consulted only for its login method and
    // only while its fingerprints still match the active cookies.
    let path =
        crate::keys_file::path(&environment.variables)?.with_file_name("twitter-session.json");
    let text = std::fs::read_to_string(path).ok()?;
    let value: serde_json::Value =
        serde_json::from_str(text.trim_start_matches('\u{feff}')).ok()?;
    if value.get("auth_token_fp")?.as_str()? != status.auth_token_fp.as_deref()? {
        return None;
    }
    if value.get("ct0_fp")?.as_str()? != status.ct0_fp.as_deref()? {
        return None;
    }
    value.get("source")?.as_str().map(str::to_string)
}

pub(crate) fn view(
    environment: &RuntimeEnvironment,
    cli: &Path,
    verify: bool,
) -> Result<TwitterSessionStatus, String> {
    view_with_timeout(environment, cli, verify, SESSION_TIMEOUT)
}

pub(crate) fn view_with_timeout(
    environment: &RuntimeEnvironment,
    cli: &Path,
    verify: bool,
    timeout: Duration,
) -> Result<TwitterSessionStatus, String> {
    let credentials = ["TWITTER_COOKIES_PATH"];
    let output =
        crate::process::bounded_with(cli, &args(verify), environment, &credentials, timeout)
            .map_err(|_| "无法启动 CLI".to_string())?;
    let mut view = interpret_parts(
        output.timed_out,
        output.code,
        output.truncated,
        &output.stdout,
    )?;
    view.session_source = metadata_source(environment, &view);
    Ok(view)
}
