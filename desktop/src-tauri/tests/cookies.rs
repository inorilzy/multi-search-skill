//! Cookie import in file mode against a disposable HOME and settings database only.
use multi_search_desktop::{cookie, RuntimeEnvironment};
use std::{collections::BTreeMap, path::PathBuf};
mod m03;
struct Sandbox(PathBuf);
impl Sandbox {
    fn new() -> Self {
        static NEXT: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
        let path = std::env::temp_dir().join(format!("ms-cookie-{}-{}", std::process::id(), NEXT.fetch_add(1, std::sync::atomic::Ordering::Relaxed)));
        let _ = std::fs::remove_dir_all(&path);
        std::fs::create_dir_all(&path).unwrap();
        Self(path)
    }
    fn env(&self) -> RuntimeEnvironment {
        RuntimeEnvironment { app_path: vec![], user_path: vec![], cwd: self.0.clone(), variables: BTreeMap::from([("HOME".into(), self.0.to_string_lossy().into_owned())]) }
    }
    fn env_with(&self, extra: &[(&str, String)]) -> RuntimeEnvironment {
        let mut env = self.env();
        for (k, v) in extra {
            env.variables.insert((*k).into(), v.clone());
        }
        env
    }
    fn db(&self) -> PathBuf { self.0.join(".multi-search").join("config.sqlite") }
    fn user_json(&self) -> PathBuf { self.0.join(".multi-search").join("multi-search-config.json") }
    fn seed_user_json(&self, body: &[u8]) {
        std::fs::create_dir_all(self.user_json().parent().unwrap()).unwrap();
        std::fs::write(self.user_json(), body).unwrap();
    }
    fn managed(&self) -> PathBuf { self.0.join(".multi-search").join("twitter-cookies.json") }
    fn source(&self) -> PathBuf { self.0.join("cookies.json") }
    fn seed(&self) -> Vec<u8> {
        let raw = b"\xef\xbb\xbf{\"auth_token\":\"synthetic-auth-0123456789\",\"ct0\":\"synthetic-csrf-0123456789\",\"guest_id\":\"guest\"}".to_vec();
        std::fs::write(self.source(), &raw).unwrap();
        raw
    }
    fn settings(&self) -> serde_json::Value {
        let c = rusqlite::Connection::open(self.db()).unwrap();
        let raw: String = c.query_row("SELECT data FROM settings WHERE id=1", [], |r| r.get(0)).unwrap();
        serde_json::from_str(&raw).unwrap()
    }
    fn settings_count(&self) -> i64 {
        let c = rusqlite::Connection::open(self.db()).unwrap();
        c.query_row("SELECT count(*) FROM settings", [], |r| r.get(0)).unwrap()
    }
    fn set_settings(&self, body: &str) {
        // Create the schema and the record through the desktop, then replace the record.
        multi_search_desktop::settings_fixture::save(&self.env(), &multi_search_desktop::settings_fixture::SettingsInput {
            route: "default".into(), timeout: None, disabled_sources: vec![], routes: None,
            twitter_cookies_path: None, scrape_backends: None, ranking: None, max_results_per_site: None,
        }).unwrap();
        let c = rusqlite::Connection::open(self.db()).unwrap();
        c.execute("UPDATE settings SET data=?1 WHERE id=1", [body]).unwrap();
    }
}
impl Drop for Sandbox { fn drop(&mut self) { let _ = std::fs::remove_dir_all(&self.0); } }

#[test]
fn confirmation_precedes_io_and_status_is_read_only() {
    let s = Sandbox::new();
    let status = cookie::status(&s.env()).unwrap();
    assert_eq!(status.mode, "file");
    assert!(!status.present);
    assert_eq!(status.path.as_deref(), s.managed().to_str());
    assert_eq!(status.configured_path, None);
    assert!(!s.db().exists());
    assert!(cookie::import(&s.env(), &s.source(), false).unwrap_err().contains("Confirm"));
    assert!(cookie::delete(&s.env(), false).unwrap_err().contains("Confirm"));
    assert!(!s.db().exists());
    assert!(!s.managed().exists());
}

