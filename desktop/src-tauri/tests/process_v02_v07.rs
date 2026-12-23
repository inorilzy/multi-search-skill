//! Regression tests for V02 (post-complete login balance probe, natural exit, grace timeout,
//! cancel/shutdown) and V07 (isolated Unix process group cleanup without external `kill`).
#[cfg(unix)]
use super::OwnedProcess;
use crate::RuntimeEnvironment;
use std::{
    collections::BTreeMap,
    path::{Path, PathBuf},
    process::Command,
    sync::OnceLock,
    thread,
    time::{Duration, Instant},
};

static HELPER_BIN: OnceLock<PathBuf> = OnceLock::new();

const HELPER_SOURCE: &str = r#"
use std::{
    env,
    fs,
    io::{self, Write},
    path::PathBuf,
    process::{Command, Stdio},
    thread,
    time::Duration,
};

fn write_atomic(path: &PathBuf, content: &str) {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).unwrap();
    }
    let tmp = path.with_extension(format!("tmp-{}", std::process::id()));
    fs::write(&tmp, content).unwrap();
    fs::rename(&tmp, path).unwrap();
}

fn spawn_descendant(pid_file: &str) {
    let exe = env::current_exe().unwrap();
    let child = Command::new(exe)
        .arg("descendant")
        .env("FIXTURE_CHILD_PID", pid_file)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .unwrap();
    // Wait until the descendant writes its pid so the parent test can observe it.
    let path = PathBuf::from(pid_file);
    for _ in 0..500 {
        if path.is_file() {
            break;
        }
        thread::sleep(Duration::from_millis(5));
    }
    let _ = child;
}

