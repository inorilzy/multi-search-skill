//! X session status boundary: Chrome provider allowlist, the fixed managed-CLI argv, fingerprint-only payload parsing and localized failures.
mod common;

use multi_search_desktop::{oauth_login_fixture, twitter_session_fixture as session};
use std::time::Duration;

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