#[test]
fn import_copies_the_file_and_points_the_setting_at_it() {
    let s = Sandbox::new();
    let original = s.seed();
    s.set_settings(r#"{"type":"default","future":42,"twitter_cookies_mode":"managed"}"#);
    let status = cookie::import(&s.env(), &s.source(), true).unwrap();
    assert!(status.present);
    assert_eq!(status.mode, "file");
    let managed = s.managed().to_string_lossy().into_owned();
    assert_eq!(status.configured_path.as_deref(), Some(managed.as_str()));
    // The copy is the validated map (BOM dropped) and the source is untouched.
    let copy: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(s.managed()).unwrap()).unwrap();
    assert_eq!(copy["auth_token"], "synthetic-auth-0123456789");
    assert_eq!(copy["guest_id"], "guest");
    assert_eq!(std::fs::read(s.source()).unwrap(), original);
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        assert_eq!(std::fs::metadata(s.managed()).unwrap().permissions().mode() & 0o777, 0o600);
    }
    // Only twitter_cookies_path changed; unknown fields and the legacy mode key are left alone.
    let settings = s.settings();
    assert_eq!(settings["twitter_cookies_path"], managed.as_str());
    assert_eq!(settings["future"], 42);
    assert_eq!(settings["twitter_cookies_mode"], "managed");
    assert_eq!(multi_search_desktop::settings_fixture::view(&s.env()).twitter_cookies_path.as_deref(), Some(managed.as_str()));
    // Status never carries cookie values.
    let serialized = serde_json::to_string(&cookie::status(&s.env()).unwrap()).unwrap();
    assert!(!serialized.contains("synthetic-auth"));
    // Re-import replaces the copy.
    std::fs::write(s.source(), r#"{"auth_token":"synthetic-auth-2","ct0":"synthetic-csrf-2"}"#).unwrap();
    cookie::import(&s.env(), &s.source(), true).unwrap();
    assert!(std::fs::read_to_string(s.managed()).unwrap().contains("synthetic-auth-2"));
}

