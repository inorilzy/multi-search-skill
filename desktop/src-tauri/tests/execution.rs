mod common;
use multi_search_desktop::{DesktopManager, SearchOptions};
use std::{
    path::PathBuf,
    thread,
    time::{Duration, Instant},
};

fn write_settings_db(
    profile: &mut common::Profile,
    name: &str,
    value: serde_json::Value,
) -> PathBuf {
    let path = profile.root.join(name);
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
            [value.to_string()],
        )
        .unwrap();
    profile.environment.variables.insert(
        "MULTI_SEARCH_CONFIG_DB".into(),
        path.to_string_lossy().into_owned(),
    );
    path
}

#[test]
fn legacy_cli_cannot_search_using_old_credentials() {
    let mut profile = common::Profile::new();
    profile
        .environment
        .variables
        .insert("FIXTURE_STORAGE".into(), "legacy".into());
    let manager = DesktopManager::new(profile.environment.clone());
    let error = manager
        .start_search(
            SearchOptions {
                query: "controlled".into(),
                route: "dev".into(),
                sources: vec!["hackernews".into()],
                timeout: 5,
            },
        )
        .unwrap_err();
    assert!(error.contains("不支持当前的配置协议") && error.contains("更新 CLI"));
}

#[test]
fn database_error_is_not_reported_as_old_cli_capability() {
    let mut profile = common::Profile::new();
    profile
        .environment
        .variables
        .insert("FIXTURE_STORAGE".into(), "corrupt".into());
    let manager = DesktopManager::new(profile.environment.clone());
    let error = manager
        .start_search(
            SearchOptions {
                query: "controlled".into(),
                route: "dev".into(),
                sources: vec![],
                timeout: 5,
            },
        )
        .unwrap_err();
    assert!(error.contains("当前的配置数据库或 Key 文件") && !error.contains("更新 CLI"));
}

#[test]
fn search_preserves_literal_arguments_and_reports_real_success() {
    let profile = common::Profile::new();
    let manager = DesktopManager::new(profile.environment.clone());
    let request = SearchOptions {
        query: "words ; & literal".into(),
        route: "dev".into(),
        sources: vec!["hackernews".into()],
        timeout: 5,
    };
    let id = manager.start_search(request).unwrap();
    let started = Instant::now();
    let result = loop {
        let status = manager.execution(id).unwrap();
        if status.status != "running" {
            break status;
        }
        assert!(started.elapsed() < Duration::from_secs(5));
        thread::sleep(Duration::from_millis(10));
    };
    assert_eq!(result.status, "success");
    assert_eq!(result.exit_code, Some(0));
    assert_eq!(
        result.payload.unwrap()["results"][0]["title"],
        "words ; & literal"
    );
}

#[test]
fn search_query_starting_with_a_dash_stays_a_query() {
    let profile = common::Profile::new();
    let manager = DesktopManager::new(profile.environment.clone());
    let request = SearchOptions {
        query: "--version".into(),
        route: "dev".into(),
        sources: vec!["hackernews".into()],
        timeout: 5,
    };
    let id = manager.start_search(request).unwrap();
    let started = Instant::now();
    let result = loop {
        let status = manager.execution(id).unwrap();
        if status.status != "running" {
            break status;
        }
        assert!(started.elapsed() < Duration::from_secs(5));
        thread::sleep(Duration::from_millis(10));
    };
    assert_eq!(result.status, "success");
    assert_eq!(result.payload.unwrap()["results"][0]["title"], "--version");
}

