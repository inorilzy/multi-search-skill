//! M08 unit & fast-harness tests for multi-stage search timeout budgeting, overflow bounds,
//! config precedence, controllable-delay fake CLI stages, timeout, and cancellation.
use super::*;
use crate::diagnostics::CliDiscovery;
use crate::install::InstallManager;
use std::collections::BTreeMap;
use std::process::Command;
use std::sync::OnceLock;

struct TempEnv {
    root: PathBuf,
    env: RuntimeEnvironment,
}

impl TempEnv {
    fn new() -> Self {
        static NEXT: AtomicU64 = AtomicU64::new(0);
        let root = std::env::temp_dir().join(format!(
            "ms-m08-unit-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, std::sync::atomic::Ordering::Relaxed)
        ));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        let env = RuntimeEnvironment {
            app_path: vec![root.clone()],
            user_path: vec![root.clone()],
            variables: BTreeMap::from([
                ("HOME".into(), root.to_string_lossy().into_owned()),
                ("USERPROFILE".into(), root.to_string_lossy().into_owned()),
            ]),
            cwd: root.clone(),
        };
        Self { root, env }
    }

    fn write_sqlite_settings(&mut self, value: serde_json::Value) -> PathBuf {
        let path = self.root.join("config.sqlite");
        let conn = rusqlite::Connection::open(&path).unwrap();
        conn.execute_batch(
            "CREATE TABLE credentials(provider TEXT PRIMARY KEY, encrypted_value BLOB NOT NULL, saved_at REAL NOT NULL); \
             CREATE TABLE settings(id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL); \
             PRAGMA user_version=1;",
        )
        .unwrap();
        conn.execute(
            "INSERT INTO settings(id,data) VALUES(1,?1)",
            [value.to_string()],
        )
        .unwrap();
        self.env.variables.insert(
            "MULTI_SEARCH_CONFIG_DB".into(),
            path.to_string_lossy().into_owned(),
        );
        path
    }
}

impl Drop for TempEnv {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.root);
    }
}

static UNIT_FAKE_CLI: OnceLock<PathBuf> = OnceLock::new();

const UNIT_FAKE_CLI_SOURCE: &str = r##"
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

