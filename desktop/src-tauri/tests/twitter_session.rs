//! X session status boundary: Chrome provider allowlist, managed-cookie adoption after login, the
//! fixed managed-CLI argv, fingerprint-only payload parsing and localized failures.
mod common;

use multi_search_desktop::settings::SettingsInput;
use multi_search_desktop::{
    cookie_fixture, oauth_login_fixture, settings_fixture, twitter_session_fixture as session,
};
use std::{collections::BTreeMap, path::PathBuf, time::Duration};

struct Sandbox(PathBuf);
impl Sandbox {
    fn new() -> Self {
        static NEXT: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
        let path = std::env::temp_dir().join(format!(
            "ms-twitter-session-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, std::sync::atomic::Ordering::Relaxed)
        ));
        let _ = std::fs::remove_dir_all(&path);
        std::fs::create_dir_all(&path).unwrap();
        Self(path)
    }
    fn env(&self) -> multi_search_desktop::RuntimeEnvironment {
        multi_search_desktop::RuntimeEnvironment {
            app_path: vec![],
            user_path: vec![],
            cwd: self.0.clone(),
            variables: BTreeMap::from([
                ("HOME".into(), self.0.to_string_lossy().into_owned()),
                ("USERPROFILE".into(), self.0.to_string_lossy().into_owned()),
            ]),
        }
    }
    fn managed(&self) -> PathBuf {
        self.0.join(".multi-search").join("twitter-cookies.json")
    }
}
impl Drop for Sandbox {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

fn settings(path: Option<String>) -> SettingsInput {
    SettingsInput {
        route: "default".into(),
        timeout: None,
        disabled_sources: vec![],
        routes: None,
        twitter_cookies_path: path,
        scrape_backends: None,
        ranking: None,
        max_results_per_site: None,
    }
}

#[test]
fn chrome_login_accepts_twitter_and_still_requires_the_catalog_web_declaration() {
    assert_eq!(
        oauth_login_fixture::validate_chrome("brave").unwrap(),
        "brave"
    );
    assert_eq!(oauth_login_fixture::validate_chrome("exa").unwrap(), "exa");
    assert_eq!(
        oauth_login_fixture::validate_chrome("twitter").unwrap(),
        "twitter"
    );
    for bad in ["", " Twitter ", "parallel", "firecrawl", "unknown"] {
        assert!(
            oauth_login_fixture::validate_chrome(bad).is_err(),
            "{bad} must not be accepted"
        );
    }
}

#[test]
fn managed_login_sets_the_cookie_setting_only_when_unset_or_already_managed() {
    let s = Sandbox::new();
    let env = s.env();
    settings_fixture::save(&env, &settings(None)).unwrap();

    let adopted = cookie_fixture::adopt_managed_after_login(&env).unwrap();
    let managed = s.managed().to_string_lossy().into_owned();
    assert_eq!(adopted.as_deref(), Some(managed.as_str()));
    assert_eq!(
        settings_fixture::view(&env).twitter_cookies_path.as_deref(),
        Some(managed.as_str())
    );

    // An explicit user file is never overwritten by a later Chrome login.
    settings_fixture::save(&env, &settings(Some("/elsewhere/cookies.json".into()))).unwrap();
    let kept = cookie_fixture::adopt_managed_after_login(&env).unwrap();
    assert_eq!(kept.as_deref(), Some("/elsewhere/cookies.json"));
    assert_eq!(
        settings_fixture::view(&env).twitter_cookies_path.as_deref(),
        Some("/elsewhere/cookies.json")
    );
}

#[test]
fn session_cli_has_fixed_arguments_and_never_copies_unknown_fields() {
    let profile = common::Profile::new();
    let cli = profile.root.join(multi_search_desktop::CLI_FILE_NAME);
    let args_path = profile.root.join("session-args.json");
    let mut environment = profile.environment.clone();
    environment
        .variables
        .insert("FIXTURE_TWITTER_SESSION".into(), "extra".into());
    environment.variables.insert(
        "FIXTURE_ARGS_PATH".into(),
        args_path.to_string_lossy().into_owned(),
    );

    let view = session::view(&environment, &cli, true).unwrap();
    assert!(view.configured);
    assert_eq!(view.source, "settings");
    assert_eq!(
        view.path_display.as_deref(),
        Some("~/.multi-search/twitter-cookies.json")
    );
    assert_eq!(view.auth_token_fp.as_deref(), Some("sha256:aaaa1111"));
    assert_eq!(view.ct0_fp.as_deref(), Some("sha256:bbbb2222"));
    assert_eq!(view.screen_name.as_deref(), Some("fixture_x"));
    assert_eq!(view.name.as_deref(), Some("Fixture X"));
    assert_eq!(view.status, "valid");
    let serialized = serde_json::to_string(&view).unwrap();
    assert!(!serialized.contains("synthetic-cookie-secret"));
    assert!(!serialized.contains("synthetic-ct0-secret"));

    let args: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(args_path).unwrap()).unwrap();
    assert_eq!(
        args,
        serde_json::json!(["session", "status", "twitter", "--verify", "--format", "json"])
    );
    assert_eq!(
        session::args(false),
        vec!["session", "status", "twitter", "--format", "json"]
    );
}