#[test]
fn custom_route_is_validated_from_current_config_and_explicit_timeout_still_wins() {
    let mut profile = common::Profile::new();
    let args_path = profile.root.join("args.json");
    write_settings_db(
        &mut profile,
        "route-config.sqlite",
        serde_json::json!({
            "type": "-focus",
            "timeout": 40,
            "routes": {"-focus":{"label":"Focus","sources":["hackernews"],"timeout":2}}
        }),
    );
    profile.environment.variables.insert(
        "FIXTURE_ARGS_PATH".into(),
        args_path.to_string_lossy().into_owned(),
    );
    let manager = DesktopManager::new(profile.environment.clone());
    let id = manager
        .start_search(
            SearchOptions {
                query: "custom route".into(),
                route: "-focus".into(),
                sources: vec!["hackernews".into()],
                timeout: 5,
            },
        )
        .unwrap();
    let started = Instant::now();
    while manager.execution(id).unwrap().status == "running" {
        assert!(started.elapsed() < Duration::from_secs(5));
        thread::sleep(Duration::from_millis(10));
    }
    let args: Vec<String> =
        serde_json::from_str(&std::fs::read_to_string(args_path).unwrap()).unwrap();
    assert!(
        args.iter().any(|arg| arg == "--route=-focus"),
        "a legal leading-dash id must stay the value of --route"
    );
    assert_eq!(
        args[args.iter().position(|arg| arg == "--timeout").unwrap() + 1],
        "5",
        "the explicit execution timeout overrides the route preview"
    );

    assert!(
        manager
            .start_search(
                SearchOptions {
                    query: "removed builtin".into(),
                    route: "dev".into(),
                    sources: vec![],
                    timeout: 5
                },
            )
            .is_err(),
        "an explicitly deleted built-in is no longer accepted"
    );
}

#[test]
fn all_route_default_timeout_can_be_tested_but_values_above_the_cli_maximum_are_rejected() {
    // 90 s is the CLI's own `all` default (TIMEOUT_MAX); anything above it is rejected.
    let mut profile = common::Profile::new();
    write_settings_db(
        &mut profile,
        "legacy-all-config.sqlite",
        serde_json::json!({"type":"fast"}),
    );
    let manager = DesktopManager::new(profile.environment.clone());
    let id = manager
        .start_search(
            SearchOptions {
                query: "legacy all".into(),
                route: "all".into(),
                sources: vec!["hackernews".into()],
                timeout: 90,
            },
        )
        .unwrap();
    let started = Instant::now();
    while manager.execution(id).unwrap().status == "running" {
        assert!(started.elapsed() < Duration::from_secs(5));
        thread::sleep(Duration::from_millis(10));
    }
    assert!(manager
        .start_search(
            SearchOptions {
                query: "bad timeout".into(),
                route: "all".into(),
                sources: vec![],
                timeout: 91,
            },
        )
        .is_err());
}

#[test]
fn unreadable_route_config_blocks_execution_instead_of_falling_back_to_builtins() {
    let mut profile = common::Profile::new();
    write_settings_db(
        &mut profile,
        "bad-route-config.sqlite",
        serde_json::json!({"type":"missing","routes":{}}),
    );
    let manager = DesktopManager::new(profile.environment.clone());
    assert!(manager
        .start_search(
            SearchOptions {
                query: "must not run".into(),
                route: "default".into(),
                sources: vec![],
                timeout: 5
            },
        )
        .is_err());
}

#[test]
fn partial_failure_is_visible_and_known_credentials_are_redacted() {
    let mut profile = common::Profile::new();
    profile
        .environment
        .variables
        .insert("EXA_API_KEY".into(), "fixture-private-key".into());
    // The fixture emits FIXTURE_SECRET; redaction learns the value from
    // EXA_API_KEY, which the child allowlist keeps out of the subprocess.
    profile
        .environment
        .variables
        .insert("FIXTURE_SECRET".into(), "fixture-private-key".into());
    let manager = DesktopManager::new(profile.environment.clone());
    let id = manager
        .start_search(SearchOptions {
                query: "partial".into(),
                route: "default".into(),
                sources: vec![],
                timeout: 5,
            },
        )
        .unwrap();
    let started = Instant::now();
    let result = loop {
        let status = manager.execution(id).unwrap();
        if status.status != "running" {
            break status;
        }
        assert!(started.elapsed() < Duration::from_secs(5));
        thread::sleep(Duration::from_millis(10));
    };
    assert_eq!(result.status, "partial");
    let payload = serde_json::to_string(&result.payload).unwrap();
    assert!(payload.contains("unavailable"));
    assert!(!payload.contains("fixture-private-key"));
}

