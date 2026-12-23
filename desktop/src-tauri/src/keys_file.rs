//! The one plaintext keys file every desktop writer shares with the CLI: `~/.multi-search/keys.json`.
//!
//! `~` comes from [`crate::config_db::home_directory`] (`USERPROFILE` > `HOME` >
//! `HOMEDRIVE`+`HOMEPATH`, non-empty only), taken from the given environment variables only. A
//! file that cannot be parsed is a hard error and is never overwritten, because it may hold other
//! providers' keys. Writers change only the touched entry and replace the file atomically with
//! owner-only permissions (0600 on Unix).
use serde_json::{Map, Value};
use std::{collections::BTreeMap, path::{Path, PathBuf}};
use std::time::{Duration, Instant};

pub(crate) const DIR_NAME: &str = ".multi-search";
pub(crate) const FILE_NAME: &str = "keys.json";
/// The pre-unification location; read only by the one-time copy in [`prepare`].
pub(crate) const LEGACY_FILE_NAME: &str = ".search-keys.json";
/// How the UI and messages refer to the file.
pub(crate) const DISPLAY_PATH: &str = "~/.multi-search/keys.json";

fn home(variables: &BTreeMap<String, String>) -> Option<PathBuf> {
    crate::config_db::home_directory(variables)
}

/// `~/.multi-search/keys.json` for these variables, or `None` without a home directory.
pub(crate) fn path(variables: &BTreeMap<String, String>) -> Option<PathBuf> {
    home(variables).map(|home| home.join(DIR_NAME).join(FILE_NAME))
}

/// Resolve the keys file and run the one-time legacy copy: when the new file is missing and
/// `~/.search-keys.json` exists, its bytes are copied to the new path (0600, atomic, never
/// replacing a file that appeared meanwhile). The legacy file is never modified.
pub(crate) fn prepare(variables: &BTreeMap<String, String>) -> Result<PathBuf, String> {
    let home = home(variables).ok_or("无法定位用户目录")?;
    let target = home.join(DIR_NAME).join(FILE_NAME);
    let legacy = home.join(LEGACY_FILE_NAME);
    if std::fs::symlink_metadata(&target).is_err() && legacy.is_file() {
        let bytes = std::fs::read(&legacy).map_err(|_| "无法读取旧密钥文件 ~/.search-keys.json".to_string())?;
        std::fs::create_dir_all(target.parent().expect("keys file has a parent"))
            .map_err(|_| "无法创建 ~/.multi-search 目录".to_string())?;
        crate::secure_temp::create_private_file_if_absent(&target, &bytes)
            .map_err(|_| "无法复制旧密钥文件到 ~/.multi-search/keys.json".to_string())?;
    }
    Ok(target)
}

/// Parse the keys file. A missing file is an empty object; anything else that is not a JSON
/// object is an error, so callers never overwrite it.
pub(crate) fn read(path: &Path) -> Result<Map<String, Value>, String> {
    match std::fs::read_to_string(path) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(Map::new()),
        Err(_) => Err(format!("无法读取密钥文件 {DISPLAY_PATH}")),
        Ok(text) => match serde_json::from_str(text.trim_start_matches('\u{feff}')) {
            Ok(Value::Object(map)) => Ok(map),
            _ => Err(format!("密钥文件不是有效的 JSON 对象，未保存；请先修复 {DISPLAY_PATH}")),
        },
    }
}

/// Atomically replace the keys file with `map` (0600 on Unix), creating `~/.multi-search/`.
pub(crate) fn write(path: &Path, map: &Map<String, Value>) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent).map_err(|_| "无法创建 ~/.multi-search 目录".to_string())?;
    }
    let mut body = serde_json::to_vec_pretty(map).map_err(|_| "无法序列化密钥文件".to_string())?;
    body.push(b'\n');
    crate::secure_temp::replace_private_file(path, &body).map_err(|_| "无法写入密钥文件".to_string())
}