#[test]
fn delete_removes_the_copy_and_clears_only_a_matching_setting() {
    let s = Sandbox::new();
    let original = s.seed();
    cookie::import(&s.env(), &s.source(), true).unwrap();
    let gone = cookie::delete(&s.env(), true).unwrap();
    assert!(!gone.present);
    assert_eq!(gone.configured_path, None);
    assert!(!s.managed().exists());
    assert!(s.settings().get("twitter_cookies_path").is_none());
    assert_eq!(std::fs::read(s.source()).unwrap(), original, "the source file is never deleted");
    // A setting that points elsewhere is the user's explicit file: delete leaves it.
    s.set_settings(r#"{"type":"default","twitter_cookies_path":"/elsewhere/cookies.json"}"#);
    let kept = cookie::delete(&s.env(), true).unwrap();
    assert_eq!(kept.configured_path.as_deref(), Some("/elsewhere/cookies.json"));
    assert_eq!(s.settings()["twitter_cookies_path"], "/elsewhere/cookies.json");
}

#[test]
fn invalid_and_oversized_maps_never_echo_or_persist() {
    let s = Sandbox::new();
    for raw in ["broken-secret", "{}", "[]", r#"{"auth_token":5,"ct0":"secret"}"#, r#"{"auth_token":"secret","ct0":"secret","bad-name":"secret"}"#, r#"{"auth_token":"secret\n","ct0":"secret"}"#, r#"{"ct0":"secret"}"#] {
        std::fs::write(s.source(), raw).unwrap();
        let error = cookie::import(&s.env(), &s.source(), true).unwrap_err();
        assert!(!error.contains("secret"), "{error}");
        assert!(!s.db().exists());
        assert!(!s.managed().exists());
        assert_eq!(std::fs::read_to_string(s.source()).unwrap(), raw);
    }
    std::fs::write(s.source(), vec![b'x'; 65_537]).unwrap();
    assert!(cookie::import(&s.env(), &s.source(), true).unwrap_err().contains("64 KiB"));
    assert!(cookie::import(&s.env(), std::path::Path::new("relative.json"), true).is_err());
    assert!(cookie::import(&s.env(), &s.0, true).is_err(), "a directory is not a cookie file");
}

#[cfg(unix)]
#[test]
fn a_symlinked_source_is_refused() {
    let s = Sandbox::new();
    s.seed();
    let link = s.0.join("link.json");
    std::os::unix::fs::symlink(s.source(), &link).unwrap();
    assert!(cookie::import(&s.env(), &link, true).is_err());
    assert!(!s.managed().exists());
}

#[test]
fn import_normalizes_cookie_list_with_domain_filtering_priority_and_noncritical_drops() {
    let s = Sandbox::new();
    let too_long = "a".repeat(4097);
    let raw = serde_json::json!([
        {"name": "auth_token", "value": "synthetic-auth-twitter", "domain": ".twitter.com"},
        {"name": "auth_token", "value": "synthetic-auth-x-first", "domain": ".X.COM"},
        {"name": "auth_token", "value": "synthetic-auth-x-latest", "domain": "api.x.com"},
        {"name": "auth_token", "value": "synthetic-auth-twitter-late", "domain": "twitter.com"},
        {"name": "ct0", "value": "synthetic-ct0-x", "domain": "x.com"},
        {"name": "ct0", "value": "synthetic-ct0-twitter", "domain": ".twitter.com"},
        {"name": "twid", "value": "u=1", "domain": ".twitter.com"},
        {"name": "twid", "value": "u=2", "domain": "mobile.twitter.com"},
        {"name": "lang", "value": "en", "domain": ""},
        {"name": "kdt", "value": "synthetic-kdt"},
        {"name": "other", "value": "ignored", "domain": "google.com"},
        {"name": "lookalike", "value": "ignored", "domain": "notx.com"},
        {"name": "cdn", "value": "ignored", "domain": ".abs.twimg.com"},
        {"name": "bad-name", "value": "ignored", "domain": ".x.com"},
        {"name": "empty_val", "value": "", "domain": ".x.com"},
        {"name": "ctrl_val", "value": "a\nb", "domain": ".x.com"},
        {"name": "long_val", "value": too_long, "domain": ".x.com"}
    ]);
    let mut bytes = b"\xef\xbb\xbf".to_vec();
    bytes.extend_from_slice(serde_json::to_string(&raw).unwrap().as_bytes());
    std::fs::write(s.source(), &bytes).unwrap();

    let status = cookie::import(&s.env(), &s.source(), true).unwrap();
    assert!(status.present);
    assert_eq!(std::fs::read(s.source()).unwrap(), bytes, "source file must remain untouched");

    let copy: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(s.managed()).unwrap()).unwrap();
    let map = copy.as_object().expect("managed copy must be a JSON object");
    assert_eq!(map.get("auth_token").and_then(|v| v.as_str()), Some("synthetic-auth-x-latest"));
    assert_eq!(map.get("ct0").and_then(|v| v.as_str()), Some("synthetic-ct0-x"));
    assert_eq!(map.get("twid").and_then(|v| v.as_str()), Some("u=2"));
    assert_eq!(map.get("lang").and_then(|v| v.as_str()), Some("en"));
    assert_eq!(map.get("kdt").and_then(|v| v.as_str()), Some("synthetic-kdt"));
    for dropped in ["other", "lookalike", "cdn", "bad-name", "empty_val", "ctrl_val", "long_val"] {
        assert!(!map.contains_key(dropped), "{dropped} must be discarded");
    }
}

