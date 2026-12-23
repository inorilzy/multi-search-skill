//! Linux: the desktop has no supported user-PATH registration backend, so CLI discovery must
//! fall back to the process PATH and Skill installation must accept a verified managed CLI.
//!
//! The fallback and Skill-plan cases run on every platform because they only inject the
//! unsupported PATH store; the verified-managed-install case uses the production Unix layout.
mod common;

use multi_search_desktop::user_path::UnsupportedPathStore;
use multi_search_desktop::{DesktopManager, RuntimeEnvironment, CLI_FILE_NAME};
use std::sync::Arc;

/// The production Linux build connects this store: registration is unsupported, so every
/// read reports why instead of returning a registered user PATH.
fn linux_manager(environment: RuntimeEnvironment) -> DesktopManager {
    DesktopManager::with_user_path_store(
        environment,
        Arc::new(UnsupportedPathStore("当前平台不支持用户 PATH 注册".into())),
    )
}

#[test]
fn unavailable_user_path_store_falls_back_to_the_process_path() {
    let profile = common::Profile::new();
    let mut environment = profile.environment.clone();
    environment.app_path.clear();
    let manager = linux_manager(environment);

    let status = manager.detect_cli();

    assert_eq!(status.user.status, "ready", "{}", status.user.reason);
    assert_eq!(
        status.user.path.as_deref(),
        Some(profile.root.join(CLI_FILE_NAME).to_str().unwrap())
    );
    assert_eq!(
        status.execution.status, "ready",
        "{}",
        status.execution.reason
    );
}

#[test]
fn process_path_cli_is_accepted_by_the_skill_install_plan() {
    let profile = common::Profile::new();
    let mut environment = profile.environment.clone();
    // Keep app discovery out of the picture so the Skill plan itself must find the user CLI.
    environment.app_path.clear();
    let manager = linux_manager(environment);

    let plan = manager.skill_plan("claude-code", "global", None);

    assert_eq!(plan.status, "ready", "{}", plan.reason);
    assert!(plan.can_install);
}

#[test]
fn unreadable_store_does_not_pretend_a_user_path_was_registered() {
    let profile = common::Profile::new();
    let mut environment = profile.environment.clone();
    environment.app_path.clear();
    let manager = linux_manager(environment);

    let status = manager.detect_cli();

    assert_eq!(status.user.status, "ready", "{}", status.user.reason);
    assert!(
        !status.user.reason.contains("已注册的用户 PATH"),
        "{}",
        status.user.reason
    );
}

#[cfg(not(windows))]
mod managed_cli {
    use super::*;
    use multi_search_desktop::user_path::{MemoryPathStore, PathValue};
    use sha2::{Digest, Sha256};
    use std::{fs, os::unix::fs::PermissionsExt, path::PathBuf};

    fn sha256(bytes: &[u8]) -> String {
        Sha256::digest(bytes)
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect()
    }

    /// Write a verified managed install in the production Unix layout. The real installer
    /// transaction is covered by `install_platform`; discovery only needs its recorded state.
    fn write_managed_cli(profile: &common::Profile, version: &str) -> PathBuf {
        #[cfg(target_os = "macos")]
        let root = profile
            .root
            .join("Library/Application Support/MultiSearch/cli");
        #[cfg(target_os = "linux")]
        let root = profile.root.join(".local/share/MultiSearch/cli");
        let bin = root.join("bin").join(CLI_FILE_NAME);
        fs::create_dir_all(bin.parent().unwrap()).unwrap();
        fs::copy(profile.root.join(CLI_FILE_NAME), &bin).unwrap();
        fs::set_permissions(&bin, fs::Permissions::from_mode(0o755)).unwrap();

        let artifact = fs::read(&bin).unwrap();
        let manifest = serde_json::to_vec(&serde_json::json!({
            "schema": 1,
            "version": version,
            "files": [{
                "path": format!("bin/{CLI_FILE_NAME}"),
                "size": artifact.len(),
                "sha256": sha256(&artifact),
            }],
        }))
        .unwrap();
        fs::write(root.join("manifest.json"), &manifest).unwrap();
        fs::write(
            root.join("active.json"),
            serde_json::to_vec(&serde_json::json!({
                "version": version,
                "manifest_sha256": sha256(&manifest),
            }))
            .unwrap(),
        )
        .unwrap();
        fs::write(
            root.join("multi-search-install.json"),
            serde_json::to_vec(&serde_json::json!({"owner": "multi-search-desktop", "schema": 1}))
                .unwrap(),
        )
        .unwrap();
        bin
    }

