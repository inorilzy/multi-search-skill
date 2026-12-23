use crate::RuntimeEnvironment;
use serde_json::Value;
use std::path::PathBuf;

/// Values shorter than this are never treated as secrets. Short strings in the keys
/// file or cookie file (`"1"`, `"en"`, `"true"`) are not credentials, and replacing
/// them everywhere made search output unreadable. Real provider keys are far longer.
pub(crate) const MIN_SECRET_LEN: usize = 8;

/// Upper bound when redaction reads `keys.json`, legacy `.search-keys.json`, or `oauth.json`.
const STORE_READ_LIMIT: usize = 1024 * 1024;

/// Secret field names recognized inside `oauth.json`, aligned with
/// `multi_search_mcp/src/plugins/oauth_store.py:secret_values`.
const OAUTH_SECRET_KEYS: &[&str] = &[
    "access_token",
    "refresh_token",
    "client_id",
    "token",
    "token_secret",
    "client_secret",
    "device_code",
    "cookie_header",
];

/// Secret field names recognized inside structured provider objects in `keys.json`
/// (e.g. Jina `{"key": "...", "exhausted": false}`), excluding metadata such as
/// `label`, `note`, `name`, `id`, `source`, or `login_identity`.
const KEY_OBJECT_SECRET_KEYS: &[&str] = &[
    "key",
    "api_key",
    "token",
    "secret",
    "access_token",
    "refresh_token",
    "cookie_header",
];

/// Push both a full Cookie header and each `;`-separated cookie value.
fn push_cookie_header(header: &str, out: &mut Vec<String>) {
    let trimmed = header.trim();
    if trimmed.is_empty() {
        return;
    }
    out.push(trimmed.to_string());
    for part in trimmed.split(';') {
        if let Some((_, val)) = part.split_once('=') {
            let val = val.trim();
            if !val.is_empty() {
                out.push(val.to_string());
            }
        }
    }
}

/// Collect cookie values only from accepted cookie JSON shapes:
/// - `{name: value}` object
/// - `[{name, value, domain?}]` list (excludes `name`, `domain`, `sameSite`, etc.)
/// - `{"cookies": <object or list>}` wrapper (when top-level has no `auth_token`)
fn collect_cookie_json(value: &Value, out: &mut Vec<String>) {
    let target = match value {
        Value::Object(map) if !map.contains_key("auth_token") => {
            map.get("cookies").unwrap_or(value)
        }
        other => other,
    };
    match target {
        Value::Object(map) => {
            for val in map.values() {
                if let Value::String(s) = val {
                    if !s.is_empty() {
                        out.push(s.clone());
                    }
                }
            }
        }
        Value::Array(items) => {
            for item in items {
                if let Some(val) = item.get("value").and_then(Value::as_str) {
                    if !val.is_empty() {
                        out.push(val.to_string());
                    }
                }
            }
        }
        _ => (),
    }
}

/// Collect only secret token/cookie fields from `oauth.json`, excluding metadata
/// such as `login_id`, `token_type`, `scope`, `expires_at`, and `profile`.
fn collect_oauth_json(value: &Value, out: &mut Vec<String>) {
    match value {
        Value::Object(map) => {
            for (key, item) in map {
                if OAUTH_SECRET_KEYS.contains(&key.as_str()) {
                    if let Value::String(s) = item {
                        if key == "cookie_header" {
                            push_cookie_header(s, out);
                        } else if !s.is_empty() {
                            out.push(s.clone());
                        }
                    }
                } else if key == "cookies" {
                    collect_cookie_json(item, out);
                } else if matches!(item, Value::Object(_) | Value::Array(_)) {
                    collect_oauth_json(item, out);
                }
            }
        }
        Value::Array(items) => {
            for item in items {
                collect_oauth_json(item, out);
            }
        }
        _ => (),
    }
}

fn collect_key_object(map: &serde_json::Map<String, Value>, out: &mut Vec<String>) {
    for (key, item) in map {
        if KEY_OBJECT_SECRET_KEYS.contains(&key.as_str()) {
            if let Value::String(s) = item {
                if key == "cookie_header" {
                    push_cookie_header(s, out);
                } else if !s.is_empty() {
                    out.push(s.clone());
                }
            }
        } else if key == "cookies" {
            collect_cookie_json(item, out);
        }
    }
}

/// Collect credential values from `keys.json` / `.search-keys.json`.
/// Excludes the reserved `accounts` metadata block (matching Python `keys.credential_entries`)
/// and non-secret metadata fields inside structured entries.
fn collect_keys_json(value: &Value, out: &mut Vec<String>) {
    let Some(entries) = value.as_object() else {
        return;
    };
    for (name, item) in entries {
        if name == "accounts" {
            continue;
        }
        if matches!(name.as_str(), "twitter" | "twitter_cookies") {
            match item {
                Value::String(s) if !s.is_empty() => out.push(s.clone()),
                Value::Object(_) | Value::Array(_) => collect_cookie_json(item, out),
                _ => (),
            }
            continue;
        }
        match item {
            Value::String(s) if !s.is_empty() => out.push(s.clone()),
            Value::Array(rows) => {
                for row in rows {
                    match row {
                        Value::String(s) if !s.is_empty() => out.push(s.clone()),
                        Value::Object(obj) => collect_key_object(obj, out),
                        _ => (),
                    }
                }
            }
            Value::Object(obj) => collect_key_object(obj, out),
            _ => (),
        }
    }
}