fn main() {
    let args: Vec<String> = env::args().skip(1).collect();
    match args.first().map(String::as_str) {
        Some("descendant") => {
            if let Ok(path) = env::var("FIXTURE_CHILD_PID") {
                let p = PathBuf::from(path);
                write_atomic(&p, &std::process::id().to_string());
            }
            thread::sleep(Duration::from_secs(60));
        }
        Some("spawn-tree") => {
            if let Ok(path) = env::var("FIXTURE_LEADER_PID") {
                write_atomic(&PathBuf::from(path), &std::process::id().to_string());
            }
            if let Ok(child_path) = env::var("FIXTURE_CHILD_PID") {
                spawn_descendant(&child_path);
            }
            let mut stdout = io::stdout();
            writeln!(stdout, "ready").unwrap();
            stdout.flush().unwrap();
            thread::sleep(Duration::from_secs(60));
        }
        Some("login") => {
            if let Ok(path) = env::var("FIXTURE_LOGIN_PID") {
                write_atomic(&PathBuf::from(path), &std::process::id().to_string());
            }
            if let Ok(child_path) = env::var("FIXTURE_CHILD_PID") {
                spawn_descendant(&child_path);
            }
            if let (Ok(home), Ok(keys_json)) = (env::var("HOME"), env::var("FIXTURE_WRITE_KEYS_JSON")) {
                let keys_path = PathBuf::from(home).join(".multi-search").join("keys.json");
                write_atomic(&keys_path, &keys_json);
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
            if let Ok(delay_ms) = env::var("FIXTURE_POST_COMPLETE_DELAY_MS") {
                if let Ok(ms) = delay_ms.parse::<u64>() {
                    thread::sleep(Duration::from_millis(ms));
                }
            }
            if let Ok(noise) = env::var("FIXTURE_POST_COMPLETE_STDOUT") {
                let mut stdout = io::stdout();
                writeln!(stdout, "{noise}").unwrap();
                stdout.flush().unwrap();
            }
            if let (Ok(home), Ok(cache_json)) = (env::var("HOME"), env::var("FIXTURE_BALANCE_CACHE_JSON")) {
                let cache_path = PathBuf::from(home).join(".multi-search").join("balance-cache.json");
                write_atomic(&cache_path, &cache_json);
            }
            if let Ok(code_str) = env::var("FIXTURE_POST_COMPLETE_EXIT_CODE") {
                if let Ok(code) = code_str.parse::<i32>() {
                    std::process::exit(code);
                }
            }
        }
        _ => {}
    }
}
"#;

fn helper_cli() -> PathBuf {
    if let Ok(path) = std::env::var("V07_HELPER_BIN") {
        return PathBuf::from(path);
    }
    HELPER_BIN
        .get_or_init(|| {
            let stem = std::env::current_exe()
                .ok()
                .and_then(|p| p.file_stem().map(|s| s.to_string_lossy().into_owned()))
                .unwrap_or_else(|| "process-v02-v07".to_string());
            let dir = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("target");
            std::fs::create_dir_all(&dir).unwrap();
            let src = dir.join(format!("fixture-process-v02-v07-{stem}.rs"));
            let bin = dir.join(format!("fixture-process-v02-v07-{stem}.exe"));
            let tmp = bin.with_extension(format!("tmp-{}", std::process::id()));
            std::fs::write(&src, HELPER_SOURCE).unwrap();
            let output = Command::new("rustc")
                .args(["--edition=2021"])
                .arg(&src)
                .args(["-o"])
                .arg(&tmp)
                .output()
                .unwrap();
            assert!(
                output.status.success(),
                "failed to compile helper CLI: {}",
                String::from_utf8_lossy(&output.stderr)
            );
            std::fs::rename(&tmp, &bin).unwrap();
            bin
        })
        .clone()
}

struct TempDir(PathBuf);

impl TempDir {
    fn new(prefix: &str) -> Self {
        static COUNTER: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
        let n = COUNTER.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
        let path = std::env::temp_dir().join(format!("{prefix}-{}-{n}", std::process::id()));
        let _ = std::fs::remove_dir_all(&path);
        std::fs::create_dir_all(&path).unwrap();
        Self(path)
    }

    fn path(&self) -> &Path {
        &self.0
    }
}

impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

#[cfg(unix)]
extern "C" {
    fn kill(pid: i32, sig: i32) -> i32;
}

#[cfg(unix)]
fn pid_alive(pid: u32) -> bool {
    let Ok(p) = i32::try_from(pid) else {
        return false;
    };
    if p <= 0 {
        return false;
    }
    let rc = unsafe { kill(p, 0) };
    if rc == 0 {
        return true;
    }
    // EPERM means the process exists even though we cannot signal it.
    std::io::Error::last_os_error().raw_os_error() == Some(1)
}

#[cfg(unix)]
fn wait_for_pid_file(path: &Path) -> u32 {
    let started = Instant::now();
    loop {
        if let Ok(text) = std::fs::read_to_string(path) {
            if let Ok(pid) = text.trim().parse::<u32>() {
                return pid;
            }
        }
        assert!(
            started.elapsed() < Duration::from_secs(5),
            "timed out waiting for pid file {}",
            path.display()
        );
        thread::sleep(Duration::from_millis(10));
    }
}

#[cfg(unix)]
fn wait_dead(pid: u32, label: &str) {
    let started = Instant::now();
    while pid_alive(pid) {
        assert!(
            started.elapsed() < Duration::from_secs(3),
            "{label} (pid {pid}) remained alive"
        );
        thread::sleep(Duration::from_millis(10));
    }
}

#[cfg(unix)]
struct SentinelGuard(std::process::Child);

#[cfg(unix)]
impl Drop for SentinelGuard {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

#[cfg(unix)]
fn spawn_isolated_sentinel(bin: &Path) -> SentinelGuard {
    use std::os::unix::process::CommandExt;
    use std::process::Stdio;
    let child = Command::new(bin)
        .arg("descendant")
        .process_group(0)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .unwrap();
    SentinelGuard(child)
}

#[cfg(unix)]
fn run_v07_in_isolated_subprocess(test_name: &str, path_env: &Path) {
    let bin = helper_cli();
    let marker = TempDir::new("v07-marker");
    let output = Command::new(std::env::current_exe().unwrap())
        .args(["--exact", test_name, "--nocapture"])
        .env("V07_SUBPROCESS_EXEC", "1")
        .env("V07_HELPER_BIN", &bin)
        .env("V07_MARKER_DIR", marker.path())
        .env("PATH", path_env)
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "isolated V07 subprocess failed:\nstdout:\n{}\nstderr:\n{}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
}

#[cfg(unix)]
fn exercise_tree_cleanup_and_sentinel() {
    let dir = TempDir::new("v07-tree");
    let bin = helper_cli();
    let leader_file = dir.path().join("leader.pid");
    let child_file = dir.path().join("child.pid");
    let sentinel = spawn_isolated_sentinel(&bin);
    let sentinel_pid = sentinel.0.id();

    let mut variables = BTreeMap::new();
    variables.insert(
        "FIXTURE_LEADER_PID".into(),
        leader_file.to_string_lossy().into_owned(),
    );
    variables.insert(
        "FIXTURE_CHILD_PID".into(),
        child_file.to_string_lossy().into_owned(),
    );
    let env = RuntimeEnvironment {
        app_path: vec![],
        user_path: vec![],
        variables,
        cwd: dir.path().to_path_buf(),
    };
    let process = OwnedProcess::spawn(&bin, &["spawn-tree".into()], &env, &[]).unwrap();
    let leader_pid = wait_for_pid_file(&leader_file);
    let child_pid = wait_for_pid_file(&child_file);
    assert!(pid_alive(leader_pid), "leader should be alive before terminate");
    assert!(pid_alive(child_pid), "descendant should be alive before terminate");

    let _output = process.finish(None, false);

    // Ensure any leaked descendant is cleaned up even if the assertion fails.
    let child_died = {
        let started = Instant::now();
        while pid_alive(child_pid) && started.elapsed() < Duration::from_secs(2) {
            thread::sleep(Duration::from_millis(10));
        }
        !pid_alive(child_pid)
    };
    let leader_died = {
        let started = Instant::now();
        while pid_alive(leader_pid) && started.elapsed() < Duration::from_secs(2) {
            thread::sleep(Duration::from_millis(10));
        }
        !pid_alive(leader_pid)
    };
    if !child_died {
        unsafe {
            kill(child_pid as i32, 9);
        }
    }
    assert!(leader_died, "leader process {leader_pid} survived terminate");
    assert!(
        child_died,
        "descendant process {child_pid} survived terminate when external kill was unavailable/failing"
    );
    assert!(
        pid_alive(sentinel_pid),
        "unrelated sentinel process {sentinel_pid} must not be killed"
    );
}

#[cfg(unix)]
#[test]
fn v07_terminate_reclaims_unix_descendants_when_kill_tool_missing() {
    if std::env::var("V07_SUBPROCESS_EXEC").as_deref() == Ok("1") {
        exercise_tree_cleanup_and_sentinel();
        return;
    }
    let _ = helper_cli();
    let empty_path = TempDir::new("v07-empty-path");
    run_v07_in_isolated_subprocess(
        "process::process_v02_v07::v07_terminate_reclaims_unix_descendants_when_kill_tool_missing",
        empty_path.path(),
    );
}

#[cfg(unix)]
#[test]
fn v07_terminate_reclaims_unix_descendants_when_kill_tool_fails() {
    if std::env::var("V07_SUBPROCESS_EXEC").as_deref() == Ok("1") {
        exercise_tree_cleanup_and_sentinel();
        return;
    }
    use std::os::unix::fs::PermissionsExt;
    let _ = helper_cli();
    let stub_dir = TempDir::new("v07-failing-kill");
    let kill_stub = stub_dir.path().join("kill");
    std::fs::write(&kill_stub, "#!/bin/sh\nexit 1\n").unwrap();
    let mut perms = std::fs::metadata(&kill_stub).unwrap().permissions();
    perms.set_mode(0o755);
    std::fs::set_permissions(&kill_stub, perms).unwrap();
    run_v07_in_isolated_subprocess(
        "process::process_v02_v07::v07_terminate_reclaims_unix_descendants_when_kill_tool_fails",
        stub_dir.path(),
    );
}

#[cfg(unix)]
#[test]
fn v07_signal_process_group_rejects_non_positive_and_out_of_range_pids() {
    assert_eq!(
        super::signal_process_group(0, super::SIGKILL).unwrap_err().kind(),
        std::io::ErrorKind::InvalidInput
    );
    assert_eq!(
        super::signal_process_group(u32::MAX, super::SIGKILL).unwrap_err().kind(),
        std::io::ErrorKind::InvalidInput
    );
}

#[cfg(unix)]
#[test]
fn v07_bounded_with_timeout_reclaims_unix_descendants_without_external_kill() {
    if std::env::var("V07_SUBPROCESS_EXEC").as_deref() == Ok("1") {
        let dir = TempDir::new("v07-bounded");
        let bin = helper_cli();
        let child_file = dir.path().join("child.pid");
        let leader_file = dir.path().join("leader.pid");
        let mut variables = BTreeMap::new();
        variables.insert(
            "FIXTURE_LEADER_PID".into(),
            leader_file.to_string_lossy().into_owned(),
        );
        variables.insert(
            "FIXTURE_CHILD_PID".into(),
            child_file.to_string_lossy().into_owned(),
        );
        let env = RuntimeEnvironment {
            app_path: vec![],
            user_path: vec![],
            variables,
            cwd: dir.path().to_path_buf(),
        };
        let output = super::bounded_with(
            &bin,
            &["spawn-tree".into()],
            &env,
            &[],
            Duration::from_millis(1200),
        )
        .unwrap();
        assert!(output.timed_out);
        assert_eq!(output.code, None);
        let child_pid = wait_for_pid_file(&child_file);
        let started = Instant::now();
        while pid_alive(child_pid) && started.elapsed() < Duration::from_secs(2) {
            thread::sleep(Duration::from_millis(10));
        }
        let alive = pid_alive(child_pid);
        if alive {
            unsafe {
                kill(child_pid as i32, 9);
            }
        }
        assert!(!alive, "descendant {child_pid} survived bounded_with timeout");
        return;
    }
    let _ = helper_cli();
    let empty_path = TempDir::new("v07-bounded-empty-path");
    run_v07_in_isolated_subprocess(
        "process::process_v02_v07::v07_bounded_with_timeout_reclaims_unix_descendants_without_external_kill",
        empty_path.path(),
    );
}

#[cfg(unix)]
fn wait_for_status(
    logins: &crate::oauth_login::OAuthLogins,
    id: u64,
    predicate: impl Fn(&crate::oauth_login::OAuthLoginStatus) -> bool,
) -> crate::oauth_login::OAuthLoginStatus {
    let started = Instant::now();
    loop {
        let state = logins.poll(id).unwrap();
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

#[cfg(unix)]
fn v02_env(
    dir: &Path,
    events: &[&str],
    extra: &[(&str, String)],
) -> (RuntimeEnvironment, PathBuf) {
    let bin = helper_cli();
    let events_file = dir.join("events.jsonl");
    std::fs::write(&events_file, format!("{}\n", events.join("\n"))).unwrap();
    let mut variables = BTreeMap::new();
    variables.insert("HOME".into(), dir.to_string_lossy().into_owned());
    variables.insert("USERPROFILE".into(), dir.to_string_lossy().into_owned());
    variables.insert(
        "FIXTURE_LOGIN_EVENTS_FILE".into(),
        events_file.to_string_lossy().into_owned(),
    );
    for (k, v) in extra {
        variables.insert((*k).into(), v.clone());
    }
    (
        RuntimeEnvironment {
            app_path: vec![],
            user_path: vec![],
            variables,
            cwd: dir.to_path_buf(),
        },
        bin,
    )
}

#[cfg(unix)]
#[test]
fn v02_delayed_balance_probe_finishes_and_writes_cache_on_natural_exit() {
    let dir = TempDir::new("v02-natural-exit");
    let leader_file = dir.path().join("leader.pid");
    let child_file = dir.path().join("child.pid");
    let keys_json = serde_json::json!({"firecrawl": "fc-synthetic-v02-key"}).to_string();
    let cache_json = serde_json::json!({"schema_version": 1, "entries": {"firecrawl|fp": {"status": "ok"}}}).to_string();
    let (env, bin) = v02_env(
        dir.path(),
        &[
            r#"{"event":"open_url","url":"https://www.firecrawl.dev/cli-auth?code_challenge=synthetic"}"#,
            r#"{"event":"waiting"}"#,
            r#"{"event":"notice","message":"正在确认额度"}"#,
            r#"{"event":"complete","credential":"firecrawl","needs_search_key":false}"#,
        ],
        &[
            ("FIXTURE_LOGIN_PID", leader_file.to_string_lossy().into_owned()),
            ("FIXTURE_CHILD_PID", child_file.to_string_lossy().into_owned()),
            ("FIXTURE_WRITE_KEYS_JSON", keys_json.clone()),
            ("FIXTURE_POST_COMPLETE_DELAY_MS", "250".into()),
            ("FIXTURE_BALANCE_CACHE_JSON", cache_json.clone()),
        ],
    );
    let logins = crate::oauth_login::OAuthLogins::with_opener(std::sync::Arc::new(|_| Ok(())));
    let id = logins.start(&env, &bin, "firecrawl").unwrap();
    let complete = wait_for_status(&logins, id, |s| s.phase == "complete");
    assert_eq!(complete.needs_search_key, Some(false));
    assert_eq!(complete.message.as_deref(), Some("正在确认额度"));

    let keys_path = dir.path().join(".multi-search").join("keys.json");
    let cache_path = dir.path().join(".multi-search").join("balance-cache.json");
    assert!(keys_path.is_file(), "credentials must already be saved before complete");

    let started = Instant::now();
    while !cache_path.is_file() && started.elapsed() < Duration::from_secs(3) {
        thread::sleep(Duration::from_millis(20));
    }
    assert!(
        cache_path.is_file(),
        "balance-cache.json must be written by the post-complete balance probe before natural exit"
    );
    let cache_text = std::fs::read_to_string(&cache_path).unwrap();
    assert_eq!(
        serde_json::from_str::<serde_json::Value>(&cache_text).unwrap(),
        serde_json::from_str::<serde_json::Value>(&cache_json).unwrap()
    );
    wait_dead(wait_for_pid_file(&leader_file), "login leader");
    wait_dead(wait_for_pid_file(&child_file), "login descendant");
}

#[cfg(unix)]
#[test]
fn v02_complete_followed_by_stray_stdout_keeps_completed_state_and_m07_fields() {
    let dir = TempDir::new("v02-stray-stdout");
    let keys_json = serde_json::json!({"parallel": "pk-synthetic-v02"}).to_string();
    let cache_json = serde_json::json!({"schema_version": 1, "entries": {"parallel|fp": {"status": "ok"}}}).to_string();
    let (env, bin) = v02_env(
        dir.path(),
        &[
            r#"{"event":"open_url","url":"https://platform.parallel.ai/device?user_code=AB-12","user_code":"AB-12"}"#,
            r#"{"event":"waiting"}"#,
            r#"{"event":"complete","credential":"parallel_account","needs_search_key":true,"path_conflict":true,"message":"已保存登录：@alice"}"#,
        ],
        &[
            ("FIXTURE_WRITE_KEYS_JSON", keys_json),
            ("FIXTURE_POST_COMPLETE_DELAY_MS", "120".into()),
            ("FIXTURE_POST_COMPLETE_STDOUT", "not-json-after-complete".into()),
            ("FIXTURE_BALANCE_CACHE_JSON", cache_json),
            ("FIXTURE_POST_COMPLETE_EXIT_CODE", "1".into()),
        ],
    );
    let logins = crate::oauth_login::OAuthLogins::with_opener(std::sync::Arc::new(|_| Ok(())));
    let id = logins.start(&env, &bin, "parallel").unwrap();
    let complete = wait_for_status(&logins, id, |s| s.phase == "complete");
    let cache_path = dir.path().join(".multi-search").join("balance-cache.json");
    let started = Instant::now();
    while !cache_path.is_file() && started.elapsed() < Duration::from_secs(3) {
        thread::sleep(Duration::from_millis(20));
    }
    assert!(cache_path.is_file(), "post-complete probe should finish");
    // Give monitor a moment to finish draining after natural exit.
    thread::sleep(Duration::from_millis(80));
    let final_state = logins.poll(id).unwrap();
    assert_eq!(final_state.phase, "complete");
    assert_eq!(final_state.needs_search_key, Some(true));
    assert_eq!(final_state.path_conflict, Some(true));
    assert_eq!(final_state.message.as_deref(), Some("已保存登录：@alice"));
    assert_eq!(complete.user_code.as_deref(), Some("AB-12"));
}

#[cfg(unix)]
#[test]
fn v02_cancel_during_post_complete_probe_reaps_tree_and_keeps_completed_login() {
    let dir = TempDir::new("v02-cancel-post-complete");
    let leader_file = dir.path().join("leader.pid");
    let child_file = dir.path().join("child.pid");
    let keys_json = serde_json::json!({"firecrawl": "fc-synthetic-cancel-v02"}).to_string();
    let cache_json = serde_json::json!({"schema_version": 1, "entries": {}}).to_string();
    let (env, bin) = v02_env(
        dir.path(),
        &[
            r#"{"event":"open_url","url":"https://www.firecrawl.dev/cli-auth?code_challenge=synthetic"}"#,
            r#"{"event":"waiting"}"#,
            r#"{"event":"complete","credential":"firecrawl","needs_search_key":true,"message":"已保存登录"}"#,
        ],
        &[
            ("FIXTURE_LOGIN_PID", leader_file.to_string_lossy().into_owned()),
            ("FIXTURE_CHILD_PID", child_file.to_string_lossy().into_owned()),
            ("FIXTURE_WRITE_KEYS_JSON", keys_json),
            ("FIXTURE_POST_COMPLETE_DELAY_MS", "30000".into()),
            ("FIXTURE_BALANCE_CACHE_JSON", cache_json),
        ],
    );
    let logins = crate::oauth_login::OAuthLogins::with_opener(std::sync::Arc::new(|_| Ok(())));
    let id = logins.start(&env, &bin, "firecrawl").unwrap();
    let complete = wait_for_status(&logins, id, |s| s.phase == "complete");
    assert_eq!(complete.needs_search_key, Some(true));
    assert_eq!(complete.message.as_deref(), Some("已保存登录"));

    let leader_pid = wait_for_pid_file(&leader_file);
    let child_pid = wait_for_pid_file(&child_file);
    // Give the monitor a tick so the post-complete probe is genuinely in flight.
    thread::sleep(Duration::from_millis(50));
    assert!(pid_alive(leader_pid), "probe leader should still be running before cancel");
    assert!(pid_alive(child_pid), "probe descendant should still be running before cancel");

    let cancelled = logins.cancel(id).unwrap();
    assert_eq!(cancelled.phase, "complete", "cancel after complete must keep saved login status");
    assert_eq!(cancelled.needs_search_key, Some(true));
    assert_eq!(cancelled.message.as_deref(), Some("已保存登录"));
    wait_dead(leader_pid, "cancelled post-complete leader");
    wait_dead(child_pid, "cancelled post-complete descendant");
    assert!(dir.path().join(".multi-search").join("keys.json").is_file());
    assert!(!dir.path().join(".multi-search").join("balance-cache.json").exists());
}

#[cfg(unix)]
#[test]
fn v02_shutdown_during_post_complete_probe_reaps_tree_and_keeps_completed_login() {
    let dir = TempDir::new("v02-shutdown-post-complete");
    let leader_file = dir.path().join("leader.pid");
    let child_file = dir.path().join("child.pid");
    let keys_json = serde_json::json!({"firecrawl": "fc-synthetic-shutdown-v02"}).to_string();
    let (env, bin) = v02_env(
        dir.path(),
        &[
            r#"{"event":"open_url","url":"https://www.firecrawl.dev/cli-auth?code_challenge=synthetic"}"#,
            r#"{"event":"waiting"}"#,
            r#"{"event":"complete","credential":"firecrawl","needs_search_key":false,"message":"已保存"}"#,
        ],
        &[
            ("FIXTURE_LOGIN_PID", leader_file.to_string_lossy().into_owned()),
            ("FIXTURE_CHILD_PID", child_file.to_string_lossy().into_owned()),
            ("FIXTURE_WRITE_KEYS_JSON", keys_json),
            ("FIXTURE_POST_COMPLETE_DELAY_MS", "30000".into()),
        ],
    );
    let logins = crate::oauth_login::OAuthLogins::with_opener(std::sync::Arc::new(|_| Ok(())));
    let id = logins.start(&env, &bin, "firecrawl").unwrap();
    wait_for_status(&logins, id, |s| s.phase == "complete");
    let leader_pid = wait_for_pid_file(&leader_file);
    let child_pid = wait_for_pid_file(&child_file);
    thread::sleep(Duration::from_millis(50));
    assert!(pid_alive(leader_pid), "probe leader should still be running before shutdown");
    assert!(pid_alive(child_pid), "probe descendant should still be running before shutdown");

    logins.shutdown();
    wait_dead(leader_pid, "shutdown post-complete leader");
    wait_dead(child_pid, "shutdown post-complete descendant");
    let state = logins.poll(id).unwrap();
    assert_eq!(state.phase, "complete");
    assert_eq!(state.needs_search_key, Some(false));
    assert!(dir.path().join(".multi-search").join("keys.json").is_file());
}

#[cfg(unix)]
#[test]
fn v02_cancel_before_complete_transitions_to_cancelled_and_reaps_tree() {
    let dir = TempDir::new("v02-cancel-before-complete");
    let leader_file = dir.path().join("leader.pid");
    let child_file = dir.path().join("child.pid");
    let (env, bin) = v02_env(
        dir.path(),
        &[
            r#"{"event":"open_url","url":"https://www.firecrawl.dev/cli-auth?code_challenge=synthetic"}"#,
            r#"{"event":"waiting"}"#,
        ],
        &[
            ("FIXTURE_LOGIN_PID", leader_file.to_string_lossy().into_owned()),
            ("FIXTURE_CHILD_PID", child_file.to_string_lossy().into_owned()),
            ("FIXTURE_POST_COMPLETE_DELAY_MS", "30000".into()),
        ],
    );
    let logins = crate::oauth_login::OAuthLogins::with_opener(std::sync::Arc::new(|_| Ok(())));
    let id = logins.start(&env, &bin, "firecrawl").unwrap();
    wait_for_status(&logins, id, |s| s.phase == "waiting");
    let leader_pid = wait_for_pid_file(&leader_file);
    let child_pid = wait_for_pid_file(&child_file);
    assert!(pid_alive(leader_pid));
    assert!(pid_alive(child_pid));

    let state = logins.cancel(id).unwrap();
    assert_eq!(state.phase, "cancelled");
    assert_eq!(state.needs_search_key, None);
    assert_eq!(state.path_conflict, None);
    assert_eq!(state.message, None);
    wait_dead(leader_pid, "cancelled leader");
    wait_dead(child_pid, "cancelled descendant");
}

#[cfg(unix)]
#[test]
fn v02_post_complete_hang_times_out_bounded_and_reclaims_process_tree() {
    let dir = TempDir::new("v02-grace-timeout");
    let leader_file = dir.path().join("leader.pid");
    let child_file = dir.path().join("child.pid");
    let keys_json = serde_json::json!({"firecrawl": "fc-synthetic-grace-v02"}).to_string();
    let cache_json = serde_json::json!({"schema_version": 1, "entries": {}}).to_string();
    let (env, bin) = v02_env(
        dir.path(),
        &[
            r#"{"event":"open_url","url":"https://www.firecrawl.dev/cli-auth?code_challenge=synthetic"}"#,
            r#"{"event":"waiting"}"#,
            r#"{"event":"complete","credential":"firecrawl","needs_search_key":true,"message":"已保存登录"}"#,
        ],
        &[
            ("FIXTURE_LOGIN_PID", leader_file.to_string_lossy().into_owned()),
            ("FIXTURE_CHILD_PID", child_file.to_string_lossy().into_owned()),
            ("FIXTURE_WRITE_KEYS_JSON", keys_json),
            ("FIXTURE_POST_COMPLETE_DELAY_MS", "30000".into()),
            ("FIXTURE_BALANCE_CACHE_JSON", cache_json),
        ],
    );
    let logins = crate::oauth_login::OAuthLogins::with_opener(std::sync::Arc::new(|_| Ok(())))
        .with_complete_grace(Duration::from_millis(200));
    let id = logins.start(&env, &bin, "firecrawl").unwrap();
    let complete = wait_for_status(&logins, id, |s| s.phase == "complete");
    assert_eq!(complete.needs_search_key, Some(true));
    assert_eq!(complete.message.as_deref(), Some("已保存登录"));
    let leader_pid = wait_for_pid_file(&leader_file);
    let child_pid = wait_for_pid_file(&child_file);
    wait_dead(leader_pid, "grace-timed-out leader");
    wait_dead(child_pid, "grace-timed-out descendant");
    let state = logins.poll(id).unwrap();
    assert_eq!(state.phase, "complete");
    assert_eq!(state.needs_search_key, Some(true));
    assert_eq!(state.message.as_deref(), Some("已保存登录"));
    assert!(dir.path().join(".multi-search").join("keys.json").is_file());
    assert!(!dir.path().join(".multi-search").join("balance-cache.json").exists());
}

#[cfg(unix)]
#[test]
fn v02_starting_new_login_reaps_previous_post_complete_probe() {
    let dir1 = TempDir::new("v02-replace-1");
    let leader_file = dir1.path().join("leader.pid");
    let child_file = dir1.path().join("child.pid");
    let (env1, bin1) = v02_env(
        dir1.path(),
        &[
            r#"{"event":"open_url","url":"https://www.firecrawl.dev/cli-auth?code_challenge=synthetic"}"#,
            r#"{"event":"waiting"}"#,
            r#"{"event":"complete","credential":"firecrawl","needs_search_key":false}"#,
        ],
        &[
            ("FIXTURE_LOGIN_PID", leader_file.to_string_lossy().into_owned()),
            ("FIXTURE_CHILD_PID", child_file.to_string_lossy().into_owned()),
            ("FIXTURE_POST_COMPLETE_DELAY_MS", "30000".into()),
        ],
    );
    let dir2 = TempDir::new("v02-replace-2");
    let (env2, bin2) = v02_env(
        dir2.path(),
        &[
            r#"{"event":"open_url","url":"https://www.firecrawl.dev/cli-auth?code_challenge=synthetic"}"#,
            r#"{"event":"waiting"}"#,
            r#"{"event":"complete","credential":"firecrawl","needs_search_key":false}"#,
        ],
        &[],
    );
    let logins = crate::oauth_login::OAuthLogins::with_opener(std::sync::Arc::new(|_| Ok(())));
    let id1 = logins.start(&env1, &bin1, "firecrawl").unwrap();
    wait_for_status(&logins, id1, |s| s.phase == "complete");
    let leader_pid = wait_for_pid_file(&leader_file);
    let child_pid = wait_for_pid_file(&child_file);
    assert!(pid_alive(leader_pid));
    assert!(pid_alive(child_pid));

    let id2 = logins.start(&env2, &bin2, "firecrawl").unwrap();
    wait_dead(leader_pid, "replaced post-complete leader");
    wait_dead(child_pid, "replaced post-complete descendant");
    let state2 = wait_for_status(&logins, id2, |s| s.phase == "complete");
    assert_eq!(state2.phase, "complete");
}

#[cfg(unix)]
#[test]
fn v02_error_event_terminates_immediately_without_grace_wait() {
    let dir = TempDir::new("v02-error-immediate");
    let leader_file = dir.path().join("leader.pid");
    let child_file = dir.path().join("child.pid");
    let (env, bin) = v02_env(
        dir.path(),
        &[
            r#"{"event":"open_url","url":"https://www.firecrawl.dev/cli-auth?code_challenge=synthetic"}"#,
            r#"{"event":"waiting"}"#,
            r#"{"event":"error","error_kind":"provider","message":"授权被拒绝。"}"#,
        ],
        &[
            ("FIXTURE_LOGIN_PID", leader_file.to_string_lossy().into_owned()),
            ("FIXTURE_CHILD_PID", child_file.to_string_lossy().into_owned()),
            ("FIXTURE_POST_COMPLETE_DELAY_MS", "30000".into()),
        ],
    );
    let logins = crate::oauth_login::OAuthLogins::with_opener(std::sync::Arc::new(|_| Ok(())));
    let started = Instant::now();
    let id = logins.start(&env, &bin, "firecrawl").unwrap();
    let state = wait_for_status(&logins, id, |s| s.phase == "error");
    assert_eq!(state.message.as_deref(), Some("授权被拒绝。"));
    wait_dead(wait_for_pid_file(&leader_file), "error leader");
    wait_dead(wait_for_pid_file(&child_file), "error descendant");
    assert!(
        started.elapsed() < Duration::from_secs(3),
        "error events must terminate immediately, not wait for the post-complete grace period"
    );
}