    #[test]
    fn verified_managed_cli_allows_skill_install_without_a_user_path() {
        let profile = common::Profile::new();
        let managed = write_managed_cli(&profile, "0.4.0");
        let mut environment = profile.environment.clone();
        environment.app_path.clear();
        environment.user_path.clear();
        let manager = linux_manager(environment);

        let status = manager.detect_cli();
        assert!(status.managed);
        assert_eq!(
            status.execution.path.as_deref(),
            Some(managed.to_str().unwrap())
        );

        let plan = manager.skill_plan("claude-code", "global", None);
        assert_eq!(plan.status, "ready", "{}", plan.reason);
        let installed = manager.skill_install("claude-code", "global", None);
        assert_eq!(installed.status, "installed", "{}", installed.reason);
        assert!(profile
            .root
            .join(".claude/skills/multi-search/SKILL.md")
            .is_file());
    }

    #[test]
    fn verified_managed_cli_supports_status_and_outdated_update_without_a_user_path() {
        let profile = common::Profile::new();
        let managed = write_managed_cli(&profile, "0.4.0");
        let mut environment = profile.environment.clone();
        environment.app_path.clear();
        environment.user_path.clear();
        let manager = linux_manager(environment);

        let status = manager.detect_cli();
        assert!(status.managed);
        assert_eq!(status.user.status, "missing");
        assert_eq!(
            status.execution.path.as_deref(),
            Some(managed.to_str().unwrap())
        );

        let plan = manager.skill_plan("claude-code", "global", None);
        assert_eq!(plan.status, "ready", "{}", plan.reason);
        assert!(plan.can_install);

        let installed = manager.skill_install("claude-code", "global", None);
        assert_eq!(installed.status, "installed", "{}", installed.reason);

        let current = manager
            .skill_status("claude-code", "global", None)
            .unwrap();
        assert_eq!(current.state, multi_search_desktop::InstallState::Current);
        assert!(
            current.cli_compatible,
            "installed Skill must see the same managed CLI as compatible: {}",
            current.compatibility_reason
        );
        assert!(!current.can_update);

        // Simulate an older release and add unmanaged user content to ensure H01 protection holds.
        let target = profile.root.join(".claude/skills/multi-search");
        let marker = target.join(".multi-search-install.json");
        let marker_text = fs::read_to_string(&marker).unwrap().replace(
            &format!("\"skill_version\":\"{}\"", multi_search_desktop::skill_version()),
            "\"skill_version\":\"0\"",
        );
        fs::write(&marker, marker_text).unwrap();
        fs::write(target.join("agents/custom.yaml"), "agent: keep\n").unwrap();
        fs::write(target.join("notes.txt"), "keep user note").unwrap();

        let outdated = manager
            .skill_status("claude-code", "global", None)
            .unwrap();
        assert_eq!(outdated.state, multi_search_desktop::InstallState::Outdated);
        assert!(
            outdated.cli_compatible,
            "outdated Skill must see the managed CLI as compatible: {}",
            outdated.compatibility_reason
        );
        assert!(outdated.can_update);
        assert_eq!(
            outdated.unknown_entries,
            vec!["agents/custom.yaml".to_string(), "notes.txt".to_string()]
        );

        let updated = manager.skill_update("claude-code", "global", None, false);
        assert_eq!(updated.status, "updated", "{}", updated.reason);
        assert!(updated.verified);
        assert!(updated.backup.is_none());
        assert_eq!(
            fs::read_to_string(target.join("agents/custom.yaml")).unwrap(),
            "agent: keep\n"
        );
        assert_eq!(
            fs::read_to_string(target.join("notes.txt")).unwrap(),
            "keep user note"
        );

        let after = manager
            .skill_status("claude-code", "global", None)
            .unwrap();
        assert_eq!(after.state, multi_search_desktop::InstallState::Current);
        assert!(after.cli_compatible, "{}", after.compatibility_reason);
        assert_eq!(
            after.installed_version.as_deref(),
            Some(multi_search_desktop::skill_version().as_str())
        );
        assert!(!after.can_update);
    }

