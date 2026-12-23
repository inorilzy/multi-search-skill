//! M10 regression tests: least-privilege credential forwarding for dashboard sessions (M10a)
//! and cross-source X/Twitter body fetching (M10b), plus redaction and non-leakage assertions.
use super::{common, write_settings_db};
use multi_search_desktop::{
    balance_fixture as balance, process_fixture, usage_fixture as usage, DesktopManager,
    SearchOptions,
};
use std::{
    collections::{BTreeMap, BTreeSet},
    path::{Path, PathBuf},
    process::Command,
    sync::OnceLock,
    thread,
    time::{Duration, Instant},
};

static FAKE_CLI: OnceLock<PathBuf> = OnceLock::new();

/// Synthetic fake CLI that records the exact environment variable names it receives (and optional
/// value-presence checksums without ever printing secret values to stdout/stderr) for `balance`,
/// `usage`, and `search`.
const FAKE_CLI_SOURCE: &str = r##"
use std::{collections::BTreeMap, env, fs};

fn json_escape(value: &str) -> String {
    value
        .replace('\\', "\\\\")
        .replace('"', "\\\"")
        .replace('\n', "\\n")
        .replace('\r', "\\r")
}

fn write_env_report(path: &str) {
    let vars: BTreeMap<String, String> = env::vars().collect();
    let names: Vec<String> = vars
        .keys()
        .map(|k| format!("\"{}\"", json_escape(k)))
        .collect();
    // Record boolean presence + length for synthetic assertions without writing secret plaintext.
    let lengths: Vec<String> = vars
        .iter()
        .map(|(k, v)| format!("\"{}\":{}", json_escape(k), v.len()))
        .collect();
    let body = format!(
        "{{\"names\":[{}],\"lengths\":{{{}}}}}",
        names.join(","),
        lengths.join(",")
    );
    fs::write(path, body).unwrap();
}

