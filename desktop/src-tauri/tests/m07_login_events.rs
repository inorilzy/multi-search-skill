//! M07 regression: preserve Parallel `needs_search_key` and X Chrome `path_conflict`, safe
//! completion explanation, and `effective_source` from real CLI JSONL through Rust to the UI
//! contract, while staying compatible with legacy events and redacting credentials.
mod common;

use multi_search_desktop::{
    dashboard_login::{DashboardLoginResult, DashboardLogins},
    oauth_login::OAuthLoginStatus,
    oauth_login_fixture as oauth, DesktopManager,
};
use std::{
    path::PathBuf,
    process::Command,
    sync::{Arc, Mutex, OnceLock},
    thread,
    time::{Duration, Instant},
};

static M07_FIXTURE: OnceLock<PathBuf> = OnceLock::new();

const FIXTURE_SOURCE: &str = r#"
use std::{env, fs, io::{self, Write}, path::PathBuf, thread, time::Duration};

fn main() {
    let args: Vec<String> = env::args().skip(1).collect();
    if args.first().map(String::as_str) == Some("--version") {
        println!("multi-search 0.4.3");
        return;
    }
    if args.first().map(String::as_str) == Some("doctor") {
        println!("{{\"config_storage\":{{\"backend\":\"keys-file\",\"schema_version\":1}}}}");
        return;
    }
    if args.first().map(String::as_str) == Some("login") {
        if let Ok(path) = env::var("FIXTURE_ENV_DUMP_PATH") {
            let twitter_path = env::var("TWITTER_COOKIES_PATH").unwrap_or_default();
            let exa_key_present = env::var("EXA_API_KEY").is_ok();
            let body = format!(
                "{{\"twitter_cookies_path\":\"{}\",\"exa_key_present\":{}}}",
                twitter_path.replace('\\', "\\\\").replace('"', "\\\""),
                exa_key_present
            );
            fs::write(path, body).unwrap();
        }
        if let (Ok(home), Ok(keys_json)) = (env::var("HOME"), env::var("FIXTURE_WRITE_KEYS_JSON")) {
            let keys_path = PathBuf::from(home).join(".multi-search").join("keys.json");
            if let Some(parent) = keys_path.parent() {
                fs::create_dir_all(parent).unwrap();
            }
            fs::write(keys_path, keys_json).unwrap();
        }
        if let Ok(events_file) = env::var("FIXTURE_LOGIN_EVENTS_FILE") {
            let text = fs::read_to_string(events_file).unwrap();
            let mut stdout = io::stdout();
            for line in text.lines() {
                if !line.trim().is_empty() {
                    writeln!(stdout, "{line}").unwrap();
                    stdout.flush().unwrap();
                }
            }
        }
        if env::var("FIXTURE_LOGIN_HANG").as_deref() == Ok("1") {
            thread::sleep(Duration::from_secs(30));
        }
    }
}
"#;

fn m07_fixture_cli() -> PathBuf {
    M07_FIXTURE
        .get_or_init(|| {
            let stem = std::env::current_exe()
                .ok()
                .and_then(|path| path.file_stem().map(|s| s.to_string_lossy().into_owned()))
                .unwrap_or_else(|| "m07".to_string());
            let dir = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("target");
            std::fs::create_dir_all(&dir).unwrap();
            let src = dir.join(format!("fixture-m07-login-{stem}.rs"));
            let bin = dir.join(format!("fixture-m07-login-{stem}.exe"));
            let tmp = bin.with_extension(format!("tmp-{}", std::process::id()));
            std::fs::write(&src, FIXTURE_SOURCE).unwrap();
            let output = Command::new("rustc")
                .args(["--edition=2021"])
                .arg(&src)
                .args(["-o"])
                .arg(&tmp)
                .output()
                .unwrap();
            assert!(
                output.status.success(),
                "failed to build m07 fixture CLI: {}",
                String::from_utf8_lossy(&output.stderr)
            );
            std::fs::rename(&tmp, &bin).unwrap();
            bin
        })
        .clone()
}

fn setup_profile(events: &[&str]) -> (common::Profile, PathBuf) {
    let mut profile = common::Profile::new();
    let cli = profile.root.join(multi_search_desktop::CLI_FILE_NAME);
    std::fs::copy(m07_fixture_cli(), &cli).unwrap();
    let events_file = profile.root.join("login-events.jsonl");
    std::fs::write(&events_file, format!("{}\n", events.join("\n"))).unwrap();
    profile.environment.variables.insert(
        "FIXTURE_LOGIN_EVENTS_FILE".into(),
        events_file.to_string_lossy().into_owned(),
    );
    (profile, cli)
}

