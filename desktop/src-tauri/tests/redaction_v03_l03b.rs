//! Regression tests for L03b (structural secret redaction excluding metadata),
//! L05 (shared home resolution in redaction), V03a (EXA_SERVICE_KEY, STACKEXCHANGE_KEY,
//! Cookie header & split values across output/progress/error/logs), and V06
//! (bounded non-blocking regular-file cookie reads).
use super::{scrub, scrub_json, secrets};
use crate::{cookie, execution, process, settings, DesktopManager, RuntimeEnvironment, SearchOptions, CLI_FILE_NAME};
use serde_json::{json, Value};
use std::{
    collections::BTreeMap,
    fs,
    path::PathBuf,
    process::Command,
    sync::atomic::{AtomicU64, Ordering},
    thread,
    time::{Duration, Instant},
};

struct Sandbox(PathBuf);

impl Sandbox {
    fn new(label: &str) -> Self {
        static NEXT: AtomicU64 = AtomicU64::new(0);
        let dir = std::env::temp_dir().join(format!(
            "ms-redact-{label}-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        Self(dir)
    }

    fn env(&self, pairs: &[(&str, String)]) -> RuntimeEnvironment {
        RuntimeEnvironment {
            app_path: vec![],
            user_path: vec![],
            variables: pairs
                .iter()
                .map(|(k, v)| ((*k).to_string(), v.clone()))
                .collect::<BTreeMap<_, _>>(),
            cwd: self.0.clone(),
        }
    }

    fn write_json(&self, rel: &str, value: &Value) -> PathBuf {
        let path = self.0.join(rel);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(&path, serde_json::to_vec(value).unwrap()).unwrap();
        path
    }
}

impl Drop for Sandbox {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn save_settings_cookies_path(env: &RuntimeEnvironment, cookie_path: &str) {
    settings::save(
        env,
        &settings::SettingsInput {
            route: "default".into(),
            timeout: None,
            disabled_sources: vec![],
            routes: None,
            twitter_cookies_path: Some(cookie_path.into()),
            scrape_backends: None,
            ranking: None,
            max_results_per_site: None,
        },
    )
    .unwrap();
}

#[test]
fn l05_redaction_uses_shared_home_resolution_contract() {
    let s = Sandbox::new("l05");
    let profile = s.0.join("profile");
    let posix = s.0.join("posix");
    let drv_home = s.0.join("drive-home");
    for base in [&profile, &posix, &drv_home] {
        fs::create_dir_all(base.join(".multi-search")).unwrap();
    }
    fs::write(
        profile.join(".multi-search/keys.json"),
        json!({"brave": "synth-profile-key-111"}).to_string(),
    )
    .unwrap();
    fs::write(
        profile.join(".search-keys.json"),
        json!({"tavily": "synth-legacy-profile-222"}).to_string(),
    )
    .unwrap();
    fs::write(
        profile.join(".multi-search/oauth.json"),
        json!({"parallel_account": {"access_token": "synth-profile-oauth-333"}}).to_string(),
    )
    .unwrap();
    fs::write(
        posix.join(".multi-search/keys.json"),
        json!({"brave": "synth-posix-key-444"}).to_string(),
    )
    .unwrap();
    fs::write(
        drv_home.join(".multi-search/keys.json"),
        json!({"exa": "synth-drive-key-555"}).to_string(),
    )
    .unwrap();

    // Conflict: USERPROFILE wins over HOME.
    let conflict = s.env(&[
        ("USERPROFILE", profile.to_string_lossy().into_owned()),
        ("HOME", posix.to_string_lossy().into_owned()),
    ]);
    let found = secrets(&conflict);
    assert!(found.iter().any(|v| v == "synth-profile-key-111"));
    assert!(found.iter().any(|v| v == "synth-legacy-profile-222"));
    assert!(found.iter().any(|v| v == "synth-profile-oauth-333"));
    assert!(!found.iter().any(|v| v == "synth-posix-key-444"));

    // Empty USERPROFILE falls back to HOME.
    let empty_up = s.env(&[
        ("USERPROFILE", String::new()),
        ("HOME", posix.to_string_lossy().into_owned()),
    ]);
    let found = secrets(&empty_up);
    assert!(found.iter().any(|v| v == "synth-posix-key-444"));
    assert!(!found.iter().any(|v| v == "synth-profile-key-111"));

    // Empty USERPROFILE & HOME fall back to HOMEDRIVE + HOMEPATH (concatenated verbatim).
    let drv_str = drv_home.to_string_lossy().into_owned();
    let split = drv_str.len() / 2;
    let fallback = s.env(&[
        ("USERPROFILE", String::new()),
        ("HOME", String::new()),
        ("HOMEDRIVE", drv_str[..split].to_string()),
        ("HOMEPATH", drv_str[split..].to_string()),
    ]);
    let found = secrets(&fallback);
    assert!(found.iter().any(|v| v == "synth-drive-key-555"));

    // All empty/missing: no files read, no panic.
    let none = s.env(&[
        ("USERPROFILE", String::new()),
        ("HOME", String::new()),
        ("HOMEDRIVE", String::new()),
        ("HOMEPATH", String::new()),
    ]);
    assert!(secrets(&none).is_empty());
}

#[test]
fn l03b_structural_collection_redacts_secrets_and_preserves_account_metadata() {
    let s = Sandbox::new("l03b");
    let home = s.0.join("home");
    fs::create_dir_all(home.join(".multi-search")).unwrap();

    fs::write(
        home.join(".multi-search/keys.json"),
        serde_json::to_vec(&json!({
            "brave": "synth-brave-secret-100",
            "exa_admin": "synth-exa-admin-secret-101",
            "stackexchange": "synth-stack-secret-102",
            "custom_vendor": "synth-custom-secret-103",
            "jina": [
                {"key": "synth-jina-secret-104", "exhausted": false, "label": "TeamWorkspaceAlpha", "note": "Primary Billing Note"}
            ],
            "twitter": {"auth_token": "synth-inline-tw-auth-105", "ct0": "synth-inline-tw-ct0-106"},
            "accounts": {
                "brave": [{
                    "id": "acc_WorkTeam01",
                    "name": "EngineeringTeam",
                    "source": "manual",
                    "login_identity": "alice@example.invalid",
                    "keys": ["sha256:1234abcd"],
                    "balance_credentials": {"brave_dashboard": "sha256:deadbeef"}
                }]
            }
        }))
        .unwrap(),
    )
    .unwrap();

    fs::write(
        home.join(".multi-search/oauth.json"),
        serde_json::to_vec(&json!({
            "parallel_account": {
                "access_token": "synth-parallel-access-201",
                "refresh_token": "synth-parallel-refresh-202",
                "client_id": "synth-parallel-client-203",
                "token_type": "BearerToken",
                "scope": "account:balance:read",
                "login_id": "oauth-login-meta-9999",
                "profile": {
                    "email": "bob@example.invalid",
                    "name": "BobDisplayName",
                    "team_name": "AcmeSearchTeam"
                }
            },
            "brave_dashboard": {
                "cookie_header": "search_api_users_auth=synth-brave-hdr-val-204; extra_tok=synth-extra-val-205==; flag=ok",
                "login_id": "brave-login-meta-8888",
                "profile": {
                    "display_name": "BraveUserDisplay"
                }
            },
            "legacy_client": {
                "client_secret": "synth-client-secret-206",
                "device_code": "synth-device-code-207"
            }
        }))
        .unwrap(),
    )
    .unwrap();

    let cookie_list = s.write_json(
        "list-cookies.json",
        &json!([
            {
                "name": "auth_token",
                "value": "synth-list-auth-301",
                "domain": ".twitter.com",
                "sameSite": "no_restriction"
            },
            {
                "name": "ct0",
                "value": "synth-list-ct0-302",
                "domain": "api.x.com"
            }
        ]),
    );

    let env = s.env(&[
        ("HOME", home.to_string_lossy().into_owned()),
        ("TWITTER_COOKIES_PATH", cookie_list.to_string_lossy().into_owned()),
    ]);
    let found = secrets(&env);

    // Every real secret must be scrubbed.
    for secret in [
        "synth-brave-secret-100",
        "synth-exa-admin-secret-101",
        "synth-stack-secret-102",
        "synth-custom-secret-103",
        "synth-jina-secret-104",
        "synth-inline-tw-auth-105",
        "synth-inline-tw-ct0-106",
        "synth-parallel-access-201",
        "synth-parallel-refresh-202",
        "synth-parallel-client-203",
        "synth-brave-hdr-val-204",
        "synth-extra-val-205==",
        "synth-client-secret-206",
        "synth-device-code-207",
        "synth-list-auth-301",
        "synth-list-ct0-302",
        "search_api_users_auth=synth-brave-hdr-val-204; extra_tok=synth-extra-val-205==; flag=ok",
    ] {
        assert_eq!(scrub(&format!("leak={secret}"), &found), "leak=[REDACTED]", "must redact {secret}");
    }

    // Pure account/entry/cookie metadata must remain readable in normal output.
    for metadata in [
        "acc_WorkTeam01",
        "EngineeringTeam",
        "alice@example.invalid",
        "sha256:1234abcd",
        "sha256:deadbeef",
        "TeamWorkspaceAlpha",
        "Primary Billing Note",
        "BearerToken",
        "account:balance:read",
        "oauth-login-meta-9999",
        "bob@example.invalid",
        "BobDisplayName",
        "AcmeSearchTeam",
        "brave-login-meta-8888",
        "BraveUserDisplay",
        ".twitter.com",
        "no_restriction",
        "api.x.com",
        "auth_token",
    ] {
        assert_eq!(scrub(metadata, &found), metadata, "must not redact metadata {metadata}");
    }
}

#[test]
fn v03a_env_markers_and_cookie_header_splitting_cover_exa_stackexchange_and_cookies() {
    let s = Sandbox::new("v03a-env");
    let exa_svc = "synth-exa-service-key-401";
    let stack_key = "synth-stackexchange-key-402";
    let brave_header = "search_api_users_auth=synth-brave-cookie-403; session_part=synth-brave-part-404; s=1";
    let exa_header = "__Secure-next-auth.session-token=synth-exa-cookie-405; aux=synth-exa-aux-406";
    let env = s.env(&[
        ("HOME", s.0.to_string_lossy().into_owned()),
        ("EXA_SERVICE_KEY", exa_svc.into()),
        ("STACKEXCHANGE_KEY", stack_key.into()),
        ("BRAVE_DASHBOARD_COOKIE", brave_header.into()),
        ("EXA_DASHBOARD_COOKIE", exa_header.into()),
        ("MULTI_SEARCH_CREDENTIAL_NAMESPACE", "synth-namespace-visible".into()),
    ]);

    // Neither EXA_SERVICE_KEY nor STACKEXCHANGE_KEY may enter base child environment.
    let child = process::child_environment(&env.variables);
    assert!(!child.contains_key("EXA_SERVICE_KEY"));
    assert!(!child.contains_key("STACKEXCHANGE_KEY"));
    assert!(!child.contains_key("BRAVE_DASHBOARD_COOKIE"));
    assert!(!child.contains_key("EXA_DASHBOARD_COOKIE"));
    assert_eq!(
        child.get("MULTI_SEARCH_CREDENTIAL_NAMESPACE").map(String::as_str),
        Some("synth-namespace-visible")
    );

    let found = secrets(&env);
    for secret in [
        exa_svc,
        stack_key,
        brave_header,
        "synth-brave-cookie-403",
        "synth-brave-part-404",
        exa_header,
        "synth-exa-cookie-405",
        "synth-exa-aux-406",
    ] {
        assert_eq!(scrub(&format!("v={secret}"), &found), "v=[REDACTED]", "must scrub {secret}");
    }
    // Non-secret selector namespace and short cookie token stay untouched.
    assert_eq!(scrub("synth-namespace-visible", &found), "synth-namespace-visible");
    assert_eq!(scrub("s=1", &found), "s=1");

    // Progress events and JSON payloads are scrubbed consistently.
    let progress_lines = vec![
        format!("@@progress {{\"event\":\"detail\",\"msg\":\"{exa_svc} {stack_key} synth-brave-part-404\"}}"),
        format!("stderr error synth-exa-aux-406 {stack_key}"),
    ];
    let (events, rest) = execution::split_progress(&progress_lines, &found);
    let event_text = serde_json::to_string(&events).unwrap();
    assert!(!event_text.contains(exa_svc));
    assert!(!event_text.contains(stack_key));
    assert!(!event_text.contains("synth-brave-part-404"));
    assert_eq!(scrub(&rest.join("\n"), &found), "stderr error [REDACTED] [REDACTED]");

    let mut payload = json!({
        "outcome": "partial",
        "results": [{"title": "Normal EngineeringTeam post", "content": format!("k={exa_svc} c=synth-exa-cookie-405")}],
        "errors": [{"source": "stackexchange", "error": format!("bad key {stack_key}")}]
    });
    scrub_json(&mut payload, &found);
    let payload_text = serde_json::to_string(&payload).unwrap();
    assert!(payload_text.contains("Normal EngineeringTeam post"));
    assert!(!payload_text.contains(exa_svc));
    assert!(!payload_text.contains(stack_key));
    assert!(!payload_text.contains("synth-exa-cookie-405"));
}

#[test]
fn v03a_end_to_end_desktop_search_scrubs_output_progress_and_error_keeping_metadata() {
    let s = Sandbox::new("v03a-e2e");
    let home = s.0.join("home");
    fs::create_dir_all(home.join(".multi-search")).unwrap();
    fs::write(
        home.join(".multi-search/keys.json"),
        json!({
            "accounts": {
                "exa": [{"id": "acc_VisibleMeta", "name": "VisibleAccountName", "source": "manual"}]
            }
        })
        .to_string(),
    )
    .unwrap();
    fs::write(
        home.join(".multi-search/oauth.json"),
        json!({
            "exa_admin": {
                "cookie_header": "exa_session=synth-e2e-exa-val-501; secondary=synth-e2e-sec-val-502",
                "profile": {"name": "VisibleProfileName"}
            }
        })
        .to_string(),
    )
    .unwrap();

    // Compile a minimal fake CLI inside this test's sandbox directory.
    let cli_src = s.0.join("fake_cli.rs");
    let cli_bin = s.0.join(CLI_FILE_NAME);
    fs::write(
        &cli_src,
        r##"
use std::env;
fn main() {
    let args: Vec<String> = env::args().skip(1).collect();
    match args.first().map(String::as_str) {
        Some("--version") => println!("multi-search 0.4.3"),
        Some("doctor") => println!("{{\"config_storage\":{{\"backend\":\"keys-file\",\"schema_version\":1}},\"search_progress\":{{\"prefix\":\"@@progress \",\"schema_version\":1}}}}"),
        Some("search") => {
            eprintln!("@@progress {{\"event\":\"step\",\"msg\":\"EXA=synth-e2e-exa-svc-503 SE=synth-e2e-stack-504 PART=synth-e2e-sec-val-502\"}}");
            eprintln!("log-err synth-e2e-exa-val-501 synth-e2e-stack-504 VisibleAccountName");
            println!("{{\"outcome\":\"partial\",\"results\":[{{\"title\":\"VisibleAccountName VisibleProfileName\",\"content\":\"synth-e2e-exa-svc-503 synth-e2e-exa-val-501\"}}],\"errors\":[]}}");
        }
        _ => {}
    }
}
"##,
    )
    .unwrap();
    let compiled = Command::new("rustc")
        .args(["--edition=2021"])
        .arg(&cli_src)
        .arg("-o")
        .arg(&cli_bin)
        .output()
        .unwrap();
    assert!(compiled.status.success(), "{}", String::from_utf8_lossy(&compiled.stderr));

    let mut env = s.env(&[
        ("HOME", home.to_string_lossy().into_owned()),
        ("EXA_SERVICE_KEY", "synth-e2e-exa-svc-503".into()),
        ("STACKEXCHANGE_KEY", "synth-e2e-stack-504".into()),
    ]);
    env.user_path = vec![s.0.clone()];
    let manager = DesktopManager::new(env);
    let id = manager
        .start_search(SearchOptions {
            query: "redact-e2e".into(),
            route: "default".into(),
            sources: vec!["brave".into()],
            timeout: 5,
        })
        .unwrap();
    let started = Instant::now();
    let status = loop {
        let state = manager.execution(id).unwrap();
        if state.status != "running" {
            break state;
        }
        assert!(started.elapsed() < Duration::from_secs(10));
        thread::sleep(Duration::from_millis(10));
    };
    assert_eq!(status.status, "partial", "unexpected status: {:?}", status.error);

    let payload_text = serde_json::to_string(&status.payload).unwrap();
    let progress_text = serde_json::to_string(&status.progress).unwrap();
    for secret in [
        "synth-e2e-exa-svc-503",
        "synth-e2e-stack-504",
        "synth-e2e-exa-val-501",
        "synth-e2e-sec-val-502",
    ] {
        assert!(!payload_text.contains(secret), "payload leaked {secret}: {payload_text}");
        assert!(!progress_text.contains(secret), "progress leaked {secret}: {progress_text}");
        assert!(!status.error.contains(secret), "error leaked {secret}: {}", status.error);
    }
    assert!(payload_text.contains("VisibleAccountName"));
    assert!(payload_text.contains("VisibleProfileName"));
    assert!(status.error.contains("VisibleAccountName"));
}

#[test]
fn v06_rust_cookie_read_enforces_64k_boundary_compact_managed_and_rejects_special_files() {
    let s = Sandbox::new("v06-rust");
    let home = s.0.join("home");
    fs::create_dir_all(home.join(".multi-search")).unwrap();

    // Exact 65_536-byte valid JSON (BOM + whitespace padding).
    let mut exact = b"\xef\xbb\xbf{\"auth_token\":\"synth-exact-auth-601\",\"ct0\":\"synth-exact-ct0-602\"".to_vec();
    let pad_len = cookie::LIMIT - exact.len() - 1;
    exact.extend(std::iter::repeat_n(b' ', pad_len));
    exact.push(b'}');
    assert_eq!(exact.len(), cookie::LIMIT);
    let exact_path = s.0.join("exact.json");
    fs::write(&exact_path, &exact).unwrap();

    // 65_537-byte oversized valid JSON (must be rejected by both import and redaction).
    let mut over = b"{\"auth_token\":\"synth-over-auth-603\",\"ct0\":\"synth-over-ct0-604\"".to_vec();
    let over_pad = (cookie::LIMIT + 1) - over.len() - 1;
    over.extend(std::iter::repeat_n(b' ', over_pad));
    over.push(b'}');
    assert_eq!(over.len(), cookie::LIMIT + 1);
    let over_path = s.0.join("over.json");
    fs::write(&over_path, &over).unwrap();

    let env = s.env(&[
        ("HOME", home.to_string_lossy().into_owned()),
        ("TWITTER_COOKIES_PATH", exact_path.to_string_lossy().into_owned()),
    ]);
    assert!(cookie::read_cookie_bytes(&exact_path).is_ok());
    assert!(cookie::import(&env, &exact_path, true).is_ok());
    assert!(secrets(&env).iter().any(|v| v == "synth-exact-auth-601"));

    let env_over = s.env(&[
        ("HOME", home.to_string_lossy().into_owned()),
        ("TWITTER_COOKIES_PATH", over_path.to_string_lossy().into_owned()),
    ]);
    assert!(cookie::read_cookie_bytes(&over_path).unwrap_err().contains("64 KiB"));
    assert!(cookie::import(&env_over, &over_path, true).unwrap_err().contains("64 KiB"));
    assert!(!secrets(&env_over).iter().any(|v| v == "synth-over-auth-603"));

    // Valid compact cookie map near 64 KiB with many keys must remain <= 64 KiB when imported
    // (compact fallback), so delete/re-import backup and redaction both continue to work.
    let mut map = serde_json::Map::new();
    map.insert("auth_token".into(), Value::String("synth-compact-auth-605".into()));
    map.insert("ct0".into(), Value::String("synth-compact-ct0-606".into()));
    let mut idx = 0usize;
    loop {
        let mut candidate = map.clone();
        candidate.insert(format!("k{idx}"), Value::String("v".repeat(2000)));
        let compact_len = serde_json::to_vec(&Value::Object(candidate.clone())).unwrap().len();
        if compact_len <= cookie::LIMIT {
            map = candidate;
            idx += 1;
        } else {
            break;
        }
    }
    let compact_bytes = serde_json::to_vec(&Value::Object(map)).unwrap();
    assert!(compact_bytes.len() <= cookie::LIMIT);
    let compact_path = s.0.join("compact.json");
    fs::write(&compact_path, &compact_bytes).unwrap();
    let compact_env = s.env(&[("HOME", home.to_string_lossy().into_owned())]);
    let imported = cookie::import(&compact_env, &compact_path, true).unwrap();
    let managed_path = PathBuf::from(imported.path.unwrap());
    let managed_len = fs::metadata(&managed_path).unwrap().len() as usize;
    assert!(managed_len <= cookie::LIMIT, "managed file must stay <= 64 KiB, got {managed_len}");
    assert!(secrets(&compact_env).iter().any(|v| v == "synth-compact-auth-605"));
    assert!(cookie::delete(&compact_env, true).is_ok());

    // Tilde path in TWITTER_COOKIES_PATH / settings expands via shared home contract (not cwd/~/).
    let trap = s.0.join("~/tilde-cookies.json");
    fs::create_dir_all(trap.parent().unwrap()).unwrap();
    fs::write(&trap, json!({"auth_token": "synth-trap-auth-999", "ct0": "synth-trap-ct0-999"}).to_string()).unwrap();
    let real_tilde = home.join("tilde-cookies.json");
    fs::write(&real_tilde, json!({"auth_token": "synth-real-tilde-607", "ct0": "synth-real-tilde-608"}).to_string()).unwrap();
    let tilde_env = s.env(&[
        ("HOME", home.to_string_lossy().into_owned()),
        ("TWITTER_COOKIES_PATH", " ~/tilde-cookies.json ".into()),
    ]);
    let found_tilde = secrets(&tilde_env);
    assert!(found_tilde.iter().any(|v| v == "synth-real-tilde-607"));
    assert!(!found_tilde.iter().any(|v| v == "synth-trap-auth-999"));

    // Settings direct reference (empty env) is also read safely via 64 KiB contract.
    let settings_env = s.env(&[("HOME", home.to_string_lossy().into_owned())]);
    save_settings_cookies_path(&settings_env, &over_path.to_string_lossy());
    assert!(!secrets(&settings_env).iter().any(|v| v == "synth-over-auth-603"));
    save_settings_cookies_path(&settings_env, "~/tilde-cookies.json");
    assert!(secrets(&settings_env).iter().any(|v| v == "synth-real-tilde-607"));

    // Directory is rejected without hanging.
    let dir_env = s.env(&[
        ("HOME", home.to_string_lossy().into_owned()),
        ("TWITTER_COOKIES_PATH", s.0.to_string_lossy().into_owned()),
    ]);
    assert!(cookie::read_cookie_bytes(&s.0).is_err());
    let _ = secrets(&dir_env);

    // Oversized managed file is refused by M03 backup path without modifying it.
    let oversize_home = s.0.join("oversize-home");
    fs::create_dir_all(oversize_home.join(".multi-search")).unwrap();
    let managed = oversize_home.join(".multi-search/twitter-cookies.json");
    fs::write(&managed, vec![b'x'; cookie::LIMIT + 1]).unwrap();
    let oversize_env = s.env(&[("HOME", oversize_home.to_string_lossy().into_owned())]);
    assert!(cookie::delete(&oversize_env, true).is_err());
    assert!(managed.exists());
    assert_eq!(fs::metadata(&managed).unwrap().len() as usize, cookie::LIMIT + 1);

    // Missing / whitespace-only cookie paths do not fail or pollute secrets.
    let empty_env = s.env(&[
        ("HOME", home.to_string_lossy().into_owned()),
        ("TWITTER_COOKIES_PATH", "   ".into()),
    ]);
    assert!(!secrets(&empty_env).iter().any(|v| v.trim().is_empty()));
    let missing_path = s.0.join("does-not-exist.json");
    assert!(cookie::read_cookie_bytes(&missing_path).is_err());
}

#[cfg(unix)]
#[test]
fn v06_unix_rejects_symlinks_and_fifos_without_blocking() {
    let s = Sandbox::new("v06-unix");
    let home = s.0.join("home");
    fs::create_dir_all(home.join(".multi-search")).unwrap();

    let real = s.write_json(
        "real.json",
        &json!({"auth_token": "synth-link-target-701", "ct0": "synth-link-target-702"}),
    );
    let link = s.0.join("cookie-link.json");
    std::os::unix::fs::symlink(&real, &link).unwrap();

    let link_env = s.env(&[
        ("HOME", home.to_string_lossy().into_owned()),
        ("TWITTER_COOKIES_PATH", link.to_string_lossy().into_owned()),
    ]);
    assert!(cookie::read_cookie_bytes(&link).is_err());
    assert!(cookie::import(&link_env, &link, true).is_err());
    assert!(
        !secrets(&link_env).iter().any(|v| v == "synth-link-target-701"),
        "redaction must not follow symlinked cookie file"
    );

    // FIFO must fail immediately without blocking on open/read.
    let fifo = s.0.join("cookie.fifo");
    let mkfifo = Command::new("mkfifo").arg(&fifo).status().unwrap();
    assert!(mkfifo.success(), "mkfifo failed");

    let fifo_env = s.env(&[
        ("HOME", home.to_string_lossy().into_owned()),
        ("TWITTER_COOKIES_PATH", fifo.to_string_lossy().into_owned()),
    ]);
    let started = Instant::now();
    assert!(cookie::read_cookie_bytes(&fifo).is_err());
    assert!(cookie::import(&fifo_env, &fifo, true).is_err());
    let _ = secrets(&fifo_env);
    assert!(started.elapsed() < Duration::from_secs(2), "FIFO handling must not block");

    // FIFO in managed path must also fail quickly in cookie::delete without blocking.
    let fifo_home = s.0.join("fifo-home");
    fs::create_dir_all(fifo_home.join(".multi-search")).unwrap();
    let managed_fifo = fifo_home.join(".multi-search/twitter-cookies.json");
    assert!(Command::new("mkfifo").arg(&managed_fifo).status().unwrap().success());
    let managed_env = s.env(&[("HOME", fifo_home.to_string_lossy().into_owned())]);
    let started = Instant::now();
    assert!(cookie::delete(&managed_env, true).is_err());
    assert!(started.elapsed() < Duration::from_secs(2), "managed FIFO handling must not block");
}