#[test]
fn zero_and_failed_searches_have_distinct_outcomes_and_failure_exit_code() {
    let profile = common::Profile::new();
    let manager = DesktopManager::new(profile.environment.clone());
    for (query, expected, code) in [("empty", "empty", 0), ("failure", "failed", 1)] {
        let id = manager
            .start_search(SearchOptions {
                    query: query.into(),
                    route: "dev".into(),
                    sources: vec![],
                    timeout: 5,
                },
            )
            .unwrap();
        let started = Instant::now();
        let result = loop {
            let state = manager.execution(id).unwrap();
            if state.status != "running" {
                break state;
            }
            assert!(started.elapsed() < Duration::from_secs(5));
            thread::sleep(Duration::from_millis(10));
        };
        assert_eq!(result.status, expected);
        assert_eq!(result.exit_code, Some(code));
        if code != 0 {
            assert!(result.error.contains("provider unavailable"));
        }
    }
}

#[test]
fn cancellation_stops_owned_descendants_but_not_unrelated_processes() {
    use std::process::{Command, Stdio};
    let mut profile = common::Profile::new();
    let child_pid = profile.root.join("child.pid");
    profile.environment.variables.insert(
        "FIXTURE_CHILD_PID".into(),
        child_pid.to_string_lossy().into_owned(),
    );
    // Spawn the independent control from the already-built fixture. It must
    // not race another thread inheriting the writable fd of a fresh copy.
    let mut unrelated = Command::new(common::fixture_cli())
        .arg("descendant")
        .stdout(Stdio::null())
        .spawn()
        .unwrap();
    let manager = DesktopManager::new(profile.environment.clone());
    let id = manager
        .start_search(SearchOptions {
                query: "hang".into(),
                route: "dev".into(),
                sources: vec![],
                timeout: 5,
            },
        )
        .unwrap();
    let started = Instant::now();
    while !child_pid.is_file() {
        assert!(started.elapsed() < Duration::from_secs(5));
        thread::sleep(Duration::from_millis(10));
    }
    let pid: u32 = std::fs::read_to_string(child_pid).unwrap().parse().unwrap();
    let cancelled = manager.cancel_search(id).unwrap();
    assert_eq!(cancelled.status, "cancelled");
    assert!(unrelated.try_wait().unwrap().is_none());
    assert!(!common::process_alive(pid));
    let again = manager.cancel_search(id).unwrap();
    assert_eq!(again.status, "cancelled");
    unrelated.kill().unwrap();
    unrelated.wait().unwrap();
}

#[test]
fn completion_cancellation_races_do_not_relabel_completed_runs_or_cancel_unknown_ids() {
    let profile = common::Profile::new();
    let manager = DesktopManager::new(profile.environment.clone());
    for _ in 0..10 {
        let id = manager
            .start_search(SearchOptions {
                    query: "fixture".into(),
                    route: "dev".into(),
                    sources: vec![],
                    timeout: 5,
                },
            )
            .unwrap();
        assert!(manager.cancel_search(id + 1).is_err());
        let started = Instant::now();
        loop {
            let status = manager.execution(id).unwrap();
            if status.status != "running" {
                assert_eq!(manager.cancel_search(id).unwrap().status, status.status);
                break;
            }
            assert!(started.elapsed() < Duration::from_secs(5));
            thread::sleep(Duration::from_millis(10));
        }
    }
}

#[test]
fn concurrent_completion_and_cancel_publish_one_terminal_state() {
    let profile = common::Profile::new();
    let manager = std::sync::Arc::new(DesktopManager::new(profile.environment.clone()));
    for _ in 0..20 {
        let id = manager
            .start_search(SearchOptions {
                    query: "fixture".into(),
                    route: "dev".into(),
                    sources: vec![],
                    timeout: 5,
                },
            )
            .unwrap();
        let canceller = manager.clone();
        let thread = thread::spawn(move || canceller.cancel_search(id).unwrap());
        let terminal = thread.join().unwrap();
        assert!(["success", "cancelled"].contains(&terminal.status.as_str()));
        assert_eq!(manager.execution(id).unwrap().status, terminal.status);
    }
}