fn write_settings_db(profile: &mut common::Profile, data: serde_json::Value) -> PathBuf {
    let path = profile.root.join("config.sqlite");
    let connection = rusqlite::Connection::open(&path).unwrap();
    connection
        .execute_batch(
            "CREATE TABLE credentials(provider TEXT PRIMARY KEY, encrypted_value BLOB NOT NULL, saved_at REAL NOT NULL); \
             CREATE TABLE settings(id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL); \
             PRAGMA user_version=1;",
        )
        .unwrap();
    connection
        .execute(
            "INSERT INTO settings(id,data) VALUES(1,?1)",
            [data.to_string()],
        )
        .unwrap();
    profile.environment.variables.insert(
        "MULTI_SEARCH_CONFIG_DB".into(),
        path.to_string_lossy().into_owned(),
    );
    path
}

fn wait_for(
    logins: &multi_search_desktop::oauth_login::OAuthLogins,
    id: u64,
    predicate: impl Fn(&OAuthLoginStatus) -> bool,
) -> OAuthLoginStatus {
    let started = Instant::now();
    loop {
        let state = oauth::poll(logins, id).unwrap();
        if predicate(&state) {
            return state;
        }
        assert!(
            started.elapsed() < Duration::from_secs(10),
            "timed out waiting for login {id}; last state: {state:?}"
        );
        thread::sleep(Duration::from_millis(10));
    }
}

#[test]
fn parallel_real_jsonl_preserves_needs_search_key_and_preceding_notice() {
    let (profile, cli) = setup_profile(&[
        r#"{"event":"open_url","url":"https://platform.parallel.ai/device?user_code=ABCD-EFGH","user_code":"ABCD-EFGH"}"#,
        r#"{"event":"waiting"}"#,
        r#"{"event":"notice","message":"已登录，但自动创建搜索 Key 失败：missing scope"}"#,
        r#"{"event":"complete","credential":"parallel_account","needs_search_key":true}"#,
    ]);
    let opened = Arc::new(Mutex::new(Vec::new()));
    let logins = oauth::manager(opened);
    let id = oauth::start(&logins, &profile.environment, &cli, "parallel").unwrap();
    let complete = wait_for(&logins, id, |s| s.phase == "complete");
    assert_eq!(complete.provider, "parallel");
    assert_eq!(complete.needs_search_key, Some(true));
    assert_eq!(complete.path_conflict, None);
    assert_eq!(
        complete.message.as_deref(),
        Some("已登录，但自动创建搜索 Key 失败：missing scope")
    );
    let wire: serde_json::Value = serde_json::to_value(&complete).unwrap();
    assert_eq!(wire["needs_search_key"], serde_json::json!(true));
    assert!(wire.get("path_conflict").is_none());
}

#[test]
fn parallel_false_and_legacy_missing_needs_search_key_stay_compatible() {
    let (profile_false, cli_false) = setup_profile(&[
        r#"{"event":"open_url","url":"https://platform.parallel.ai/device?user_code=WXYZ-1234","user_code":"WXYZ-1234"}"#,
        r#"{"event":"waiting"}"#,
        r#"{"event":"complete","credential":"parallel_account","needs_search_key":false}"#,
    ]);
    let logins_false = oauth::manager(Arc::new(Mutex::new(Vec::new())));
    let id_false = oauth::start(&logins_false, &profile_false.environment, &cli_false, "parallel").unwrap();
    let state_false = wait_for(&logins_false, id_false, |s| s.phase == "complete");
    assert_eq!(state_false.needs_search_key, Some(false));
    assert_eq!(
        serde_json::to_value(&state_false).unwrap()["needs_search_key"],
        serde_json::json!(false)
    );

    let (profile_legacy, cli_legacy) = setup_profile(&[
        r#"{"event":"open_url","url":"https://platform.parallel.ai/device?user_code=OLD-0001","user_code":"OLD-0001"}"#,
        r#"{"event":"waiting"}"#,
        r#"{"event":"complete","credential":"parallel_account"}"#,
    ]);
    let logins_legacy = oauth::manager(Arc::new(Mutex::new(Vec::new())));
    let id_legacy = oauth::start(&logins_legacy, &profile_legacy.environment, &cli_legacy, "parallel").unwrap();
    let state_legacy = wait_for(&logins_legacy, id_legacy, |s| s.phase == "complete");
    assert_eq!(state_legacy.needs_search_key, None);
    assert!(serde_json::to_value(&state_legacy).unwrap().get("needs_search_key").is_none());
}