// Match state/credential_lock.py. Keep the handle alive across rename, including
// on the first write. Dropping it also releases the lock on every error path.
fn writer_lock(parent: &Path) -> Result<std::fs::File, String> {
    const ERROR: &str = "无法锁定密钥文件";
    std::fs::create_dir_all(parent).map_err(|_| "无法创建 ~/.multi-search 目录")?;
    let start = Instant::now();
    #[cfg(unix)]
    let directory = std::fs::File::open(parent).map_err(|_| ERROR)?;
    loop {
        #[cfg(unix)]
        match directory.try_lock() {
            Ok(()) => return Ok(directory),
            Err(std::fs::TryLockError::WouldBlock) => (),
            Err(_) => return Err(ERROR.into()),
        }
        #[cfg(windows)]
        {
            use std::io::ErrorKind;
            use std::os::windows::fs::OpenOptionsExt;
            const FILE_FLAG_DELETE_ON_CLOSE: u32 = 0x04000000;
            match std::fs::OpenOptions::new()
                .write(true).create_new(true).share_mode(0)
                .custom_flags(FILE_FLAG_DELETE_ON_CLOSE)
                .open(parent.join(".credentials.lock"))
            {
                Ok(file) => return Ok(file),
                Err(e) if matches!(e.kind(), ErrorKind::AlreadyExists | ErrorKind::PermissionDenied) => (),
                Err(_) => return Err(ERROR.into()),
            }
        }
        if start.elapsed() >= Duration::from_secs(5) {
            return Err("密钥文件正在使用，请稍后重试".into());
        }
        std::thread::sleep(Duration::from_millis(20));
    }
}

/// Read-modify-write of one entry. `change` gets the current value of `name` and returns the new
/// one (`None` removes it). Every other entry, known or not, is written back unchanged. Nothing is
/// written when `change` fails or leaves the entry as it was.
pub(crate) fn update<T>(
    variables: &BTreeMap<String, String>,
    name: &str,
    change: impl FnOnce(Option<&Value>) -> Result<(Option<Value>, T), String>,
) -> Result<T, String> {
    let path = prepare(variables)?;
    let _lock = writer_lock(path.parent().expect("keys file has a parent"))?;
    let mut map = read(&path)?;
    let before = map.get(name).cloned();
    let (after, result) = change(before.as_ref())?;
    if after == before {
        return Ok(result);
    }
    match after {
        Some(value) => {
            map.insert(name.to_string(), value);
        }
        None => {
            map.remove(name);
        }
    }
    write(&path, &map)?;
    Ok(result)
}

#[cfg(test)]
#[path = "../tests/m12_credential_lock.rs"]
mod m12_credential_lock;

#[cfg(test)]
mod l05_home_resolution {
    use super::*;
    use std::process::Command;

    fn vars(pairs: &[(&str, &str)]) -> BTreeMap<String, String> {
        pairs.iter().map(|(k, v)| ((*k).to_string(), (*v).to_string())).collect()
    }