#[test]
fn shutdown_terminates_its_execution_without_disabling_the_standalone_cli() {
    let profile = common::Profile::new();
    let manager = DesktopManager::new(profile.environment.clone());
    let id = manager
        .start_search(SearchOptions {
                query: "hang".into(),
                route: "dev".into(),
                sources: vec![],
                timeout: 5,
            },
        )
        .unwrap();
    manager.shutdown();
    assert_eq!(manager.execution(id).unwrap().status, "cancelled");
    assert!(manager
        .start_search(SearchOptions {
                query: "fixture".into(),
                route: "dev".into(),
                sources: vec![],
                timeout: 5
            }
        )
        .is_err());
    let output = std::process::Command::new(profile.root.join(multi_search_desktop::CLI_FILE_NAME))
        .arg("--version")
        .output()
        .unwrap();
    assert!(output.status.success());
    assert_eq!(
        String::from_utf8_lossy(&output.stdout).trim(),
        "multi-search 0.4.0"
    );
}


fn progress_search(profile: &common::Profile) -> (DesktopManager, u64) {
    let manager = DesktopManager::new(profile.environment.clone());
    let id = manager
        .start_search(SearchOptions {
            query: "progress".into(),
            route: "default".into(),
            sources: vec![],
            timeout: 5,
        })
        .unwrap();
    (manager, id)
}

#[test]
fn progress_events_stream_while_running_and_stay_out_of_the_error_text() {
    let mut profile = common::Profile::new();
    profile.environment.variables.insert("FIXTURE_PROGRESS".into(), "1".into());
    profile.environment.variables.insert("EXA_API_KEY".into(), "fixture-private-key".into());
    profile.environment.variables.insert("FIXTURE_SECRET".into(), "fixture-private-key".into());
    let args_path = profile.root.join("progress-args.json");
    profile.environment.variables.insert("FIXTURE_ARGS_PATH".into(), args_path.display().to_string());
    let (manager, id) = progress_search(&profile);
    let started = Instant::now();
    let live = loop {
        let status = manager.execution(id).unwrap();
        if !status.progress.is_empty() || status.status != "running" {
            break status;
        }
        assert!(started.elapsed() < Duration::from_secs(5));
        thread::sleep(Duration::from_millis(10));
    };
    assert_eq!(live.status, "running", "events arrive before the CLI exits");
    assert_eq!(live.progress[0]["event"], "route");

    let done = finished(&manager, id);
    assert_eq!(done.status, "success");
    let kinds: Vec<&str> = done.progress.iter().filter_map(|e| e["event"].as_str()).collect();
    assert_eq!(kinds, ["route", "provider_start", "provider_done"], "malformed lines are dropped");
    assert_eq!(done.error, "plain warning", "progress lines never reach the error text");
    let all = serde_json::to_string(&done.progress).unwrap();
    assert!(!all.contains("fixture-private-key"));
    let args = std::fs::read_to_string(&args_path).unwrap();
    assert!(args.contains("--progress-events"));
}

#[test]
fn a_cli_without_the_progress_protocol_is_not_asked_for_it() {
    let profile = common::Profile::new();
    let args_path = profile.root.join("plain-args.json");
    let mut profile = profile;
    profile.environment.variables.insert("FIXTURE_ARGS_PATH".into(), args_path.display().to_string());
    let (manager, id) = progress_search(&profile);
    let done = finished(&manager, id);
    assert!(!std::fs::read_to_string(&args_path).unwrap().contains("--progress-events"));
    // An old CLI's stray prefixed lines are still parsed, never shown as errors.
    assert_eq!(done.error, "plain warning");
}