#[test]
fn twitter_chrome_no_conflict_reports_keys_file_and_safe_message() {
    let (profile, _) = setup_profile(&[
        r#"{"event":"waiting","message":"请在 Chrome 允许连接；随后会在现有 Chrome 中打开服务商页面，复用已有登录。"}"#,
        r#"{"event":"waiting","message":"已取得 X 登录会话，正在验证账号。"}"#,
        r#"{"event":"complete","provider":"twitter","credential":"twitter","message":"已从 Chrome 保存 X 登录会话：@alice","path_conflict":false}"#,
    ]);
    let manager = DesktopManager::new(profile.environment.clone());
    let logins = DashboardLogins::default();
    let outcome = logins.login(&manager, "twitter").unwrap();
    assert_eq!(
        outcome,
        DashboardLoginResult {
            completed: true,
            path_conflict: Some(false),
            message: Some("已从 Chrome 保存 X 登录会话：@alice".into()),
            effective_source: Some("keys_file".into()),
        }
    );
}

#[test]
fn twitter_chrome_settings_path_conflict_preserves_conflict_and_effective_source() {
    let (mut profile, _) = setup_profile(&[
        r#"{"event":"waiting","message":"已取得 X 登录会话，正在验证账号。"}"#,
        r#"{"event":"complete","provider":"twitter","credential":"twitter","message":"已从 Chrome 保存 X 登录会话：@alice。环境变量或设置中的 Cookie 文件路径优先于 keys.json，清空该路径后本次登录才会生效。","path_conflict":true}"#,
    ]);
    let cookies_path = profile.root.join("settings-cookies.json");
    write_settings_db(
        &mut profile,
        serde_json::json!({ "twitter_cookies_path": cookies_path.to_string_lossy() }),
    );
    let manager = DesktopManager::new(profile.environment.clone());
    let logins = DashboardLogins::default();
    let outcome = logins.login(&manager, "twitter").unwrap();
    assert!(outcome.completed);
    assert_eq!(outcome.path_conflict, Some(true));
    assert_eq!(outcome.effective_source.as_deref(), Some("settings"));
    assert!(outcome
        .message
        .as_deref()
        .is_some_and(|m| m.contains("@alice") && m.contains("Cookie 文件路径优先于 keys.json")));
}

#[test]
fn twitter_chrome_env_path_conflict_forwards_only_twitter_cookies_path_and_outranks_settings() {
    let (mut profile, _) = setup_profile(&[
        r#"{"event":"waiting","message":"已取得 X 登录会话，正在验证账号。"}"#,
        r#"{"event":"complete","provider":"twitter","credential":"twitter","message":"已从 Chrome 保存 X 登录会话：@bob。环境变量或设置中的 Cookie 文件路径优先于 keys.json，清空该路径后本次登录才会生效。","path_conflict":true}"#,
    ]);
    let env_cookies = profile.root.join("env-cookies.json");
    let settings_cookies = profile.root.join("settings-cookies.json");
    let dump_path = profile.root.join("twitter-env-dump.json");
    write_settings_db(
        &mut profile,
        serde_json::json!({ "twitter_cookies_path": settings_cookies.to_string_lossy() }),
    );
    profile.environment.variables.insert(
        "TWITTER_COOKIES_PATH".into(),
        env_cookies.to_string_lossy().into_owned(),
    );
    profile
        .environment
        .variables
        .insert("EXA_API_KEY".into(), "synthetic-exa-secret-12345".into());
    profile.environment.variables.insert(
        "FIXTURE_ENV_DUMP_PATH".into(),
        dump_path.to_string_lossy().into_owned(),
    );

    let manager = DesktopManager::new(profile.environment.clone());
    let logins = DashboardLogins::default();
    let outcome = logins.login(&manager, "twitter").unwrap();
    assert!(outcome.completed);
    assert_eq!(outcome.path_conflict, Some(true));
    assert_eq!(outcome.effective_source.as_deref(), Some("env"));

    let dumped: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(&dump_path).unwrap()).unwrap();
    assert_eq!(
        dumped["twitter_cookies_path"].as_str(),
        Some(env_cookies.to_string_lossy().as_ref())
    );
    assert_eq!(dumped["exa_key_present"], serde_json::json!(false));

    // Brave Chrome login must NOT receive TWITTER_COOKIES_PATH.
    let brave_dump = profile.root.join("brave-env-dump.json");
    let mut brave_profile = profile;
    let brave_events = brave_profile.root.join("brave-events.jsonl");
    std::fs::write(
        &brave_events,
        "{\"event\":\"waiting\"}\n{\"event\":\"complete\",\"provider\":\"brave\",\"credential\":\"brave_dashboard\",\"message\":\"已从 Chrome 保存此服务商的登录会话，额度查询已验证。\"}\n",
    )
    .unwrap();
    brave_profile.environment.variables.insert(
        "FIXTURE_LOGIN_EVENTS_FILE".into(),
        brave_events.to_string_lossy().into_owned(),
    );
    brave_profile.environment.variables.insert(
        "FIXTURE_ENV_DUMP_PATH".into(),
        brave_dump.to_string_lossy().into_owned(),
    );
    let brave_manager = DesktopManager::new(brave_profile.environment.clone());
    let brave_outcome = DashboardLogins::default().login(&brave_manager, "brave").unwrap();
    assert!(brave_outcome.completed);
    assert_eq!(brave_outcome.effective_source, None);
    let brave_dumped: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(&brave_dump).unwrap()).unwrap();
    assert_eq!(brave_dumped["twitter_cookies_path"], serde_json::json!(""));
    assert_eq!(brave_dumped["exa_key_present"], serde_json::json!(false));
}