#[test]
fn import_unwraps_cookies_wrapper_for_list_and_object() {
    let s = Sandbox::new();
    let wrapped_list = r#"{"url":"https://x.com","cookies":[{"name":"auth_token","value":"synthetic-auth-wrap","domain":".x.com"},{"name":"ct0","value":"synthetic-ct0-wrap","domain":".x.com"},{"name":"bad-name","value":"drop","domain":".x.com"}]}"#;
    std::fs::write(s.source(), wrapped_list).unwrap();
    cookie::import(&s.env(), &s.source(), true).unwrap();
    let copy: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(s.managed()).unwrap()).unwrap();
    assert_eq!(copy, serde_json::json!({"auth_token": "synthetic-auth-wrap", "ct0": "synthetic-ct0-wrap"}));

    let wrapped_obj = r#"{"cookies":{"auth_token":"synthetic-auth-obj","ct0":"synthetic-ct0-obj"}}"#;
    std::fs::write(s.source(), wrapped_obj).unwrap();
    cookie::import(&s.env(), &s.source(), true).unwrap();
    let copy: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(s.managed()).unwrap()).unwrap();
    assert_eq!(copy, serde_json::json!({"auth_token": "synthetic-auth-obj", "ct0": "synthetic-ct0-obj"}));

    let top_level_auth = r#"{"auth_token":"synthetic-auth-top","ct0":"synthetic-ct0-top","cookies":"kept"}"#;
    std::fs::write(s.source(), top_level_auth).unwrap();
    cookie::import(&s.env(), &s.source(), true).unwrap();
    let copy: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(s.managed()).unwrap()).unwrap();
    assert_eq!(copy, serde_json::json!({"auth_token": "synthetic-auth-top", "ct0": "synthetic-ct0-top", "cookies": "kept"}));
}

#[test]
fn import_rejects_malformed_list_items_and_invalid_critical_cookies_without_echo() {
    let s = Sandbox::new();
    let cases = [
        r#"["secret"]"#,
        r#"[{"name":"auth_token","domain":".x.com"}]"#,
        r#"[{"name":123,"value":"secret","domain":".x.com"}]"#,
        r#"[{"name":"auth_token","value":"secret","domain":123}]"#,
        r#"[{"name":"auth_token","value":"secret","domain":null}]"#,
        r#"[{"name":"auth_token","value":"secret","domain":".x.com"},{"name":"ct0","value":"secret","domain":".google.com"}]"#,
        r#"[{"name":"auth_token","value":"   ","domain":".x.com"},{"name":"ct0","value":"secret","domain":".x.com"}]"#,
        r#"[{"name":"auth_token","value":"secret","domain":".x.com"},{"name":"ct0","value":"secret\n","domain":".x.com"}]"#,
        r#"[{"name":"auth_token","value":"","domain":".x.com"},{"name":"ct0","value":"secret","domain":".x.com"}]"#,
        r#"{"cookies":{"auth_token":"secret","ct0":"secret","bad-name":"secret"}}"#,
        r#"{"auth_token":"secret","ct0":"secret","cookies":[{"name":"ct0","value":"secret"}]}"#,
    ];
    for raw in cases {
        std::fs::write(s.source(), raw).unwrap();
        let error = cookie::import(&s.env(), &s.source(), true).unwrap_err();
        assert!(!error.contains("secret"), "{error}");
        assert!(!s.db().exists());
        assert!(!s.managed().exists());
        assert_eq!(std::fs::read_to_string(s.source()).unwrap(), raw);
    }
}

