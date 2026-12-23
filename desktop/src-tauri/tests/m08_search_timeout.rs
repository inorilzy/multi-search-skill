//! M08 regression tests: multi-stage search timeout budget with a controllable-delay fake CLI.
use super::{common, write_settings_db};
use multi_search_desktop::{DesktopManager, SearchOptions};
use std::{
    path::PathBuf,
    process::Command,
    sync::OnceLock,
    thread,
    time::{Duration, Instant},
};

static FAKE_CLI: OnceLock<PathBuf> = OnceLock::new();

const FAKE_CLI_SOURCE: &str = r##"
use std::{
    env,
    io::{self, Write},
    process::{Command, Stdio},
    thread,
    time::Duration,
};

fn delay_ms(name: &str) -> u64 {
    env::var(name).ok().and_then(|v| v.parse().ok()).unwrap_or(0)
}

fn emit_progress(json: &str) {
    let mut stderr = io::stderr();
    let _ = writeln!(stderr, "@@progress {json}");
    let _ = stderr.flush();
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
        Some("descendant") => {
            if let Ok(path) = env::var("FIXTURE_CHILD_PID") {
                std::fs::write(path, std::process::id().to_string()).unwrap();
            }
            thread::sleep(Duration::from_secs(60));
            return;
        }
        _ => {}
    }

    let _child = if env::var("FIXTURE_CHILD_PID").is_ok() {
        Some(
            Command::new(env::current_exe().unwrap())
                .arg("descendant")
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .spawn()
                .unwrap(),
        )
    } else {
        None
    };

    let search_ms = delay_ms("FIXTURE_SEARCH_DELAY_MS");
    let rerank_ms = delay_ms("FIXTURE_RERANK_DELAY_MS");
    let fetch_ms = delay_ms("FIXTURE_FETCH_DELAY_MS");

    emit_progress(r#"{"event":"route","t_ms":1,"active_sources":["hackernews"]}"#);
    if search_ms > 0 {
        thread::sleep(Duration::from_millis(search_ms));
    }
    emit_progress(r#"{"event":"fusion","t_ms":2,"candidate_count":1}"#);

    if rerank_ms > 0 {
        emit_progress(r#"{"event":"rerank_start","t_ms":3}"#);
        thread::sleep(Duration::from_millis(rerank_ms));
        emit_progress(r#"{"event":"rerank_done","t_ms":4}"#);
    }

    if fetch_ms > 0 {
        emit_progress(r#"{"event":"fetch_stage_start","t_ms":5}"#);
        thread::sleep(Duration::from_millis(fetch_ms));
        emit_progress(r#"{"event":"fetch_stage_done","t_ms":6}"#);
    }

    let query = args
        .iter()
        .position(|arg| arg == "--")
        .and_then(|i| args.get(i + 1))
        .map(String::as_str)
        .unwrap_or("m08");
    println!(
        r#"{{"outcome":"success","results":[{{"title":"{}","url":"https://example.com/m08","body_available":true}}],"errors":[]}}"#,
        query.replace('"', "\\\"")
    );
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
            let src = target_dir.join(format!("m08-fake-cli-{stem}-{}.rs", std::process::id()));
            let tmp = target_dir.join(format!("m08-fake-cli-{stem}-{}.tmp", std::process::id()));
            let bin = target_dir.join(format!("m08-fake-cli-{stem}.exe"));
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

fn profile_with_fake_cli() -> common::Profile {
    let profile = common::Profile::new();
    std::fs::copy(
        fake_cli_binary(),
        profile.root.join(multi_search_desktop::CLI_FILE_NAME),
    )
    .unwrap();
    profile
}

fn wait_for_completion(
    manager: &DesktopManager,
    id: u64,
    limit: Duration,
) -> multi_search_desktop::ExecutionStatus {
    let started = Instant::now();
    loop {
        let status = manager.execution(id).unwrap();
        if status.status != "running" {
            return status;
        }
        assert!(
            started.elapsed() < limit,
            "execution {id} did not finish within {limit:?}"
        );
        thread::sleep(Duration::from_millis(20));
    }
}

#[test]
fn m08_legal_multi_stage_search_survives_beyond_old_search_plus_ten_limit() {
    // Reproduces M08 directly through DesktopManager::start_search:
    // search timeout = 1s, default body-fetch stage = 60s.
    // The fake CLI spends 1s in search + 10.6s in body fetch = 11.6s total, which is well inside
    // the legal CLI budget (1 + 60s), yet exceeds the old desktop watchdog (1 + 10 = 11s).
    let mut profile = profile_with_fake_cli();
    profile
        .environment
        .variables
        .insert("FIXTURE_SEARCH_DELAY_MS".into(), "1000".into());
    profile
        .environment
        .variables
        .insert("FIXTURE_FETCH_DELAY_MS".into(), "10600".into());

    let manager = DesktopManager::new(profile.environment.clone());
    let id = manager
        .start_search(SearchOptions {
            query: "m08-legal-fetch".into(),
            route: "dev".into(),
            sources: vec!["hackernews".into()],
            timeout: 1,
        })
        .unwrap();

    let status = wait_for_completion(&manager, id, Duration::from_secs(20));
    assert_eq!(
        status.status, "success",
        "legal search+fetch stage must not be killed early; error={}",
        status.error
    );
    assert_eq!(status.exit_code, Some(0));
    assert_eq!(
        status.payload.unwrap()["results"][0]["title"],
        "m08-legal-fetch"
    );
    let events: Vec<&str> = status
        .progress
        .iter()
        .filter_map(|e| e["event"].as_str())
        .collect();
    assert!(
        events.contains(&"fetch_stage_done"),
        "expected full multi-stage progress events, got {events:?}"
    );
}

#[test]
fn m08_over_budget_search_still_times_out_and_cleans_up_descendants() {
    // With scrape_timeout=0 and rerank disabled, budget = search (1s) + overhead (10s) = 11s.
    // A fake CLI that stalls past that budget must still time out and kill its descendants.
    let mut profile = profile_with_fake_cli();
    write_settings_db(
        &mut profile,
        "m08-zero-scrape.sqlite",
        serde_json::json!({"scrape_timeout": 0}),
    );
    let child_pid = profile.root.join("m08-timeout-child.pid");
    profile.environment.variables.insert(
        "FIXTURE_CHILD_PID".into(),
        child_pid.to_string_lossy().into_owned(),
    );
    profile
        .environment
        .variables
        .insert("FIXTURE_SEARCH_DELAY_MS".into(), "30000".into());

    let manager = DesktopManager::new(profile.environment.clone());
    let id = manager
        .start_search(SearchOptions {
            query: "m08-over-budget".into(),
            route: "dev".into(),
            sources: vec!["hackernews".into()],
            timeout: 1,
        })
        .unwrap();

    let started = Instant::now();
    while !child_pid.is_file() {
        assert!(started.elapsed() < Duration::from_secs(5));
        thread::sleep(Duration::from_millis(10));
    }
    let pid: u32 = std::fs::read_to_string(&child_pid).unwrap().parse().unwrap();

    let status = wait_for_completion(&manager, id, Duration::from_secs(20));
    assert_eq!(status.status, "timed_out");
    assert_eq!(status.error, "CLI 超过测试执行时限");
    assert!(
        !common::process_alive(pid),
        "timed-out execution must terminate owned descendant processes"
    );
}

#[test]
fn m08_cancel_during_multi_stage_delay_terminates_promptly_and_cleans_descendants() {
    // Even with a large multi-stage budget (search + rerank + default 60s fetch), user cancel must
    // terminate the CLI and its descendants immediately instead of waiting for the timeout.
    let mut profile = profile_with_fake_cli();
    write_settings_db(
        &mut profile,
        "m08-rerank-cancel.sqlite",
        serde_json::json!({
            "ranking": {
                "mode": "rrf_model",
                "base_url": "http://127.0.0.1:3425/v1",
                "model": "systemone-test",
                "rerank_timeout": 30
            }
        }),
    );
    let child_pid = profile.root.join("m08-cancel-child.pid");
    profile.environment.variables.insert(
        "FIXTURE_CHILD_PID".into(),
        child_pid.to_string_lossy().into_owned(),
    );
    profile
        .environment
        .variables
        .insert("FIXTURE_SEARCH_DELAY_MS".into(), "100".into());
    profile
        .environment
        .variables
        .insert("FIXTURE_RERANK_DELAY_MS".into(), "20000".into());
    profile
        .environment
        .variables
        .insert("FIXTURE_FETCH_DELAY_MS".into(), "20000".into());

    let manager = DesktopManager::new(profile.environment.clone());
    let id = manager
        .start_search(SearchOptions {
            query: "m08-cancel-stage".into(),
            route: "dev".into(),
            sources: vec!["hackernews".into()],
            timeout: 15,
        })
        .unwrap();

    let started = Instant::now();
    while !child_pid.is_file() {
        assert!(started.elapsed() < Duration::from_secs(5));
        thread::sleep(Duration::from_millis(10));
    }
    let pid: u32 = std::fs::read_to_string(&child_pid).unwrap().parse().unwrap();

    let cancel_started = Instant::now();
    let cancelled = manager.cancel_search(id).unwrap();
    assert_eq!(cancelled.status, "cancelled");
    assert!(
        cancel_started.elapsed() < Duration::from_secs(5),
        "cancellation must not wait for the expanded multi-stage budget"
    );
    assert!(
        !common::process_alive(pid),
        "cancelled execution must terminate owned descendant processes"
    );
}