fn parse_json_bytes(bytes: &[u8]) -> Option<Value> {
    let text = std::str::from_utf8(bytes).ok()?;
    serde_json::from_str::<Value>(text.trim_start_matches('\u{feff}')).ok()
}

fn is_tilde_path(raw: &str) -> bool {
    raw == "~" || raw.starts_with("~/") || raw.starts_with("~\\")
}

fn resolve_cookie_reference(raw: &str, environment: &RuntimeEnvironment) -> Option<PathBuf> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return None;
    }
    if is_tilde_path(trimmed) && crate::config_db::home_directory(&environment.variables).is_none() {
        return None;
    }
    Some(crate::execution::expand_tilde(trimmed, environment))
}

/// Secrets for the real environment: env vars, the keys file, and the cookie files.
pub(crate) fn secrets(environment: &RuntimeEnvironment) -> Vec<String> {
    finish(collect_values(environment))
}

fn finish(mut values: Vec<String>) -> Vec<String> {
    values.retain(|value| value.chars().count() >= MIN_SECRET_LEN);
    values.sort_by_key(|value| std::cmp::Reverse(value.len()));
    values.dedup();
    values
}

fn collect_values(environment: &RuntimeEnvironment) -> Vec<String> {
    let mut values = Vec::new();
    for (name, value) in &environment.variables {
        let upper = name.to_ascii_uppercase();
        if upper.starts_with("MULTI_SEARCH_") {
            continue;
        }
        if crate::process::ENV_SECRET_MARKERS.iter().any(|marker| upper.contains(marker)) {
            if upper.contains("COOKIE") && !upper.ends_with("_PATH") {
                push_cookie_header(value, &mut values);
            } else if value.chars().count() >= MIN_SECRET_LEN {
                values.push(value.clone());
            }
        }
    }
    // Read only: redaction never runs the legacy copy. Reuse the shared home resolution contract.
    let home = crate::config_db::home_directory(&environment.variables);
    for file in crate::keys_file::path(&environment.variables)
        .into_iter()
        .chain(home.as_ref().map(|home| home.join(crate::keys_file::LEGACY_FILE_NAME)))
    {
        if let Some(bytes) = crate::cookie::read_regular_follow_limited(&file, STORE_READ_LIMIT) {
            if let Some(data) = parse_json_bytes(&bytes) {
                collect_keys_json(&data, &mut values);
            }
        }
    }
    if let Some(oauth_file) = home.as_ref().map(|home| home.join(".multi-search").join("oauth.json")) {
        if let Some(bytes) = crate::cookie::read_regular_follow_limited(&oauth_file, STORE_READ_LIMIT) {
            if let Some(data) = parse_json_bytes(&bytes) {
                collect_oauth_json(&data, &mut values);
            }
        }
    }
    if let Some(managed) = crate::cookie::managed_path(environment) {
        if let Ok(bytes) = crate::cookie::read_cookie_bytes(&managed) {
            if let Some(data) = parse_json_bytes(&bytes) {
                collect_cookie_json(&data, &mut values);
            }
        }
    }
    let settings = crate::settings::view(environment);
    for path in environment
        .variables
        .get("TWITTER_COOKIES_PATH")
        .into_iter()
        .chain(settings.twitter_cookies_path.as_ref())
    {
        let trimmed = path.trim();
        if trimmed.is_empty() {
            continue;
        }
        values.push(path.clone());
        if trimmed != path {
            values.push(trimmed.to_string());
        }
        if let Some(resolved) = resolve_cookie_reference(trimmed, environment) {
            if let Ok(bytes) = crate::cookie::read_cookie_bytes(&resolved) {
                if let Some(data) = parse_json_bytes(&bytes) {
                    collect_cookie_json(&data, &mut values);
                }
            }
        }
    }
    values
}
pub(crate) fn scrub(text: &str, secrets: &[String]) -> String {
    secrets
        .iter()
        .filter(|secret| secret.chars().count() >= MIN_SECRET_LEN)
        .fold(text.to_string(), |value, secret| {
            value.replace(secret, "[REDACTED]")
        })
}
pub(crate) fn scrub_json(value: &mut Value, secrets: &[String]) {
    match value {
        Value::String(text) => *text = scrub(text, secrets),
        Value::Array(rows) => {
            for row in rows {
                scrub_json(row, secrets);
            }
        }
        // Object keys are field names the UI depends on, never secrets: keep them as-is and
        // scrub values only.
        Value::Object(rows) => {
            for row in rows.values_mut() {
                scrub_json(row, secrets);
            }
        }
        _ => (),
    }
}

#[cfg(test)]
mod tests {
    #[test]
    fn short_values_never_destroy_normal_output() {
        assert_eq!(super::scrub("a token abcdefgh", &["a".into(), "abcdefgh".into()]), "a token [REDACTED]");
    }
}

#[cfg(test)]
#[path = "../tests/redaction_v03_l03b.rs"]
mod redaction_v03_l03b;
