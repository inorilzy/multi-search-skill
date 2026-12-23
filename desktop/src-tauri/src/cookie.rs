//! Twitter / X cookie import in file mode. The chosen file is validated and copied to
//! `~/.multi-search/twitter-cookies.json` (0600, atomic); the settings field
//! `twitter_cookies_path` then points at that copy. The source file is never modified or deleted.
use crate::RuntimeEnvironment;
use rusqlite::OptionalExtension;
use serde::Serialize;
use serde_json::{Map, Value};
use std::{collections::BTreeMap, fs, io::Read, path::{Path, PathBuf}, sync::Mutex};

// Different database overrides can still share one managed file in this process.
static COOKIE_WRITE: Mutex<()> = Mutex::new(());

pub(crate) const FILE_NAME: &str = "twitter-cookies.json";
const SETTINGS_KEY: &str = "twitter_cookies_path";
pub(crate) const LIMIT: usize = 65_536;
const INVALID_COOKIE_MESSAGE: &str = "Cookie 内容无效：需要 auth_token 与 ct0，且每个值都是有限长度的字符串";

#[cfg(target_os = "macos")]
const UNIX_OPEN_FLAGS: i32 = 0x0004 | 0x0100; // O_NONBLOCK | O_NOFOLLOW
#[cfg(all(target_os = "linux", target_arch = "x86_64"))]
const UNIX_OPEN_FLAGS: i32 = 0x0800 | 0x20000; // O_NONBLOCK | O_NOFOLLOW
#[cfg(all(target_os = "linux", target_arch = "aarch64"))]
const UNIX_OPEN_FLAGS: i32 = 0x0800 | 0x8000; // O_NONBLOCK | O_NOFOLLOW
#[cfg(all(
    unix,
    not(target_os = "macos"),
    not(all(target_os = "linux", target_arch = "x86_64")),
    not(all(target_os = "linux", target_arch = "aarch64"))
))]
const UNIX_OPEN_FLAGS: i32 = 0;

/// Open a regular file without following symlinks/reparse points and without blocking
/// on FIFOs or special devices (on Unix). Rejects non-regular files via both
/// `symlink_metadata` and post-open `fstat`.
pub(crate) fn open_regular_nonblock(path: &Path) -> Result<fs::File, &'static str> {
    let metadata = fs::symlink_metadata(path).map_err(|_| "无法读取 Cookie 文件")?;
    if !metadata.is_file() || crate::windows_util::is_link(&metadata) {
        return Err("Cookie 文件必须是普通文件");
    }
    let mut options = fs::OpenOptions::new();
    options.read(true);
    #[cfg(unix)]
    if UNIX_OPEN_FLAGS != 0 {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(UNIX_OPEN_FLAGS);
    }
    let file = options.open(path).map_err(|_| "无法读取 Cookie 文件")?;
    let opened_meta = file.metadata().map_err(|_| "无法读取 Cookie 文件")?;
    if !opened_meta.is_file() || crate::windows_util::is_link(&opened_meta) {
        return Err("Cookie 文件必须是普通文件");
    }
    Ok(file)
}

/// Read at most `limit + 1` bytes from a regular, non-link file without blocking.
pub(crate) fn read_limited(path: &Path, limit: usize) -> Result<Vec<u8>, String> {
    let file = open_regular_nonblock(path)?;
    let mut bytes = Vec::new();
    file.take(limit.saturating_add(1) as u64)
        .read_to_end(&mut bytes)
        .map_err(|_| "无法读取 Cookie 文件".to_string())?;
    if bytes.len() > limit {
        return Err("Cookie JSON 超过 64 KiB".into());
    }
    Ok(bytes)
}

/// Read a cookie JSON file enforcing the shared 64 KiB regular-file contract.
pub(crate) fn read_cookie_bytes(path: &Path) -> Result<Vec<u8>, String> {
    read_limited(path, LIMIT)
}