#[test]
fn first_import_inherits_user_json_settings_and_preserves_original_file() {
    let s = Sandbox::new();
    let cookie_before = s.seed();
    let user_config = serde_json::json!({
        "type": "research_1",
        "timeout": 25,
        "routes": {
            "research_1": {
                "label": "研究",
                "description": "查资料",
                "sources": ["brave", "exa"],
                "timeout": 18
            },
            "default": {
                "label": "默认",
                "sources": ["brave"]
            }
        },
        "disabled_sources": ["tavily", "future_source"],
        "scrape_backends": ["firecrawl_key", "exa"],
        "scrape_backend_timeout": 15,
        "max_results_per_site": 6,
        "ranking": {
            "mode": "rrf",
            "base_url": "http://127.0.0.1:3425/v1",
            "model": "group/jev",
            "candidate_limit": 40,
            "batch_size": 10,
            "rerank_timeout": 8,
            "model_weight": 0.6
        },
        "count": 7,
        "counts": {"brave": 3},
        "future_field": {"nested": [1, 2]}
    });
    let mut json_bytes = b"\xef\xbb\xbf".to_vec();
    json_bytes.extend_from_slice(serde_json::to_string_pretty(&user_config).unwrap().as_bytes());
    s.seed_user_json(&json_bytes);

    let status = cookie::import(&s.env(), &s.source(), true).unwrap();
    let managed = s.managed().to_string_lossy().into_owned();
    assert!(status.present);
    assert_eq!(status.configured_path.as_deref(), Some(managed.as_str()));
    assert_eq!(std::fs::read(s.user_json()).unwrap(), json_bytes, "user JSON file must stay untouched");
    assert_eq!(std::fs::read(s.source()).unwrap(), cookie_before, "cookie source file must stay untouched");

    let settings = s.settings();
    assert_eq!(settings["twitter_cookies_path"], managed.as_str());
    assert_eq!(settings["type"], "research_1");
    assert_eq!(settings["timeout"], 25);
    assert_eq!(settings["routes"], user_config["routes"]);
    assert_eq!(settings["disabled_sources"], serde_json::json!(["tavily", "future_source"]));
    assert_eq!(settings["scrape_backends"], serde_json::json!(["firecrawl_key", "exa"]));
    assert_eq!(settings["scrape_backend_timeout"], 15);
    assert_eq!(settings["max_results_per_site"], 6);
    assert_eq!(settings["ranking"], user_config["ranking"]);
    assert_eq!(settings["count"], 7);
    assert_eq!(settings["counts"]["brave"], 3);
    assert_eq!(settings["future_field"]["nested"], serde_json::json!([1, 2]));

    let view = multi_search_desktop::settings_fixture::view(&s.env());
    assert_eq!(view.status, "ok");
    assert_eq!(view.read_source, "sqlite");
    assert_eq!(view.route, "research_1");
    assert_eq!(view.routes["research_1"].sources, vec!["brave", "exa"]);
    assert_eq!(view.routes["research_1"].timeout, Some(18));
    assert_eq!(view.disabled_sources, vec!["tavily"]);
    assert_eq!(view.unknown_disabled_sources, vec!["future_source"]);
    assert_eq!(view.scrape_backends, vec!["firecrawl_key", "exa"]);
    assert_eq!(view.scrape_backend_timeout, 15);
    assert_eq!(view.max_results_per_site, 6);
    assert_eq!(view.ranking.candidate_limit, 40);
    assert_eq!(view.twitter_cookies_path.as_deref(), Some(managed.as_str()));

    // Even when user JSON already points at the managed path, first import must create the SQLite row.
    let same_path_sandbox = Sandbox::new();
    same_path_sandbox.seed();
    let same_managed = same_path_sandbox.managed().to_string_lossy().into_owned();
    let seeded = serde_json::json!({
        "type": "dev",
        "twitter_cookies_path": same_managed.as_str(),
        "future_field": 9
    });
    same_path_sandbox.seed_user_json(seeded.to_string().as_bytes());
    let imported = cookie::import(&same_path_sandbox.env(), &same_path_sandbox.source(), true).unwrap();
    assert_eq!(imported.configured_path.as_deref(), Some(same_managed.as_str()));
    assert_eq!(same_path_sandbox.settings_count(), 1);
    assert_eq!(
        cookie::status(&same_path_sandbox.env()).unwrap().configured_path.as_deref(),
        Some(same_managed.as_str())
    );
    let stored = same_path_sandbox.settings();
    assert_eq!(stored["type"], "dev");
    assert_eq!(stored["future_field"], 9);
    assert_eq!(stored["twitter_cookies_path"], same_managed.as_str());
}