#[test]
fn session_source_is_chrome_only_while_the_metadata_fingerprints_match() {
    let profile = common::Profile::new();
    let cli = profile.root.join(multi_search_desktop::CLI_FILE_NAME);
    let mut environment = profile.environment.clone();
    environment
        .variables
        .insert("FIXTURE_TWITTER_SESSION".into(), "extra".into());

    let record = profile
        .root
        .join(".multi-search")
        .join("twitter-session.json");
    std::fs::create_dir_all(record.parent().unwrap()).unwrap();
    std::fs::write(
        &record,
        r#"{"source":"chrome","auth_token_fp":"sha256:aaaa1111","ct0_fp":"sha256:bbbb2222"}"#,
    )
    .unwrap();
    assert_eq!(
        session::view(&environment, &cli, false)
            .unwrap()
            .session_source
            .as_deref(),
        Some("chrome")
    );

    std::fs::write(
        &record,
        r#"{"source":"chrome","auth_token_fp":"sha256:ffff9999","ct0_fp":"sha256:bbbb2222"}"#,
    )
    .unwrap();
    assert_eq!(
        session::view(&environment, &cli, false)
            .unwrap()
            .session_source,
        None
    );
}

#[test]
fn session_errors_are_localized_and_never_echo_cli_output() {
    assert_eq!(
        session::interpret(true, None, false, "").unwrap_err(),
        "读取 X 会话状态超时，请稍后重试。"
    );
    assert_eq!(
        session::interpret(false, Some(0), true, "{}").unwrap_err(),
        "CLI 返回的 X 会话状态过大，无法读取。"
    );
    assert_eq!(
        session::interpret(false, Some(1), false, "").unwrap_err(),
        "读取 X 会话状态失败，请检查 CLI 后重试。"
    );
    assert_eq!(
        session::interpret(false, Some(0), false, "not-json").unwrap_err(),
        "CLI 未返回有效的 X 会话状态。"
    );
}

#[test]
fn a_hanging_cli_hits_the_session_timeout() {
    let profile = common::Profile::new();
    let cli = profile.root.join(multi_search_desktop::CLI_FILE_NAME);
    let mut environment = profile.environment.clone();
    environment
        .variables
        .insert("FIXTURE_TWITTER_SESSION".into(), "hang".into());
    let started = std::time::Instant::now();
    let error = session::view_with_timeout(&environment, &cli, false, Duration::from_millis(300))
        .unwrap_err();
    assert_eq!(error, "读取 X 会话状态超时，请稍后重试。");
    assert!(started.elapsed() < Duration::from_secs(5));
}