#[test]
fn twitter_chrome_legacy_complete_missing_fields_handles_no_conflict_settings_env_and_unreadable() {
    let legacy = &[r#"{"event":"complete","provider":"twitter","credential":"twitter"}"#];

    // 1. No conflict
    let (profile_clean, _) = setup_profile(legacy);
    let clean = DashboardLogins::default()
        .login(&DesktopManager::new(profile_clean.environment.clone()), "twitter")
        .unwrap();
    assert_eq!(
        clean,
        DashboardLoginResult {
            completed: true,
            path_conflict: Some(false),
            message: None,
            effective_source: Some("keys_file".into()),
        }
    );

    // 2. Settings path conflict
    let (mut profile_settings, _) = setup_profile(legacy);
    write_settings_db(
        &mut profile_settings,
        serde_json::json!({ "twitter_cookies_path": "/synthetic/cookies.json" }),
    );
    let settings_res = DashboardLogins::default()
        .login(&DesktopManager::new(profile_settings.environment.clone()), "twitter")
        .unwrap();
    assert_eq!(settings_res.path_conflict, Some(true));
    assert_eq!(settings_res.effective_source.as_deref(), Some("settings"));
    assert_eq!(settings_res.message, None);

    // 3. Env path conflict
    let (mut profile_env, _) = setup_profile(legacy);
    profile_env
        .environment
        .variables
        .insert("TWITTER_COOKIES_PATH".into(), "/synthetic/env.json".into());
    let env_res = DashboardLogins::default()
        .login(&DesktopManager::new(profile_env.environment.clone()), "twitter")
        .unwrap();
    assert_eq!(env_res.path_conflict, Some(true));
    assert_eq!(env_res.effective_source.as_deref(), Some("env"));

    // 4. Unreadable config database -> conflict reported without guessing keys_file
    let (mut profile_bad, _) = setup_profile(legacy);
    let bad_db = profile_bad.root.join("corrupt.sqlite");
    std::fs::write(&bad_db, b"not-a-sqlite-file").unwrap();
    profile_bad.environment.variables.insert(
        "MULTI_SEARCH_CONFIG_DB".into(),
        bad_db.to_string_lossy().into_owned(),
    );
    let bad_res = DashboardLogins::default()
        .login(&DesktopManager::new(profile_bad.environment.clone()), "twitter")
        .unwrap();
    assert_eq!(bad_res.path_conflict, Some(true));
    assert_eq!(bad_res.effective_source, None);
}

#[test]
fn completion_messages_scrub_persisted_cookies_env_paths_and_inline_tokens() {
    let secret_auth = "synthetic-persisted-auth-token-98765";
    let secret_ct0 = "synthetic-persisted-ct0-token-54321";
    let env_path = "/tmp/synthetic-secret-twitter-cookies.json";
    let msg = format!(
        "已从 Chrome 保存 X 登录会话：@alice；{secret_auth} {secret_ct0} {env_path} auth_token=inline-auth-0001 ct0=inline-ct0-0002 Bearer inline-bearer-0003"
    );
    let complete_line = serde_json::json!({
        "event": "complete",
        "provider": "twitter",
        "credential": "twitter",
        "message": msg,
        "path_conflict": true,
    })
    .to_string();
    let (mut profile, _) = setup_profile(&[&complete_line]);
    profile
        .environment
        .variables
        .insert("TWITTER_COOKIES_PATH".into(), env_path.into());
    profile.environment.variables.insert(
        "FIXTURE_WRITE_KEYS_JSON".into(),
        serde_json::json!({
            "twitter": {
                "auth_token": secret_auth,
                "ct0": secret_ct0,
            }
        })
        .to_string(),
    );

    let outcome = DashboardLogins::default()
        .login(&DesktopManager::new(profile.environment.clone()), "twitter")
        .unwrap();
    let message = outcome.message.expect("scrubbed message should remain");
    assert!(message.contains("@alice"), "safe handle should remain: {message}");
    assert!(message.contains("[REDACTED]"), "secrets should be redacted: {message}");
    for secret in [
        secret_auth,
        secret_ct0,
        env_path,
        "inline-auth-0001",
        "inline-ct0-0002",
        "inline-bearer-0003",
    ] {
        assert!(!message.contains(secret), "secret {secret} leaked in: {message}");
    }
}