/// Read at most `limit + 1` bytes from a regular file (following symlinks, non-blocking on Unix).
/// Used for credential store files (`keys.json`, `oauth.json`) in redaction so a FIFO or
/// oversized file cannot hang or exhaust memory while preserving symlinked dotfiles.
pub(crate) fn read_regular_follow_limited(path: &Path, limit: usize) -> Option<Vec<u8>> {
    let mut options = fs::OpenOptions::new();
    options.read(true);
    #[cfg(unix)]
    {
        #[cfg(target_os = "macos")]
        const NONBLOCK: i32 = 0x0004;
        #[cfg(all(target_os = "linux", any(target_arch = "x86_64", target_arch = "aarch64")))]
        const NONBLOCK: i32 = 0x0800;
        #[cfg(all(
            not(target_os = "macos"),
            not(all(target_os = "linux", any(target_arch = "x86_64", target_arch = "aarch64")))
        ))]
        const NONBLOCK: i32 = 0;
        if NONBLOCK != 0 {
            use std::os::unix::fs::OpenOptionsExt;
            options.custom_flags(NONBLOCK);
        }
    }
    let file = options.open(path).ok()?;
    if !file.metadata().ok()?.is_file() {
        return None;
    }
    let mut bytes = Vec::new();
    file.take(limit.saturating_add(1) as u64)
        .read_to_end(&mut bytes)
        .ok()?;
    (bytes.len() <= limit).then_some(bytes)
}

#[derive(Debug, Serialize)]
#[cfg_attr(feature = "ts", derive(ts_rs::TS))]
#[cfg_attr(feature = "ts", ts(export_to = "types.d.ts"))]
pub struct CookieStatus {
    /// The managed copy `~/.multi-search/twitter-cookies.json` exists.
    pub present: bool,
    /// Always `file`; the encrypted mode was removed. A legacy `twitter_cookies_mode` setting is ignored.
    pub mode: String,
    /// Absolute path of the managed copy, or `None` without a home directory.
    pub path: Option<String>,
    /// The `twitter_cookies_path` setting, if any (it may point at another file).
    pub configured_path: Option<String>,
}

fn valid_name(name: &str) -> bool {
    !name.is_empty() && name.len() <= 128 && name.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'_')
}

fn valid_value(value: &str) -> bool {
    !value.is_empty() && value.len() <= 4096 && !value.chars().any(char::is_control)
}

pub(crate) fn valid(value: &Value) -> bool {
    let Some(map) = value.as_object() else { return false };
    !map.is_empty() && map.len() <= 128
        && ["auth_token", "ct0"].iter().all(|name| map.get(*name).and_then(Value::as_str).is_some_and(|v| !v.trim().is_empty()))
        && map.iter().all(|(name, value)| valid_name(name) && value.as_str().is_some_and(valid_value))
        && serde_json::to_vec(value).is_ok_and(|bytes| bytes.len() <= LIMIT)
}

fn domain_priority(domain: &str) -> Option<u8> {
    if domain.is_empty() {
        return Some(1);
    }
    let normalized = domain.trim_start_matches('.').to_ascii_lowercase();
    if normalized == "x.com" || normalized.ends_with(".x.com") {
        Some(2)
    } else if normalized == "twitter.com" || normalized.ends_with(".twitter.com") {
        Some(0)
    } else {
        None
    }
}

fn normalize_list(items: Vec<Value>) -> Result<Value, String> {
    let mut selected: BTreeMap<String, (u8, String)> = BTreeMap::new();
    for item in items {
        let Some(obj) = item.as_object() else {
            return Err(INVALID_COOKIE_MESSAGE.into());
        };
        let Some(name) = obj.get("name").and_then(Value::as_str) else {
            return Err(INVALID_COOKIE_MESSAGE.into());
        };
        let Some(value) = obj.get("value").and_then(Value::as_str) else {
            return Err(INVALID_COOKIE_MESSAGE.into());
        };
        let domain = match obj.get("domain") {
            None => "",
            Some(v) => v.as_str().ok_or_else(|| INVALID_COOKIE_MESSAGE.to_string())?,
        };
        let Some(priority) = domain_priority(domain) else {
            continue;
        };
        let critical = matches!(name, "auth_token" | "ct0");
        if !critical && (!valid_name(name) || !valid_value(value)) {
            continue;
        }
        if selected.get(name).is_none_or(|(existing, _)| priority >= *existing) {
            selected.insert(name.to_string(), (priority, value.to_string()));
        }
    }
    let map = selected.into_iter().map(|(name, (_, value))| (name, Value::String(value))).collect();
    Ok(Value::Object(map))
}