    #[test]
    fn incompatible_or_unready_managed_cli_blocks_plan_status_and_update() {
        let profile = common::Profile::new();
        let managed = write_managed_cli(&profile, "0.4.0");
        let mut base_env = profile.environment.clone();
        base_env.app_path.clear();
        base_env.user_path.clear();

        let ok_manager = linux_manager(base_env.clone());
        let installed = ok_manager.skill_install("claude-code", "global", None);
        assert_eq!(installed.status, "installed", "{}", installed.reason);

        let target = profile.root.join(".claude/skills/multi-search");
        let marker = target.join(".multi-search-install.json");
        let marker_text = fs::read_to_string(&marker).unwrap().replace(
            &format!("\"skill_version\":\"{}\"", multi_search_desktop::skill_version()),
            "\"skill_version\":\"0\"",
        );
        fs::write(&marker, marker_text).unwrap();

        // Incompatible managed CLI (missing required --expand flag) blocks all three entrypoints.
        let mut stale_env = base_env.clone();
        stale_env
            .variables
            .insert("FIXTURE_HELP".into(), "stale".into());
        let stale_manager = linux_manager(stale_env);
        let stale_plan = stale_manager.skill_plan("agents", "global", None);
        assert_eq!(stale_plan.status, "cli_incompatible", "{}", stale_plan.reason);
        assert!(!stale_plan.can_install);
        assert!(stale_plan.reason.contains("--expand"), "{}", stale_plan.reason);
        let stale_status = stale_manager
            .skill_status("claude-code", "global", None)
            .unwrap();
        assert_eq!(
            stale_status.state,
            multi_search_desktop::InstallState::Outdated
        );
        assert!(!stale_status.cli_compatible);
        assert!(!stale_status.can_update);
        assert!(
            stale_status.compatibility_reason.contains("--expand"),
            "{}",
            stale_status.compatibility_reason
        );
        let stale_update = stale_manager.skill_update("claude-code", "global", None, false);
        assert_eq!(stale_update.status, "blocked");
        assert!(!stale_update.verified);
        assert!(
            stale_update.reason.contains("--expand"),
            "{}",
            stale_update.reason
        );

        // Managed CLI failing --version check still blocks all three entrypoints.
        let mut bad_version_env = base_env.clone();
        bad_version_env
            .variables
            .insert("FIXTURE_VERSION".into(), "fail".into());
        let bad_version_manager = linux_manager(bad_version_env);
        let bad_plan = bad_version_manager.skill_plan("agents", "global", None);
        assert_eq!(bad_plan.status, "cli_missing", "{}", bad_plan.reason);
        assert!(!bad_plan.can_install);
        let bad_status = bad_version_manager
            .skill_status("claude-code", "global", None)
            .unwrap();
        assert!(!bad_status.cli_compatible);
        assert!(!bad_status.can_update);
        let bad_update = bad_version_manager.skill_update("claude-code", "global", None, false);
        assert_eq!(bad_update.status, "blocked");
        assert!(!bad_update.verified);

        // Stripping the execute bit invalidates the managed install on Unix and blocks all three.
        fs::set_permissions(&managed, fs::Permissions::from_mode(0o644)).unwrap();
        let non_exec_manager = linux_manager(base_env);
        assert!(!non_exec_manager.detect_cli().managed);
        assert_eq!(
            non_exec_manager.skill_plan("agents", "global", None).status,
            "cli_missing"
        );
        let non_exec_status = non_exec_manager
            .skill_status("claude-code", "global", None)
            .unwrap();
        assert!(!non_exec_status.cli_compatible);
        assert!(!non_exec_status.can_update);
        assert_eq!(
            non_exec_manager
                .skill_update("claude-code", "global", None, false)
                .status,
            "blocked"
        );
    }