fn finished(manager: &DesktopManager, id: u64) -> multi_search_desktop::ExecutionStatus {
    let started = Instant::now();
    loop {
        let status = manager.execution(id).unwrap();
        if status.status != "running" {
            return status;
        }
        assert!(started.elapsed() < Duration::from_secs(10));
        thread::sleep(Duration::from_millis(20));
    }
}

fn child_env(manager: &DesktopManager, sources: &[&str], route: &str) -> Vec<String> {
    let id = manager
        .start_search(SearchOptions {
            query: "env".into(),
            route: route.into(),
            sources: sources.iter().map(|s| s.to_string()).collect(),
            timeout: 5,
        })
        .unwrap();
    let status = finished(manager, id);
    status.payload.unwrap()["env"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap().to_string())
        .collect()
}

#[test]
fn child_process_gets_a_minimal_environment_with_only_the_needed_credentials() {
    let mut profile = common::Profile::new();
    for (name, value) in [
        ("BRAVE_SEARCH_API_KEY", "synthetic-brave"),
        ("GITHUB_TOKEN", "synthetic-github"),
        ("SERPAPI_API_KEY", "synthetic-serpapi"),
        ("AWS_SECRET_ACCESS_KEY", "synthetic-unrelated"),
        ("UNRELATED_PASSWORD", "synthetic-unrelated"),
        ("SystemRoot", "C:\\Windows"),
    ] {
        profile.environment.variables.insert(name.into(), value.into());
    }
    let manager = DesktopManager::new(profile.environment.clone());
    let names = child_env(&manager, &["brave"], "default");
    assert!(names.iter().any(|n| n == "BRAVE_SEARCH_API_KEY"), "the selected source's key is passed: {names:?}");
    assert!(names.iter().any(|n| n.eq_ignore_ascii_case("SYSTEMROOT")), "OS plumbing is kept: {names:?}");
    assert!(names.iter().any(|n| n == "USERPROFILE"));
    for absent in ["GITHUB_TOKEN", "SERPAPI_API_KEY", "AWS_SECRET_ACCESS_KEY", "UNRELATED_PASSWORD"] {
        assert!(!names.iter().any(|n| n == absent), "{absent} must not reach the child: {names:?}");
    }
    let dev = child_env(&manager, &[], "dev");
    assert!(dev.iter().any(|n| n == "GITHUB_TOKEN"), "the dev route's GitHub source gets its token");
    assert!(!dev.iter().any(|n| n == "BRAVE_SEARCH_API_KEY"), "dev route never receives Brave's key");
    assert!(!dev.iter().any(|n| n == "AWS_SECRET_ACCESS_KEY"));
}

#[test]
fn test_search_timeout_range_matches_the_cli_route_maximum() {
    let profile = common::Profile::new();
    let manager = DesktopManager::new(profile.environment.clone());
    for timeout in [0, 91] {
        let error = manager
            .start_search(
                SearchOptions { query: "fixture".into(), route: "all".into(), sources: vec![], timeout },
            )
            .unwrap_err();
        assert_eq!(error, "不支持的搜索选项", "timeout {timeout} must be rejected before spawning");
    }
    // 90 s is the `all` route default in the CLI, so the desktop must accept it.
    let id = manager
        .start_search(
            SearchOptions { query: "fixture".into(), route: "all".into(), sources: vec![], timeout: 90 },
        )
        .unwrap();
    manager.cancel_search(id).unwrap();
}

#[test]
fn option_like_queries_remain_literal_after_terminator() {
    let profile = common::Profile::new();
    let manager = DesktopManager::new(profile.environment.clone());
    for query in ["--source=untrusted", "--help", " -x", "--"] {
        let id = manager.start_search(SearchOptions {
            query: query.into(), route: "default".into(), sources: vec![], timeout: 5,
        }).unwrap();
        let start = Instant::now();
        loop {
            let status = manager.execution(id).unwrap();
            if status.status != "running" {
                assert_eq!(status.payload.unwrap()["results"][0]["title"], query);
                break;
            }
            assert!(start.elapsed() < Duration::from_secs(5));
            thread::sleep(Duration::from_millis(10));
        }
    }
}