fn normalize(value: Value) -> Result<Value, String> {
    let unwrapped = match value {
        Value::Object(mut map) if !map.contains_key("auth_token") => {
            map.remove("cookies").unwrap_or(Value::Object(map))
        }
        other => other,
    };
    match unwrapped {
        Value::Object(_) => Ok(unwrapped),
        Value::Array(items) => normalize_list(items),
        _ => Err(INVALID_COOKIE_MESSAGE.into()),
    }
}

/// `~/.multi-search/twitter-cookies.json` for this environment.
pub(crate) fn managed_path(environment: &RuntimeEnvironment) -> Option<PathBuf> {
    crate::keys_file::path(&environment.variables).map(|keys| keys.with_file_name(FILE_NAME))
}

fn settings(connection: &rusqlite::Connection) -> Result<Map<String, Value>, String> {
    let text: Option<String> = connection.query_row("SELECT data FROM settings WHERE id=1", [], |r| r.get(0))
        .optional().map_err(|_| "Cookie 设置无法读取")?;
    match text {
        None => Ok(Map::new()),
        Some(text) => serde_json::from_str::<Value>(&text).ok().and_then(|v| v.as_object().cloned()).ok_or("Cookie 设置无法读取".into()),
    }
}
fn configured(map: &Map<String, Value>) -> Option<String> {
    map.get(SETTINGS_KEY).and_then(Value::as_str).filter(|p| !p.trim().is_empty()).map(str::to_string)
}
fn same_path(a: &str, b: &Path) -> bool {
    Path::new(a) == b
}

/// Change only `twitter_cookies_path` in the settings record, inside one IMMEDIATE transaction.
/// On first write (no settings row yet), seeds from the user JSON config via
/// `settings::read_write_base` so existing user settings are preserved.
fn set_configured(
    environment: &RuntimeEnvironment,
    target: &Path,
    contents: Option<&[u8]>,
) -> Result<Option<String>, String> {
    let db = crate::config_db::path(&environment.variables).ok_or("无法定位配置数据库")?;
    let mut connection = crate::config_db::open(&db)?;
    let tx = connection.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate).map_err(|_| "配置数据库事务失败")?;
    let record_exists = crate::config_db::settings_record_exists(&tx)?;
    let mut object = crate::settings::read_write_base(&tx, environment)?;
    let before = object.clone();
    if contents.is_some() {
        object.insert(SETTINGS_KEY.into(), Value::String(target.to_string_lossy().into_owned()));
    } else if configured(&object).is_some_and(|p| same_path(&p, target)) {
        object.remove(SETTINGS_KEY);
    }
    if (!record_exists && contents.is_some()) || object != before {
        let body = serde_json::to_string(&object).map_err(|_| "保存 Cookie 设置失败")?;
        tx.execute(
            "INSERT INTO settings(id,data) VALUES(1,?1) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
            [body],
        )
            .map_err(|_| "保存 Cookie 设置失败")?;
    }
    // Keep an owner-only sibling, even if the original was created with a permissive umask.
    let name = format!(".{FILE_NAME}.backup-{}", crate::secure_temp::token());
    let backup = target.with_file_name(&name);
    let existed = match fs::symlink_metadata(target) {
        Ok(meta) if meta.is_file() && !crate::windows_util::is_link(&meta) => {
            let source = open_regular_nonblock(target).map_err(|_| "无法安全访问受管 Cookie 文件")?;
            let mut bytes = Vec::new();
            source
                .take((LIMIT + 1) as u64)
                .read_to_end(&mut bytes)
                .map_err(|_| "无法读取原 Cookie 文件")?;
            if bytes.len() > LIMIT {
                return Err("原 Cookie 文件超过 64 KiB，未改动".into());
            }
            let mut options = fs::OpenOptions::new();
            options.write(true).create_new(true);
            #[cfg(unix)]
            {
                use std::os::unix::fs::OpenOptionsExt;
                options.mode(0o600);
            }
            let mut copy = options.open(&backup).map_err(|_| "无法创建 Cookie 备份")?;
            let saved = std::io::Write::write_all(&mut copy, &bytes).and_then(|_| copy.sync_all());
            drop(copy);
            if saved.is_err() {
                fs::remove_file(&backup).map_err(|_| format!("原文件未改动，未能清理不完整备份 {name}"))?;
                return Err("Cookie 备份失败，原文件未改动".into());
            }
            true
        }
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => false,
        _ => return Err("无法安全访问受管 Cookie 文件".into()),
    };
    let changed = match contents {
        Some(bytes) => crate::secure_temp::replace_private_file(target, bytes),
        None if existed => fs::remove_file(target),
        None => Ok(()),
    };
    if changed.is_err() {
        if existed {
            fs::remove_file(&backup).map_err(|_| format!("原文件未改动，未能清理备份 {name}"))?;
        }
        return Err("Cookie 文件操作失败，原设置未改动".into());
    }
    // Transaction::commit consumes the guard and rolls back on error. Keep the
    // IMMEDIATE lock through compensation when SQLite leaves the transaction open.
    if tx.execute_batch("COMMIT").is_err() {
        if existed {
            fs::rename(&backup, target).map_err(|_| {
                let state = if contents.is_some() { "新文件已写入" } else { "原文件已删除" };
                format!("Cookie 设置提交失败，{state}，恢复失败。请从 ~/.multi-search/{name} 恢复原文件")
            })?;
        } else if contents.is_some() {
            fs::remove_file(target).map_err(|_| "Cookie 设置提交失败，未能移除新建的受管 Cookie 文件")?;
        }
        return Err("保存 Cookie 设置失败，受管文件已恢复原状".into());
    }
    if existed {
        fs::remove_file(&backup).map_err(|_| format!("Cookie 文件和设置已更新，请手动清理备份 ~/.multi-search/{name}"))?;
    }
    Ok(configured(&object))
}