#[test]
fn existing_sqlite_record_keeps_precedence_over_user_json() {
    let s = Sandbox::new();
    s.seed();
    s.set_settings(r#"{"type":"dev","timeout":33,"disabled_sources":["exa"],"future":42}"#);
    s.seed_user_json(
        br#"{"type":"social","timeout":9,"disabled_sources":["brave"],"scrape_backends":["tavily"],"json_only":true}"#,
    );

    let status = cookie::import(&s.env(), &s.source(), true).unwrap();
    let managed = s.managed().to_string_lossy().into_owned();
    assert_eq!(status.configured_path.as_deref(), Some(managed.as_str()));
    let settings = s.settings();
    assert_eq!(settings["type"], "dev");
    assert_eq!(settings["timeout"], 33);
    assert_eq!(settings["disabled_sources"], serde_json::json!(["exa"]));
    assert_eq!(settings["future"], 42);
    assert_eq!(settings["twitter_cookies_path"], managed.as_str());
    assert!(settings.get("json_only").is_none());
    assert!(settings.get("scrape_backends").is_none());

    // An existing empty SQLite row also blocks legacy user JSON import.
    let empty_row = Sandbox::new();
    empty_row.seed();
    empty_row.set_settings("{}");
    empty_row.seed_user_json(br#"{"type":"social","count":99}"#);
    let empty_managed = empty_row.managed().to_string_lossy().into_owned();
    cookie::import(&empty_row.env(), &empty_row.source(), true).unwrap();
    let stored = empty_row.settings();
    assert!(stored.get("type").is_none());
    assert!(stored.get("count").is_none());
    assert_eq!(stored["twitter_cookies_path"], empty_managed.as_str());
}

#[test]
fn first_import_without_user_json_or_with_corrupt_user_json_succeeds_without_touching_it() {
    let no_config = Sandbox::new();
    no_config.seed();
    let managed = no_config.managed().to_string_lossy().into_owned();
    let status = cookie::import(&no_config.env(), &no_config.source(), true).unwrap();
    assert_eq!(status.configured_path.as_deref(), Some(managed.as_str()));
    assert_eq!(no_config.settings(), serde_json::json!({"twitter_cookies_path": managed}));
    let view = multi_search_desktop::settings_fixture::view(&no_config.env());
    assert_eq!(view.status, "ok");
    assert_eq!(view.route, "default");
    assert_eq!(view.twitter_cookies_path.as_deref(), Some(managed.as_str()));

    for body in [b"{ not json".as_slice(), b"[]".as_slice(), b"null".as_slice(), b"7".as_slice()] {
        let s = Sandbox::new();
        s.seed();
        s.seed_user_json(body);
        let managed = s.managed().to_string_lossy().into_owned();
        let status = cookie::import(&s.env(), &s.source(), true).unwrap();
        assert_eq!(status.configured_path.as_deref(), Some(managed.as_str()));
        assert_eq!(s.settings(), serde_json::json!({"twitter_cookies_path": managed}));
        assert_eq!(std::fs::read(s.user_json()).unwrap(), body, "corrupt user JSON must stay untouched");
    }
}

#[test]
fn first_import_respects_external_config_and_transaction_safety_on_corrupt_sqlite() {
    // MULTI_SEARCH_CONFIG is CLI-only and must never be imported into SQLite or modified.
    let external = Sandbox::new();
    external.seed();
    let explicit = external.0.join("explicit.json");
    let explicit_body = br#"{"type":"social","counts":{"brave":1},"external_only":true}"#.as_slice();
    std::fs::write(&explicit, explicit_body).unwrap();
    let env = external.env_with(&[("MULTI_SEARCH_CONFIG", explicit.to_string_lossy().into_owned())]);
    let managed = external.managed().to_string_lossy().into_owned();
    cookie::import(&env, &external.source(), true).unwrap();
    assert_eq!(std::fs::read(&explicit).unwrap(), explicit_body);
    let stored = external.settings();
    assert_eq!(stored["twitter_cookies_path"], managed.as_str());
    assert!(stored.get("external_only").is_none());
    assert!(stored.get("counts").is_none());
    assert_eq!(multi_search_desktop::settings_fixture::view(&env).read_source, "cli_env");

    // Corrupted JSON in an existing SQLite settings row blocks save without overwriting the DB.
    let bad_row = Sandbox::new();
    bad_row.seed();
    bad_row.set_settings("{ not json");
    let before_bytes = std::fs::read(bad_row.db()).unwrap();
    let err = cookie::import(&bad_row.env(), &bad_row.source(), true).unwrap_err();
    assert!(err.contains("未保存"), "{err}");
    assert_eq!(std::fs::read(bad_row.db()).unwrap(), before_bytes);

    // A write failure inside the IMMEDIATE transaction rolls back cleanly.
    let rollback = Sandbox::new();
    rollback.seed();
    rollback.set_settings(r#"{"type":"dev","timeout":20}"#);
    let before_settings = rollback.settings();
    let conn = rusqlite::Connection::open(rollback.db()).unwrap();
    conn.execute_batch(
        "CREATE TRIGGER deny_cookie_settings BEFORE UPDATE ON settings BEGIN SELECT RAISE(ABORT,'denied'); END;",
    )
    .unwrap();
    drop(conn);
    assert!(cookie::import(&rollback.env(), &rollback.source(), true).is_err());
    assert_eq!(rollback.settings(), before_settings);

    // A corrupt SQLite database file fails closed without overwriting.
    let corrupt_db = Sandbox::new();
    corrupt_db.seed();
    std::fs::create_dir_all(corrupt_db.db().parent().unwrap()).unwrap();
    let corrupt_bytes = b"not a sqlite database".as_slice();
    std::fs::write(corrupt_db.db(), corrupt_bytes).unwrap();
    assert!(cookie::import(&corrupt_db.env(), &corrupt_db.source(), true).is_err());
    assert_eq!(std::fs::read(corrupt_db.db()).unwrap(), corrupt_bytes);

    // Delete before any SQLite settings row must not shadow user JSON when nothing changed.
    let del_noop = Sandbox::new();
    let user_body = br#"{"type":"dev","disabled_sources":["brave"]}"#.as_slice();
    del_noop.seed_user_json(user_body);
    let gone = cookie::delete(&del_noop.env(), true).unwrap();
    assert_eq!(gone.configured_path, None);
    assert_eq!(del_noop.settings_count(), 0);
    assert_eq!(std::fs::read(del_noop.user_json()).unwrap(), user_body);

    // Delete clears a managed path inherited from user JSON while preserving all other user fields.
    let del_clear = Sandbox::new();
    let del_managed = del_clear.managed().to_string_lossy().into_owned();
    let del_body = serde_json::json!({
        "type": "dev",
        "disabled_sources": ["brave"],
        "twitter_cookies_path": del_managed.as_str(),
        "future_field": 7
    });
    del_clear.seed_user_json(del_body.to_string().as_bytes());
    let cleared = cookie::delete(&del_clear.env(), true).unwrap();
    assert_eq!(cleared.configured_path, None);
    let after = del_clear.settings();
    assert!(after.get("twitter_cookies_path").is_none());
    assert_eq!(after["type"], "dev");
    assert_eq!(after["disabled_sources"], serde_json::json!(["brave"]));
    assert_eq!(after["future_field"], 7);
}