    #[test]
    fn user_path_cli_still_takes_precedence_over_managed_cli() {
        let profile = common::Profile::new();
        write_managed_cli(&profile, "0.4.0");
        let path_dir = profile.root.join("user-bin");
        fs::create_dir_all(&path_dir).unwrap();
        let path_cli = path_dir.join(CLI_FILE_NAME);
        // Passes --version so the user row is ready, but fails --help so compatibility must fail
        // rather than silently falling back to the compatible managed CLI.
        fs::write(
            &path_cli,
            "#!/bin/sh\nif [ \"$1\" = \"--version\" ]; then echo \"multi-search 0.4.0\"; exit 0; fi\nexit 2\n",
        )
        .unwrap();
        fs::set_permissions(&path_cli, fs::Permissions::from_mode(0o755)).unwrap();

        let mut install_env = profile.environment.clone();
        install_env.app_path.clear();
        install_env.user_path.clear();
        assert_eq!(
            linux_manager(install_env)
                .skill_install("claude-code", "global", None)
                .status,
            "installed"
        );
        let marker = profile
            .root
            .join(".claude/skills/multi-search/.multi-search-install.json");
        let marker_text = fs::read_to_string(&marker).unwrap().replace(
            &format!("\"skill_version\":\"{}\"", multi_search_desktop::skill_version()),
            "\"skill_version\":\"0\"",
        );
        fs::write(&marker, marker_text).unwrap();

        let mut path_env = profile.environment.clone();
        path_env.app_path.clear();
        path_env.user_path = vec![path_dir];
        let manager = linux_manager(path_env);

        let detected = manager.detect_cli();
        assert_eq!(detected.user.status, "ready");
        assert!(detected.managed);
        assert_eq!(detected.execution.status, "ready");

        let plan = manager.skill_plan("agents", "global", None);
        assert_eq!(plan.status, "cli_incompatible", "{}", plan.reason);
        let status = manager
            .skill_status("claude-code", "global", None)
            .unwrap();
        assert!(!status.cli_compatible);
        assert!(!status.can_update);
        let update = manager.skill_update("claude-code", "global", None, false);
        assert_eq!(update.status, "blocked");
    }

    #[test]
    fn managed_cli_still_requires_a_user_path_when_registration_is_available() {
        let profile = common::Profile::new();
        write_managed_cli(&profile, "0.4.0");
        let mut environment = profile.environment.clone();
        environment.app_path.clear();
        environment.user_path.clear();
        let store = Arc::new(MemoryPathStore::new(PathValue::expandable("")));
        let manager = DesktopManager::with_user_path_store(environment.clone(), store);

        let plan = manager.skill_plan("claude-code", "global", None);
        assert_eq!(plan.status, "cli_missing", "{}", plan.reason);

        // Even when an outdated Skill already exists, a readable PATH store must still block
        // status and update until the CLI is reachable on user PATH.
        assert_eq!(
            linux_manager(environment)
                .skill_install("claude-code", "global", None)
                .status,
            "installed"
        );
        let marker = profile
            .root
            .join(".claude/skills/multi-search/.multi-search-install.json");
        let marker_text = fs::read_to_string(&marker).unwrap().replace(
            &format!("\"skill_version\":\"{}\"", multi_search_desktop::skill_version()),
            "\"skill_version\":\"0\"",
        );
        fs::write(&marker, marker_text).unwrap();

        let status = manager
            .skill_status("claude-code", "global", None)
            .unwrap();
        assert_eq!(status.state, multi_search_desktop::InstallState::Outdated);
        assert!(!status.cli_compatible);
        assert!(!status.can_update);
        assert_eq!(
            manager
                .skill_update("claude-code", "global", None, false)
                .status,
            "blocked"
        );
    }
}