    fn python_bin() -> &'static str {
        for candidate in ["python", "python3"] {
            if Command::new(candidate)
                .args(["-c", "import sys; assert sys.version_info >= (3, 10)"])
                .status()
                .is_ok_and(|s| s.success())
            {
                return candidate;
            }
        }
        panic!("python >= 3.10 is required for cross-language L05 parity test");
    }

    #[test]
    fn shared_home_matrix_matches_config_db_settings_and_python() {
        let base = std::env::temp_dir().join(format!("l05-rust-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&base);
        let profile = base.join("profile");
        let posix_home = base.join("posix-home");
        let missing = base.join("does-not-exist");
        std::fs::create_dir_all(&profile).unwrap();
        std::fs::create_dir_all(&posix_home).unwrap();

        let p = profile.to_string_lossy().into_owned();
        let h = posix_home.to_string_lossy().into_owned();
        let m = missing.to_string_lossy().into_owned();

        let cases: &[(&str, Vec<(&str, &str)>, Option<PathBuf>)] = &[
            ("conflict", vec![("USERPROFILE", &p), ("HOME", &h)], Some(profile.clone())),
            ("only_userprofile", vec![("USERPROFILE", &p)], Some(profile.clone())),
            ("only_home", vec![("HOME", &h)], Some(posix_home.clone())),
            ("empty_userprofile", vec![("USERPROFILE", ""), ("HOME", &h)], Some(posix_home.clone())),
            ("empty_home", vec![("USERPROFILE", &p), ("HOME", "")], Some(profile.clone())),
            ("homedrive_homepath", vec![("HOMEDRIVE", "C:"), ("HOMEPATH", "\\Users\\synthetic")], Some(PathBuf::from("C:\\Users\\synthetic"))),
            ("partial_homedrive", vec![("HOMEDRIVE", "C:")], None),
            ("partial_homepath", vec![("HOMEPATH", "\\Users\\synthetic")], None),
            ("empty_homedrive", vec![("HOMEDRIVE", ""), ("HOMEPATH", "\\Users\\synthetic")], None),
            ("all_empty", vec![("USERPROFILE", ""), ("HOME", ""), ("HOMEDRIVE", ""), ("HOMEPATH", "")], None),
            ("all_missing", vec![], None),
            ("nonexistent_userprofile", vec![("USERPROFILE", &m), ("HOME", &h)], Some(missing.clone())),
        ];

        let repo_root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
        let py = python_bin();

        for (label, pairs, expected_home) in cases {
            let map = vars(pairs);
            let env = crate::RuntimeEnvironment {
                app_path: vec![],
                user_path: vec![],
                variables: map.clone(),
                cwd: base.clone(),
            };
            assert_eq!(crate::config_db::home_directory(&map), *expected_home, "{label}: config_db::home_directory");
            assert_eq!(
                path(&map),
                expected_home.as_ref().map(|d| d.join(".multi-search").join("keys.json")),
                "{label}: keys_file::path"
            );
            assert_eq!(
                crate::config_db::path(&map),
                expected_home.as_ref().map(|d| d.join(".multi-search").join("config.sqlite")),
                "{label}: config_db::path"
            );
            assert_eq!(
                crate::settings::user_config_path(&env),
                expected_home.as_ref().map(|d| d.join(".multi-search/multi-search-config.json")),
                "{label}: settings::user_config_path"
            );

            // Cross-language check against Python support.home.home_from_environment.
            let payload = serde_json::to_string(&map).unwrap();
            let output = Command::new(py)
                .current_dir(&repo_root)
                .args([
                    "-B",
                    "-c",
                    "import json, sys; from multi_search_mcp.src.support.home import home_from_environment; r = home_from_environment(json.loads(sys.argv[1])); print('' if r is None else str(r))",
                    &payload,
                ])
                .output()
                .expect("run python home_from_environment");
            assert!(output.status.success(), "{label}: python failed: {}", String::from_utf8_lossy(&output.stderr));
            let py_home = String::from_utf8(output.stdout).unwrap().trim_end_matches(&['\r', '\n'][..]).to_string();
            let rust_home = expected_home.as_ref().map(|d| d.to_string_lossy().into_owned()).unwrap_or_default();
            assert_eq!(py_home, rust_home, "{label}: python vs rust mismatch");
        }

        // Explicit MULTI_SEARCH_CONFIG_DB stays literal even when USERPROFILE/HOME are set.
        let explicit = vars(&[
            ("USERPROFILE", &p),
            ("HOME", &h),
            ("MULTI_SEARCH_CONFIG_DB", "~/literal-config.sqlite"),
        ]);
        assert_eq!(crate::config_db::path(&explicit), Some(PathBuf::from("~/literal-config.sqlite")));

        // Missing USERPROFILE dir with legacy data under HOME must never copy from HOME.
        let posix_dir = posix_home.join(".multi-search");
        std::fs::create_dir_all(&posix_dir).unwrap();
        std::fs::write(posix_home.join(".search-keys.json"), r#"{"brave":"posix-legacy"}"#).unwrap();
        std::fs::write(posix_dir.join("keys.json"), r#"{"brave":"posix-current"}"#).unwrap();
        let conflict_missing = vars(&[("USERPROFILE", &m), ("HOME", &h)]);
        let prepared = prepare(&conflict_missing).unwrap();
        assert_eq!(prepared, missing.join(".multi-search").join("keys.json"));
        assert!(!missing.exists());

        // Legacy copy occurs only inside the resolved USERPROFILE home.
        std::fs::write(profile.join(".search-keys.json"), r#"{"tavily":"profile-legacy"}"#).unwrap();
        let conflict_profile = vars(&[("USERPROFILE", &p), ("HOME", &h)]);
        let prepared_profile = prepare(&conflict_profile).unwrap();
        assert_eq!(prepared_profile, profile.join(".multi-search").join("keys.json"));
        let copied: Value = serde_json::from_str(&std::fs::read_to_string(&prepared_profile).unwrap()).unwrap();
        assert_eq!(copied, serde_json::json!({"tavily": "profile-legacy"}));

        let _ = std::fs::remove_dir_all(&base);
    }
}