fn emit(json: &str) {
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

    emit(r#"{"event":"route","t_ms":1,"active_sources":["hackernews"]}"#);
    if search_ms > 0 {
        thread::sleep(Duration::from_millis(search_ms));
    }
    emit(r#"{"event":"fusion","t_ms":2,"candidate_count":1}"#);
    if rerank_ms > 0 {
        emit(r#"{"event":"rerank_start","t_ms":3}"#);
        thread::sleep(Duration::from_millis(rerank_ms));
        emit(r#"{"event":"rerank_done","t_ms":4}"#);
    }
    if fetch_ms > 0 {
        emit(r#"{"event":"fetch_stage_start","t_ms":5}"#);
        thread::sleep(Duration::from_millis(fetch_ms));
        emit(r#"{"event":"fetch_stage_done","t_ms":6}"#);
    }
    println!(r#"{{"outcome":"success","results":[{{"title":"m08-unit-ok","body_available":true}}],"errors":[]}}"#);
}
"##;

fn unit_fake_cli() -> PathBuf {
    UNIT_FAKE_CLI
        .get_or_init(|| {
            let target_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("target");
            std::fs::create_dir_all(&target_dir).unwrap();
            let src = target_dir.join(format!("m08-unit-cli-{}.rs", std::process::id()));
            let tmp = target_dir.join(format!("m08-unit-cli-{}.tmp", std::process::id()));
            let bin = target_dir.join("m08-unit-cli.exe");
            std::fs::write(&src, UNIT_FAKE_CLI_SOURCE).unwrap();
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

#[cfg(not(windows))]
fn process_alive(pid: u32) -> bool {
    Command::new("kill")
        .args(["-0", &pid.to_string()])
        .status()
        .map(|s| s.success())
        .unwrap_or(false)
}

#[cfg(windows)]
fn process_alive(pid: u32) -> bool {
    use windows_sys::Win32::{
        Foundation::CloseHandle,
        System::Threading::{GetExitCodeProcess, OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION},
    };
    unsafe {
        let handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
        if handle.is_null() {
            return false;
        }
        let mut code = 0;
        let ok = GetExitCodeProcess(handle, &mut code) != 0;
        CloseHandle(handle);
        ok && code == 259
    }
}

fn with_execution_manager<T>(
    env: &RuntimeEnvironment,
    run: impl FnOnce(&ExecutionManager<'_>) -> T,
) -> T {
    let slot = Mutex::new(None);
    let next_id = AtomicU64::new(1);
    let closed = AtomicBool::new(false);
    let manager = ExecutionManager {
        environment: env,
        execution_slot: &slot,
        next_id: &next_id,
        closed: &closed,
        discovery: CliDiscovery::new(env, None, None),
        install: InstallManager { environment: env },
    };
    run(&manager)
}

fn wait_done(manager: &ExecutionManager<'_>, id: u64, limit: Duration) -> ExecutionStatus {
    let started = Instant::now();
    loop {
        let status = manager.execution(id).unwrap();
        if status.status != "running" {
            return status;
        }
        assert!(started.elapsed() < limit, "timed out waiting for execution {id}");
        thread::sleep(Duration::from_millis(10));
    }
}

#[test]
fn budget_matches_cli_stage_combinations_with_startup_overhead() {
    // 1. Default config (no rerank, default 60s body fetch): 15 + 0 + 60 + 10 = 85s.
    let env = TempEnv::new();
    let default_budget = search_timeout_budget(15, &env.env);
    assert_eq!(
        default_budget,
        SearchTimeoutBudget {
            search_secs: 15,
            rerank_secs: 0,
            fetch_secs: 60,
            overhead_secs: STARTUP_OVERHEAD_SECS,
            total_secs: 85,
        }
    );
    assert!(
        !env.root.join(".multi-search/config.sqlite").exists(),
        "reading the timeout budget must never create a new config database"
    );

    // 2. Search + enabled rerank (default 10s) + default fetch (60s): 15 + 10 + 60 + 10 = 95s.
    let mut rerank_default = TempEnv::new();
    rerank_default.write_sqlite_settings(serde_json::json!({
        "ranking": {
            "mode": "rrf_model",
            "base_url": "http://127.0.0.1:3425/v1",
            "model": "systemone-test"
        }
    }));
    assert_eq!(
        search_timeout_budget(15, &rerank_default.env),
        SearchTimeoutBudget {
            search_secs: 15,
            rerank_secs: 10,
            fetch_secs: 60,
            overhead_secs: STARTUP_OVERHEAD_SECS,
            total_secs: 95,
        }
    );

    // 3. Search (90s `all` route) + max rerank (60s) + default fetch (60s): 90 + 60 + 60 + 10 = 220s.
    let mut all_max = TempEnv::new();
    all_max.write_sqlite_settings(serde_json::json!({
        "ranking": {
            "mode": "rrf_model",
            "base_url": "https://rerank.example/v1",
            "model": "systemone-test",
            "rerank_timeout": 60
        }
    }));
    assert_eq!(
        search_timeout_budget(90, &all_max.env),
        SearchTimeoutBudget {
            search_secs: 90,
            rerank_secs: 60,
            fetch_secs: 60,
            overhead_secs: STARTUP_OVERHEAD_SECS,
            total_secs: 220,
        }
    );

    // 4. Search only (`scrape_timeout: 0`, rerank off): 15 + 0 + 0 + 10 = 25s.
    let mut no_fetch = TempEnv::new();
    no_fetch.write_sqlite_settings(serde_json::json!({"scrape_timeout": 0}));
    assert_eq!(
        search_timeout_budget(15, &no_fetch.env),
        SearchTimeoutBudget {
            search_secs: 15,
            rerank_secs: 0,
            fetch_secs: 0,
            overhead_secs: STARTUP_OVERHEAD_SECS,
            total_secs: 25,
        }
    );

    // 5. Search + float rerank_timeout (10.5 -> 11s) + custom string scrape_timeout ("25"): 15 + 11 + 25 + 10 = 61s.
    let mut custom = TempEnv::new();
    custom.write_sqlite_settings(serde_json::json!({
        "scrape_timeout": "25",
        "ranking": {
            "mode": "rrf_model",
            "base_url": "http://127.0.0.1:3425/v1",
            "model": "m",
            "rerank_timeout": 10.5
        }
    }));
    assert_eq!(
        search_timeout_budget(15, &custom.env),
        SearchTimeoutBudget {
            search_secs: 15,
            rerank_secs: 11,
            fetch_secs: 25,
            overhead_secs: STARTUP_OVERHEAD_SECS,
            total_secs: 61,
        }
    );
}

#[test]
fn config_precedence_matches_cli_env_over_sqlite_over_user_json() {
    let mut env = TempEnv::new();
    let user_dir = env.root.join(".multi-search");
    std::fs::create_dir_all(&user_dir).unwrap();
    std::fs::write(
        user_dir.join("multi-search-config.json"),
        "\u{feff}{\"scrape_timeout\": 20}",
    )
    .unwrap();
    assert_eq!(search_timeout_budget(10, &env.env).fetch_secs, 20);

    // Once config.sqlite has a settings row, it overrides user JSON.
    env.write_sqlite_settings(serde_json::json!({"scrape_timeout": 35}));
    assert_eq!(search_timeout_budget(10, &env.env).fetch_secs, 35);

    // Explicit MULTI_SEARCH_CONFIG overrides both SQLite and user JSON.
    let explicit = env.root.join("explicit.json");
    std::fs::write(
        &explicit,
        r#"{"scrape_timeout": 12, "ranking": {"mode": "rrf_model", "base_url": "http://127.0.0.1:3425/v1", "model": "m", "rerank_timeout": 18}}"#,
    )
    .unwrap();
    env.env.variables.insert(
        "MULTI_SEARCH_CONFIG".into(),
        explicit.to_string_lossy().into_owned(),
    );
    assert_eq!(
        search_timeout_budget(10, &env.env),
        SearchTimeoutBudget {
            search_secs: 10,
            rerank_secs: 18,
            fetch_secs: 12,
            overhead_secs: STARTUP_OVERHEAD_SECS,
            total_secs: 50,
        }
    );
}

#[test]
fn budget_prevents_numeric_overflow_and_bounds_invalid_or_extreme_configs() {
    // Direct compute with max integer inputs must never panic or wrap.
    let extreme = SearchTimeoutBudget::compute(u32::MAX, u64::MAX, u64::MAX);
    assert_eq!(extreme.rerank_secs, u64::from(crate::settings::RANKING_RERANK_TIMEOUT_MAX));
    assert_eq!(extreme.fetch_secs, MAX_SCRAPE_TIMEOUT_SECS);
    assert_eq!(extreme.total_secs, MAX_SEARCH_EXECUTION_TIMEOUT_SECS);

    // Huge JSON integers / strings are bounded, never overflowing.
    let huge_json: Map<String, Value> = serde_json::from_str(
        r#"{"scrape_timeout": 99999999999999999999999999999}"#,
    )
    .unwrap();
    assert_eq!(configured_scrape_timeout(&huge_json), MAX_SCRAPE_TIMEOUT_SECS);

    let huge_str: Map<String, Value> = serde_json::from_str(
        r#"{"scrape_timeout": "99999999999999999999999999999"}"#,
    )
    .unwrap();
    assert_eq!(configured_scrape_timeout(&huge_str), MAX_SCRAPE_TIMEOUT_SECS);

    // Negative or malformed scrape_timeout clamps to 0.
    for raw in [
        r#"{"scrape_timeout": -5}"#,
        r#"{"scrape_timeout": "-99999999999999999999999999999"}"#,
        r#"{"scrape_timeout": "bad"}"#,
        r#"{"scrape_timeout": []}"#,
    ] {
        let map: Map<String, Value> = serde_json::from_str(raw).unwrap();
        assert_eq!(configured_scrape_timeout(&map), 0, "input {raw}");
    }

    // Disabled or invalid ranking blocks add 0s to rerank budget.
    for raw in [
        r#"{"ranking": {"mode": "rrf", "rerank_timeout": 60}}"#,
        r#"{"ranking": {"mode": "rrf_model", "base_url": "", "model": "m", "rerank_timeout": 30}}"#,
        r#"{"ranking": {"mode": "rrf_model", "base_url": "ftp://bad", "model": "m", "rerank_timeout": 30}}"#,
        r#"{"ranking": {"mode": "rrf_model", "base_url": "http://127.0.0.1:3425/v1", "model": "m", "rerank_timeout": 61}}"#,
        r#"{"ranking": {"mode": "rrf_model", "base_url": "http://127.0.0.1:3425/v1", "model": "m", "rerank_timeout": 0}}"#,
        r#"{"ranking": {"mode": "rrf_model", "base_url": "http://127.0.0.1:3425/v1", "model": "m", "rerank_timeout": true}}"#,
    ] {
        let map: Map<String, Value> = serde_json::from_str(raw).unwrap();
        assert_eq!(configured_rerank_timeout(&map), 0, "input {raw}");
    }
}

#[test]
fn controllable_delay_stages_succeed_within_budget_time_out_over_budget_and_cancel_cleanly() {
    // Scale 1 budgeted second -> 10 ms so all stage combinations, timeout, and cancel run in <2s.
    let scale = |budget: SearchTimeoutBudget| Duration::from_millis(budget.total_secs * 10);

    // (a) Search + rerank + fetch within calibrated scaled budget returns full payload & progress.
    let mut ok_env = TempEnv::new();
    std::fs::copy(unit_fake_cli(), ok_env.root.join(crate::CLI_FILE_NAME)).unwrap();
    ok_env.write_sqlite_settings(serde_json::json!({
        "scrape_timeout": 20,
        "ranking": {
            "mode": "rrf_model",
            "base_url": "http://127.0.0.1:3425/v1",
            "model": "systemone-test",
            "rerank_timeout": 15
        }
    }));
    // Calibrated budget = 10 + 15 + 20 + 10 = 55s -> scaled 550ms.
    // Old `timeout + 10` would be 20s -> scaled 200ms, which would kill a 350ms multi-stage run!
    let ok_budget = search_timeout_budget(10, &ok_env.env);
    assert_eq!(ok_budget.total_secs, 55);
    ok_env.env.variables.insert("FIXTURE_SEARCH_DELAY_MS".into(), "80".into());
    ok_env.env.variables.insert("FIXTURE_RERANK_DELAY_MS".into(), "120".into());
    ok_env.env.variables.insert("FIXTURE_FETCH_DELAY_MS".into(), "150".into());
    with_execution_manager(&ok_env.env, |manager| {
        let id = manager
            .start_search_with_timeout(
                SearchOptions {
                    query: "all-stages".into(),
                    route: "dev".into(),
                    sources: vec!["hackernews".into()],
                    timeout: 10,
                },
                scale(ok_budget),
            )
            .unwrap();
        let done = wait_done(manager, id, Duration::from_secs(5));
        assert_eq!(done.status, "success", "error={}", done.error);
        assert_eq!(done.payload.unwrap()["results"][0]["title"], "m08-unit-ok");
        let events: Vec<&str> = done.progress.iter().filter_map(|e| e["event"].as_str()).collect();
        assert!(events.contains(&"rerank_done") && events.contains(&"fetch_stage_done"), "{events:?}");
    });

    // (b) Over-budget fetch stage times out, keeps progress up to timeout, and kills descendants.
    let mut timeout_env = TempEnv::new();
    std::fs::copy(unit_fake_cli(), timeout_env.root.join(crate::CLI_FILE_NAME)).unwrap();
    timeout_env.write_sqlite_settings(serde_json::json!({"scrape_timeout": 10}));
    let child_pid = timeout_env.root.join("unit-timeout-child.pid");
    timeout_env.env.variables.insert("FIXTURE_CHILD_PID".into(), child_pid.to_string_lossy().into_owned());
    timeout_env.env.variables.insert("FIXTURE_SEARCH_DELAY_MS".into(), "50".into());
    timeout_env.env.variables.insert("FIXTURE_FETCH_DELAY_MS".into(), "5000".into());
    let timeout_budget = search_timeout_budget(5, &timeout_env.env);
    assert_eq!(timeout_budget.total_secs, 25); // 5 + 0 + 10 + 10 = 25s -> scaled 250ms
    with_execution_manager(&timeout_env.env, |manager| {
        let id = manager
            .start_search_with_timeout(
                SearchOptions {
                    query: "slow-fetch".into(),
                    route: "dev".into(),
                    sources: vec!["hackernews".into()],
                    timeout: 5,
                },
                scale(timeout_budget),
            )
            .unwrap();
        let wait_pid = Instant::now();
        while !child_pid.is_file() {
            assert!(wait_pid.elapsed() < Duration::from_secs(3));
            thread::sleep(Duration::from_millis(5));
        }
        let pid: u32 = std::fs::read_to_string(&child_pid).unwrap().parse().unwrap();
        let done = wait_done(manager, id, Duration::from_secs(5));
        assert_eq!(done.status, "timed_out");
        assert_eq!(done.error, "CLI 超过测试执行时限");
        assert!(!process_alive(pid), "descendant process must be killed on timeout");
        let events: Vec<&str> = done.progress.iter().filter_map(|e| e["event"].as_str()).collect();
        assert!(events.contains(&"fetch_stage_start"), "stage progress before timeout is preserved: {events:?}");
    });

    // (c) Cancel during delayed rerank stage stops promptly and cleans up descendants.
    let mut cancel_env = TempEnv::new();
    std::fs::copy(unit_fake_cli(), cancel_env.root.join(crate::CLI_FILE_NAME)).unwrap();
    let child_pid = cancel_env.root.join("unit-cancel-child.pid");
    cancel_env.env.variables.insert("FIXTURE_CHILD_PID".into(), child_pid.to_string_lossy().into_owned());
    cancel_env.env.variables.insert("FIXTURE_RERANK_DELAY_MS".into(), "10000".into());
    with_execution_manager(&cancel_env.env, |manager| {
        let id = manager
            .start_search_with_timeout(
                SearchOptions {
                    query: "cancel-rerank".into(),
                    route: "dev".into(),
                    sources: vec!["hackernews".into()],
                    timeout: 15,
                },
                Duration::from_secs(90),
            )
            .unwrap();
        let wait_pid = Instant::now();
        while !child_pid.is_file() {
            assert!(wait_pid.elapsed() < Duration::from_secs(3));
            thread::sleep(Duration::from_millis(5));
        }
        let pid: u32 = std::fs::read_to_string(&child_pid).unwrap().parse().unwrap();
        let cancelled = manager.cancel_search(id).unwrap();
        assert_eq!(cancelled.status, "cancelled");
        assert!(!process_alive(pid), "descendant process must be killed on cancel");
    });
}