fn view(environment: &RuntimeEnvironment, configured_path: Option<String>) -> CookieStatus {
    let path = managed_path(environment);
    CookieStatus {
        present: path.as_ref().is_some_and(|p| p.is_file()),
        mode: "file".into(),
        path: path.map(|p| p.to_string_lossy().into_owned()),
        configured_path,
    }
}

pub fn status(environment: &RuntimeEnvironment) -> Result<CookieStatus, String> {
    let _guard = COOKIE_WRITE.lock().map_err(|_| "Cookie 操作锁不可用")?;
    let configured_path = match crate::config_db::path(&environment.variables) {
        Some(db) if db.exists() => configured(&settings(&crate::config_db::open(&db)?)?),
        _ => None,
    };
    Ok(view(environment, configured_path))
}

fn read_source(path: &Path) -> Result<Value, String> {
    if !path.is_absolute() { return Err("请选择 Cookie JSON 文件的绝对路径".into()); }
    let bytes = read_cookie_bytes(path)?;
    let text = std::str::from_utf8(&bytes).map_err(|_| "Cookie 文件必须是 UTF-8 JSON")?.trim_start_matches('\u{feff}');
    let value: Value = serde_json::from_str(text).map_err(|_| "Cookie 文件不是有效的 JSON")?;
    let value = normalize(value)?;
    if !valid(&value) { return Err(INVALID_COOKIE_MESSAGE.into()); }
    Ok(value)
}

pub fn import(environment: &RuntimeEnvironment, path: &Path, confirmed: bool) -> Result<CookieStatus, String> {
    if !confirmed { return Err("Confirm cookie import before reading the source file".into()); }
    let _guard = COOKIE_WRITE.lock().map_err(|_| "Cookie 操作锁不可用")?;
    let value = read_source(path)?;
    let target = managed_path(environment).ok_or("无法定位用户目录")?;
    std::fs::create_dir_all(target.parent().expect("managed cookie path has a parent")).map_err(|_| "无法创建 ~/.multi-search 目录")?;
    let mut body = serde_json::to_vec_pretty(&value).map_err(|_| "无法序列化 Cookie")?;
    body.push(b'\n');
    if body.len() > LIMIT {
        body = serde_json::to_vec(&value).map_err(|_| "无法序列化 Cookie")?;
    }
    let configured_path = set_configured(environment, &target, Some(&body))?;
    Ok(view(environment, configured_path))
}

pub fn delete(environment: &RuntimeEnvironment, confirmed: bool) -> Result<CookieStatus, String> {
    if !confirmed { return Err("Confirm cookie deletion".into()); }
    let _guard = COOKIE_WRITE.lock().map_err(|_| "Cookie 操作锁不可用")?;
    let target = managed_path(environment).ok_or("无法定位用户目录")?;
    let configured_path = set_configured(environment, &target, None)?;
    Ok(view(environment, configured_path))
}