fn main() {
    let args: Vec<String> = env::args().skip(1).collect();
    match args.first().map(String::as_str) {
        Some("--version") => {
            println!("multi-search 0.4.0");
            return;
        }
        Some("doctor") => {
            println!(r#"{{"config_storage":{{"backend":"keys-file","schema_version":1}},"search_progress":{{"prefix":"@@progress ","schema_version":1}}}}"#);
            return;
        }
        Some("balance") => {
            if let Ok(path) = env::var("FIXTURE_ENV_REPORT_PATH") {
                write_env_report(&path);
            }
            println!(r#"{{"schema_version":1,"providers":[{{"id":"brave","label":"Brave Search","auth_methods":[],"balance_supported":true,"balance_note":"","reports":[{{"provider":"brave","status":"ok","scope":"account","unit":"requests","remaining":100,"limit":1000,"used":900,"resets_at":null,"period":"month","key_fingerprint":null,"error_kind":null,"message":"","fetched_at":"2026-11-01T00:00:00+00:00"}}]}}]}}"#);
            return;
        }
        Some("usage") => {
            if let Ok(path) = env::var("FIXTURE_ENV_REPORT_PATH") {
                write_env_report(&path);
            }
            println!(r#"{{"schema_version":1,"retention_days":30,"providers":[]}}"#);
            return;
        }
        Some("search") => {
            if let Ok(path) = env::var("FIXTURE_ENV_REPORT_PATH") {
                write_env_report(&path);
            }
            if let Ok(secret) = env::var("FIXTURE_ECHO_VAL") {
                eprintln!("@@progress {{\"event\":\"fetch_stage_start\",\"detail\":\"{}\"}}", json_escape(&secret));
                eprintln!("stderr-leak {}", secret);
                println!(
                    "{{\"outcome\":\"partial\",\"results\":[{{\"title\":\"X Post\",\"url\":\"https://x.com/example/status/123456\",\"body_available\":true}}],\"errors\":[{{\"source\":\"brave\",\"error\":\"detail {}\"}}]}}",
                    json_escape(&secret)
                );
                return;
            }
            let has_twitter_path = env::var("TWITTER_COOKIES_PATH").is_ok();
            println!(
                "{{\"outcome\":\"success\",\"results\":[{{\"title\":\"X Post\",\"url\":\"https://x.com/example/status/123456\",\"body_available\":{}}}],\"errors\":[]}}",
                if has_twitter_path { "true" } else { "false" }
            );
            return;
        }
        _ => {}
    }
}
"##;

fn fake_cli_binary() -> PathBuf {
    FAKE_CLI
        .get_or_init(|| {
            let stem = std::env::current_exe()
                .ok()
                .and_then(|path| path.file_stem().map(|s| s.to_string_lossy().into_owned()))
                .unwrap_or_else(|| "default".to_string());
            let target_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("target");
            std::fs::create_dir_all(&target_dir).unwrap();
            let src = target_dir.join(format!("m10-fake-cli-{stem}-{}.rs", std::process::id()));
            let tmp = target_dir.join(format!("m10-fake-cli-{stem}-{}.tmp", std::process::id()));
            let bin = target_dir.join(format!("m10-fake-cli-{stem}.exe"));
            std::fs::write(&src, FAKE_CLI_SOURCE).unwrap();
            let output = Command::new("rustc")
                .args(["--edition=2021"])
                .arg(&src)
                .arg("-o")
                .arg(&tmp)
                .output()
                .unwrap();
            let _ = std::fs::remove_file(&src);
            assert!(
                output.status.success(),
                "{}",
                String::from_utf8_lossy(&output.stderr)
            );
            std::fs::rename(&tmp, &bin).unwrap();
            bin
        })
        .clone()
}

const SYNTHETIC_BRAVE_COOKIE: &str = "search_api_users_auth=synthetic-brave-dashboard-cookie";
const SYNTHETIC_EXA_COOKIE: &str = "exa_session=synthetic-exa-dashboard-cookie";
const SYNTHETIC_TWITTER_PATH: &str = "/synthetic/x-cookies-override.json";

fn synthetic_profile() -> common::Profile {
    let mut profile = common::Profile::new();
    std::fs::copy(
        fake_cli_binary(),
        profile.root.join(multi_search_desktop::CLI_FILE_NAME),
    )
    .unwrap();
    for (name, value) in [
        ("BRAVE_DASHBOARD_COOKIE", SYNTHETIC_BRAVE_COOKIE),
        ("EXA_DASHBOARD_COOKIE", SYNTHETIC_EXA_COOKIE),
        ("BRAVE_SEARCH_API_KEY", "synthetic-brave-search-key"),
        ("EXA_API_KEY", "synthetic-exa-api-key"),
        ("EXA_SERVICE_KEY", "synthetic-exa-service-key"),
        ("TAVILY_API_KEY", "synthetic-tavily-api-key"),
        ("FIRECRAWL_API_KEY", "synthetic-firecrawl-api-key"),
        ("JINA_API_KEY", "synthetic-jina-api-key"),
        ("SERPAPI_API_KEY", "synthetic-serpapi-api-key"),
        ("GITHUB_TOKEN", "synthetic-github-token"),
        ("TWITTER_COOKIES_PATH", SYNTHETIC_TWITTER_PATH),
        ("AWS_SECRET_ACCESS_KEY", "synthetic-aws-secret-key"),
        ("UNRELATED_COOKIE", "synthetic-unrelated-cookie"),
        ("UNRELATED_PASSWORD", "synthetic-unrelated-password"),
        ("PYTHONPATH", "/synthetic/untrusted-pythonpath"),
    ] {
        profile
            .environment
            .variables
            .insert(name.into(), value.into());
    }
    profile
}

fn read_env_report(path: &Path) -> (BTreeSet<String>, BTreeMap<String, usize>) {
    let raw = std::fs::read_to_string(path).expect("fake CLI must write env report");
    let parsed: serde_json::Value = serde_json::from_str(&raw).unwrap();
    let names = parsed["names"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap().to_string())
        .collect();
    let lengths = parsed["lengths"]
        .as_object()
        .unwrap()
        .iter()
        .map(|(k, v)| (k.clone(), v.as_u64().unwrap() as usize))
        .collect();
    (names, lengths)
}

fn wait_search_done(
    manager: &DesktopManager,
    id: u64,
) -> multi_search_desktop::ExecutionStatus {
    let started = Instant::now();
    loop {
        let status = manager.execution(id).unwrap();
        if status.status != "running" {
            return status;
        }
        assert!(started.elapsed() < Duration::from_secs(10));
        thread::sleep(Duration::from_millis(10));
    }
}

#[test]
fn m10a_balance_passes_dashboard_cookies_only_to_matching_provider_and_all_refresh() {
    let mut profile = synthetic_profile();
    let cli = profile.root.join(multi_search_desktop::CLI_FILE_NAME);
    let report_path = profile.root.join("balance-env.json");
    profile.environment.variables.insert(
        "FIXTURE_ENV_REPORT_PATH".into(),
        report_path.to_string_lossy().into_owned(),
    );

    // 1. Brave balance (both refresh=true and refresh=false): gets Brave dashboard cookie + Brave key only.
    for refresh in [true, false] {
        let _ = std::fs::remove_file(&report_path);
        let view = balance::view(&profile.environment, &cli, Some("brave"), refresh).unwrap();
        assert_eq!(view.schema_version, 1);
        let (names, lengths) = read_env_report(&report_path);
        assert!(names.contains("BRAVE_DASHBOARD_COOKIE"), "refresh={refresh}: {names:?}");
        assert_eq!(lengths.get("BRAVE_DASHBOARD_COOKIE"), Some(&SYNTHETIC_BRAVE_COOKIE.len()));
        assert!(names.contains("BRAVE_SEARCH_API_KEY"), "refresh={refresh}: {names:?}");
        for absent in [
            "EXA_DASHBOARD_COOKIE",
            "EXA_API_KEY",
            "EXA_SERVICE_KEY",
            "TAVILY_API_KEY",
            "GITHUB_TOKEN",
            "TWITTER_COOKIES_PATH",
            "AWS_SECRET_ACCESS_KEY",
            "UNRELATED_COOKIE",
            "UNRELATED_PASSWORD",
            "PYTHONPATH",
        ] {
            assert!(!names.contains(absent), "brave balance must isolate {absent}: {names:?}");
        }
    }

    // 2. Exa balance (both refresh=true and refresh=false): gets Exa dashboard cookie + Exa keys only.
    for refresh in [true, false] {
        let _ = std::fs::remove_file(&report_path);
        balance::view(&profile.environment, &cli, Some("exa"), refresh).unwrap();
        let (names, lengths) = read_env_report(&report_path);
        assert!(names.contains("EXA_DASHBOARD_COOKIE"), "refresh={refresh}: {names:?}");
        assert_eq!(lengths.get("EXA_DASHBOARD_COOKIE"), Some(&SYNTHETIC_EXA_COOKIE.len()));
        assert!(names.contains("EXA_API_KEY"));
        assert!(names.contains("EXA_SERVICE_KEY"));
        for absent in [
            "BRAVE_DASHBOARD_COOKIE",
            "BRAVE_SEARCH_API_KEY",
            "TAVILY_API_KEY",
            "GITHUB_TOKEN",
            "TWITTER_COOKIES_PATH",
            "AWS_SECRET_ACCESS_KEY",
            "UNRELATED_COOKIE",
            "UNRELATED_PASSWORD",
            "PYTHONPATH",
        ] {
            assert!(!names.contains(absent), "exa balance must isolate {absent}: {names:?}");
        }
    }

    // 3. Other provider (Tavily): gets TAVILY_API_KEY only; neither dashboard cookie crosses.
    let _ = std::fs::remove_file(&report_path);
    balance::view(&profile.environment, &cli, Some("tavily"), true).unwrap();
    let (names, _) = read_env_report(&report_path);
    assert!(names.contains("TAVILY_API_KEY"));
    for absent in [
        "BRAVE_DASHBOARD_COOKIE",
        "EXA_DASHBOARD_COOKIE",
        "BRAVE_SEARCH_API_KEY",
        "EXA_API_KEY",
        "EXA_SERVICE_KEY",
        "GITHUB_TOKEN",
        "TWITTER_COOKIES_PATH",
        "AWS_SECRET_ACCESS_KEY",
        "UNRELATED_COOKIE",
        "PYTHONPATH",
    ] {
        assert!(!names.contains(absent), "tavily balance must isolate {absent}: {names:?}");
    }

    // 4. Keyless/unsupported provider (Hacker News): gets no credentials at all.
    let _ = std::fs::remove_file(&report_path);
    balance::view(&profile.environment, &cli, Some("hackernews"), false).unwrap();
    let (names, _) = read_env_report(&report_path);
    for absent in [
        "BRAVE_DASHBOARD_COOKIE",
        "EXA_DASHBOARD_COOKIE",
        "BRAVE_SEARCH_API_KEY",
        "EXA_API_KEY",
        "TAVILY_API_KEY",
        "TWITTER_COOKIES_PATH",
        "AWS_SECRET_ACCESS_KEY",
        "UNRELATED_COOKIE",
    ] {
        assert!(!names.contains(absent), "hackernews balance must isolate {absent}: {names:?}");
    }

    // 5. All-provider balance (provider=None): gets both dashboard cookies + balance-capable provider keys,
    //    while keeping Twitter cookies and unrelated secrets isolated.
    let _ = std::fs::remove_file(&report_path);
    balance::view(&profile.environment, &cli, None, true).unwrap();
    let (names, _) = read_env_report(&report_path);
    for present in [
        "BRAVE_DASHBOARD_COOKIE",
        "EXA_DASHBOARD_COOKIE",
        "BRAVE_SEARCH_API_KEY",
        "EXA_API_KEY",
        "EXA_SERVICE_KEY",
        "TAVILY_API_KEY",
        "GITHUB_TOKEN",
    ] {
        assert!(names.contains(present), "all-provider balance needs {present}: {names:?}");
    }
    for absent in [
        "TWITTER_COOKIES_PATH",
        "AWS_SECRET_ACCESS_KEY",
        "UNRELATED_COOKIE",
        "UNRELATED_PASSWORD",
        "PYTHONPATH",
    ] {
        assert!(!names.contains(absent), "all-provider balance must isolate {absent}: {names:?}");
    }
}

#[test]
fn m10a_usage_passes_dashboard_cookies_only_to_matching_provider_and_all_refresh() {
    let mut profile = synthetic_profile();
    let cli = profile.root.join(multi_search_desktop::CLI_FILE_NAME);
    let report_path = profile.root.join("usage-env.json");
    profile.environment.variables.insert(
        "FIXTURE_ENV_REPORT_PATH".into(),
        report_path.to_string_lossy().into_owned(),
    );

    // 1. Brave usage (refresh=true and refresh=false): gets Brave dashboard cookie only.
    for refresh in [true, false] {
        let _ = std::fs::remove_file(&report_path);
        let view = usage::view_with_timeout(
            &profile.environment,
            &cli,
            Some("brave"),
            refresh,
            Duration::from_secs(5),
        )
        .unwrap();
        assert_eq!(view.status, "ready");
        let (names, lengths) = read_env_report(&report_path);
        assert!(names.contains("BRAVE_DASHBOARD_COOKIE"), "refresh={refresh}: {names:?}");
        assert_eq!(lengths.get("BRAVE_DASHBOARD_COOKIE"), Some(&SYNTHETIC_BRAVE_COOKIE.len()));
        assert!(names.contains("BRAVE_SEARCH_API_KEY"));
        for absent in [
            "EXA_DASHBOARD_COOKIE",
            "EXA_API_KEY",
            "EXA_SERVICE_KEY",
            "TAVILY_API_KEY",
            "TWITTER_COOKIES_PATH",
            "AWS_SECRET_ACCESS_KEY",
            "UNRELATED_COOKIE",
            "PYTHONPATH",
        ] {
            assert!(!names.contains(absent), "brave usage must isolate {absent}: {names:?}");
        }
    }

    // 2. Exa usage (refresh=true and refresh=false): gets Exa dashboard cookie + Exa keys only.
    for refresh in [true, false] {
        let _ = std::fs::remove_file(&report_path);
        usage::view_with_timeout(
            &profile.environment,
            &cli,
            Some("exa"),
            refresh,
            Duration::from_secs(5),
        )
        .unwrap();
        let (names, lengths) = read_env_report(&report_path);
        assert!(names.contains("EXA_DASHBOARD_COOKIE"), "refresh={refresh}: {names:?}");
        assert_eq!(lengths.get("EXA_DASHBOARD_COOKIE"), Some(&SYNTHETIC_EXA_COOKIE.len()));
        assert!(names.contains("EXA_API_KEY"));
        assert!(names.contains("EXA_SERVICE_KEY"));
        for absent in [
            "BRAVE_DASHBOARD_COOKIE",
            "BRAVE_SEARCH_API_KEY",
            "TAVILY_API_KEY",
            "TWITTER_COOKIES_PATH",
            "AWS_SECRET_ACCESS_KEY",
            "UNRELATED_COOKIE",
            "PYTHONPATH",
        ] {
            assert!(!names.contains(absent), "exa usage must isolate {absent}: {names:?}");
        }
    }

    // 3. Other provider (Tavily): no dashboard cookies reach child.
    let _ = std::fs::remove_file(&report_path);
    usage::view_with_timeout(
        &profile.environment,
        &cli,
        Some("tavily"),
        true,
        Duration::from_secs(5),
    )
    .unwrap();
    let (names, _) = read_env_report(&report_path);
    assert!(names.contains("TAVILY_API_KEY"));
    for absent in [
        "BRAVE_DASHBOARD_COOKIE",
        "EXA_DASHBOARD_COOKIE",
        "BRAVE_SEARCH_API_KEY",
        "EXA_SERVICE_KEY",
        "TWITTER_COOKIES_PATH",
        "AWS_SECRET_ACCESS_KEY",
        "UNRELATED_COOKIE",
    ] {
        assert!(!names.contains(absent), "tavily usage must isolate {absent}: {names:?}");
    }

    // 4. All-provider usage (provider=None): gets both dashboard cookies, isolates Twitter & unrelated secrets.
    let _ = std::fs::remove_file(&report_path);
    usage::view_with_timeout(
        &profile.environment,
        &cli,
        None,
        true,
        Duration::from_secs(5),
    )
    .unwrap();
    let (names, _) = read_env_report(&report_path);
    for present in [
        "BRAVE_DASHBOARD_COOKIE",
        "EXA_DASHBOARD_COOKIE",
        "BRAVE_SEARCH_API_KEY",
        "EXA_API_KEY",
        "EXA_SERVICE_KEY",
        "TAVILY_API_KEY",
    ] {
        assert!(names.contains(present), "all-provider usage needs {present}: {names:?}");
    }
    for absent in [
        "TWITTER_COOKIES_PATH",
        "AWS_SECRET_ACCESS_KEY",
        "UNRELATED_COOKIE",
        "UNRELATED_PASSWORD",
        "PYTHONPATH",
    ] {
        assert!(!names.contains(absent), "all-provider usage must isolate {absent}: {names:?}");
    }
}

#[test]
fn m10b_non_twitter_search_passes_twitter_cookies_path_only_when_body_fetch_is_enabled() {
    // (a) Default config (body fetch enabled, scrape_timeout=60): non-Twitter search (Brave / Dev)
    //     receives TWITTER_COOKIES_PATH so X URLs in results can be scraped, while dashboard cookies
    //     and unrelated credentials remain isolated.
    let mut enabled = synthetic_profile();
    let report_path = enabled.root.join("search-enabled-env.json");
    enabled.environment.variables.insert(
        "FIXTURE_ENV_REPORT_PATH".into(),
        report_path.to_string_lossy().into_owned(),
    );
    let manager = DesktopManager::new(enabled.environment.clone());
    let id = manager
        .start_search(SearchOptions {
            query: "x post from brave".into(),
            route: "default".into(),
            sources: vec!["brave".into()],
            timeout: 5,
        })
        .unwrap();
    let done = wait_search_done(&manager, id);
    assert_eq!(done.status, "success");
    assert_eq!(
        done.payload.unwrap()["results"][0]["body_available"],
        true,
        "fake CLI should see TWITTER_COOKIES_PATH for X URL body fetch"
    );
    let (names, lengths) = read_env_report(&report_path);
    assert!(names.contains("TWITTER_COOKIES_PATH"), "body-fetch search needs TWITTER_COOKIES_PATH: {names:?}");
    assert_eq!(lengths.get("TWITTER_COOKIES_PATH"), Some(&SYNTHETIC_TWITTER_PATH.len()));
    assert!(names.contains("BRAVE_SEARCH_API_KEY"));
    assert!(names.contains("JINA_API_KEY"));
    for absent in [
        "BRAVE_DASHBOARD_COOKIE",
        "EXA_DASHBOARD_COOKIE",
        "EXA_SERVICE_KEY",
        "GITHUB_TOKEN",
        "SERPAPI_API_KEY",
        "AWS_SECRET_ACCESS_KEY",
        "UNRELATED_COOKIE",
        "UNRELATED_PASSWORD",
        "PYTHONPATH",
    ] {
        assert!(!names.contains(absent), "search must isolate {absent}: {names:?}");
    }

    // (b) Body fetch disabled (`scrape_timeout: 0` in config.sqlite): non-Twitter search MUST NOT
    //     receive TWITTER_COOKIES_PATH or generic scrape backend keys.
    let mut disabled = synthetic_profile();
    write_settings_db(
        &mut disabled,
        "m10-no-fetch.sqlite",
        serde_json::json!({"scrape_timeout": 0}),
    );
    let disabled_report = disabled.root.join("search-disabled-env.json");
    disabled.environment.variables.insert(
        "FIXTURE_ENV_REPORT_PATH".into(),
        disabled_report.to_string_lossy().into_owned(),
    );
    let manager = DesktopManager::new(disabled.environment.clone());
    let id = manager
        .start_search(SearchOptions {
            query: "no fetch brave".into(),
            route: "default".into(),
            sources: vec!["brave".into()],
            timeout: 5,
        })
        .unwrap();
    let done = wait_search_done(&manager, id);
    assert_eq!(done.status, "success");
    assert_eq!(done.payload.unwrap()["results"][0]["body_available"], false);
    let (names, _) = read_env_report(&disabled_report);
    assert!(names.contains("BRAVE_SEARCH_API_KEY"));
    for absent in [
        "TWITTER_COOKIES_PATH",
        "JINA_API_KEY",
        "EXA_API_KEY",
        "FIRECRAWL_API_KEY",
        "TAVILY_API_KEY",
        "BRAVE_DASHBOARD_COOKIE",
        "EXA_DASHBOARD_COOKIE",
        "EXA_SERVICE_KEY",
        "GITHUB_TOKEN",
        "AWS_SECRET_ACCESS_KEY",
        "UNRELATED_COOKIE",
    ] {
        assert!(
            !names.contains(absent),
            "body-fetch-disabled non-Twitter search must isolate {absent}: {names:?}"
        );
    }

    // (c) Body fetch disabled (`scrape_timeout: 0`), but Twitter IS a selected source:
    //     TWITTER_COOKIES_PATH is still passed for Twitter search itself, while generic fetch keys stay out.
    let _ = std::fs::remove_file(&disabled_report);
    let id = manager
        .start_search(SearchOptions {
            query: "no fetch twitter".into(),
            route: "social".into(),
            sources: vec![],
            timeout: 5,
        })
        .unwrap();
    let done = wait_search_done(&manager, id);
    assert_eq!(done.status, "success");
    let (names, _) = read_env_report(&disabled_report);
    assert!(
        names.contains("TWITTER_COOKIES_PATH"),
        "social/twitter search still needs TWITTER_COOKIES_PATH even when body fetch is disabled: {names:?}"
    );
    for absent in [
        "JINA_API_KEY",
        "EXA_API_KEY",
        "FIRECRAWL_API_KEY",
        "TAVILY_API_KEY",
        "BRAVE_SEARCH_API_KEY",
        "BRAVE_DASHBOARD_COOKIE",
        "EXA_DASHBOARD_COOKIE",
        "AWS_SECRET_ACCESS_KEY",
    ] {
        assert!(!names.contains(absent), "twitter-only search must isolate {absent}: {names:?}");
    }

    // (d) MULTI_SEARCH_CONFIG precedence: explicit config setting scrape_timeout=0 overrides sqlite=60.
    let mut override_env = synthetic_profile();
    write_settings_db(
        &mut override_env,
        "m10-sqlite-on.sqlite",
        serde_json::json!({"scrape_timeout": 60}),
    );
    let explicit_cfg = override_env.root.join("explicit-no-fetch.json");
    std::fs::write(&explicit_cfg, r#"{"scrape_timeout": 0}"#).unwrap();
    override_env.environment.variables.insert(
        "MULTI_SEARCH_CONFIG".into(),
        explicit_cfg.to_string_lossy().into_owned(),
    );
    let override_report = override_env.root.join("search-override-env.json");
    override_env.environment.variables.insert(
        "FIXTURE_ENV_REPORT_PATH".into(),
        override_report.to_string_lossy().into_owned(),
    );
    let manager = DesktopManager::new(override_env.environment.clone());
    let id = manager
        .start_search(SearchOptions {
            query: "config precedence".into(),
            route: "dev".into(),
            sources: vec!["hackernews".into()],
            timeout: 5,
        })
        .unwrap();
    let done = wait_search_done(&manager, id);
    assert_eq!(done.status, "success");
    let (names, _) = read_env_report(&override_report);
    assert!(
        !names.contains("TWITTER_COOKIES_PATH"),
        "MULTI_SEARCH_CONFIG scrape_timeout=0 must override sqlite=60 and omit TWITTER_COOKIES_PATH: {names:?}"
    );
}

#[test]
fn m10_dashboard_cookies_never_cross_base_env_and_are_redacted_if_echoed() {
    // Base non-credential child environment must never include dashboard cookies or Twitter path.
    let parent: BTreeMap<String, String> = [
        ("PATH", "/usr/bin"),
        ("HOME", "/tmp/synthetic-home"),
        ("BRAVE_DASHBOARD_COOKIE", SYNTHETIC_BRAVE_COOKIE),
        ("EXA_DASHBOARD_COOKIE", SYNTHETIC_EXA_COOKIE),
        ("TWITTER_COOKIES_PATH", SYNTHETIC_TWITTER_PATH),
        ("UNRELATED_COOKIE", "synthetic-unrelated-cookie"),
    ]
    .into_iter()
    .map(|(k, v)| (k.into(), v.into()))
    .collect();
    let child = process_fixture::child_environment(&parent);
    for absent in [
        "BRAVE_DASHBOARD_COOKIE",
        "EXA_DASHBOARD_COOKIE",
        "TWITTER_COOKIES_PATH",
        "UNRELATED_COOKIE",
    ] {
        assert!(!child.contains_key(absent), "{absent} must never enter base child env");
    }

    // If a misbehaving child echoes a dashboard cookie or Twitter cookie path into payload,
    // progress events, or stderr, desktop redaction must scrub every occurrence.
    for secret in [SYNTHETIC_BRAVE_COOKIE, SYNTHETIC_EXA_COOKIE, SYNTHETIC_TWITTER_PATH] {
        let mut profile = synthetic_profile();
        profile
            .environment
            .variables
            .insert("FIXTURE_ECHO_VAL".into(), secret.into());
        let manager = DesktopManager::new(profile.environment.clone());
        let id = manager
            .start_search(SearchOptions {
                query: "redact-check".into(),
                route: "default".into(),
                sources: vec!["brave".into()],
                timeout: 5,
            })
            .unwrap();
        let done = wait_search_done(&manager, id);
        let payload_text = serde_json::to_string(&done.payload).unwrap();
        let progress_text = serde_json::to_string(&done.progress).unwrap();
        assert!(
            !payload_text.contains(secret),
            "payload must redact {secret:?}: {payload_text}"
        );
        assert!(
            !progress_text.contains(secret),
            "progress must redact {secret:?}: {progress_text}"
        );
        assert!(
            !done.error.contains(secret),
            "stderr/error must redact {secret:?}: {}",
            done.error
        );
    }
}
