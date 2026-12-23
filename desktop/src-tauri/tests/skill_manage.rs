mod common;
use multi_search_desktop::{skill_version, DesktopManager, RuntimeEnvironment};
use std::{fs, path::PathBuf};

fn manager(profile: &common::Profile) -> DesktopManager {
    DesktopManager::new(profile.environment.clone())
}

fn skill_dir(home: &std::path::Path) -> PathBuf {
    home.join(".claude").join("skills").join("multi-search")
}

fn read(path: &std::path::Path) -> String {
    fs::read_to_string(path).unwrap()
}

/// Installs through the 06 path so the 07 tests start from a real, verified install.
fn install_global(profile: &common::Profile) {
    let result = manager(profile).skill_install("claude-code", "global", None);
    assert_eq!(result.status, "installed", "{}", result.reason);
}

#[test]
fn release_06_marker_without_hashes_remains_managed() {
    let profile = common::Profile::new();
    install_global(&profile);
    let target = skill_dir(&profile.root);
    // Pre-schema marker for the current (five-file) release: no hashes, no
    // marker_schema. It cannot prove the on-disk files were not edited, so it
    // is reported as Outdated rather than Current. It is still managed (not
    // Unknown), so update remains available.
    fs::write(
        target.join(".multi-search-install.json"),
        format!(
            r#"{{"managed_by":"multi-search-desktop","skill":"multi-search","skill_version":"{}","files":["SKILL.md","agents/interface.yaml","references/cli.md","references/executor.md","references/verification.md"]}}"#,
            skill_version()
        ),
    )
    .unwrap();
    assert_eq!(
        manager(&profile)
            .skill_status("claude-code", "global", None)
            .unwrap()
            .state,
        multi_search_desktop::InstallState::Outdated,
        "a pre-schema marker without hashes must not be treated as verified"
    );
    fs::write(target.join("SKILL.md"), "06 local edit").unwrap();
    // Without hashes the local edit cannot be distinguished from the original,
    // so the install is Outdated and updates without a backup.
    let updated = manager(&profile).skill_update("claude-code", "global", None, true);
    assert_eq!(updated.status, "updated", "{}", updated.reason);
    assert!(updated.backup.is_none(), "unverifiable install has no backup baseline");
}

#[test]
fn new_marker_records_explicit_schema_version_and_hashes() {
    let profile = common::Profile::new();
    install_global(&profile);
    let marker: serde_json::Value =
        serde_json::from_str(&read(&skill_dir(&profile.root).join(".multi-search-install.json")))
            .unwrap();
    assert_eq!(marker["marker_schema"], 2, "marker schema must be explicit");
    assert!(marker["hashes"].is_object(), "verified install records hashes");
    assert_eq!(marker["skill_version"], skill_version());
}

#[test]
fn unmodified_install_reports_current_and_update_is_not_needed() {
    let profile = common::Profile::new();
    install_global(&profile);
    let status = manager(&profile).skill_status("claude-code", "global", None).unwrap();
    assert_eq!(status.state, multi_search_desktop::InstallState::Current);
    assert!(status.modified_files.is_empty());
    assert!(status.unknown_entries.is_empty());
    let update = manager(&profile).skill_update("claude-code", "global", None, false);
    assert_eq!(update.status, "blocked");
    assert!(update.reason.contains("已是最新"), "{}", update.reason);
}

#[test]
fn outdated_skill_updates_without_confirmation_when_unmodified() {
    let profile = common::Profile::new();
    install_global(&profile);
    // Simulate an older release: same content, older marker version, unmodified files.
    let marker = skill_dir(&profile.root).join(".multi-search-install.json");
    let text = read(&marker).replace(&format!("\"skill_version\":\"{}\"", skill_version()), "\"skill_version\":\"0\"");
    fs::write(&marker, text).unwrap();
    let status = manager(&profile).skill_status("claude-code", "global", None).unwrap();
    assert_eq!(status.state, multi_search_desktop::InstallState::Outdated);
    let update = manager(&profile).skill_update("claude-code", "global", None, false);
    assert_eq!(update.status, "updated", "{}", update.reason);
    assert!(update.verified);
    assert!(update.backup.is_none());
    // The updated skill still tells Claude to call the CLI.
    let installed = read(&skill_dir(&profile.root).join("SKILL.md"));
    assert!(installed.contains("multi-search CLI"));
    assert!(!installed.contains("MCP"));
    assert_eq!(installed, include_str!("../../../skills/multi-search/SKILL.md"));
    assert_eq!(
        read(&skill_dir(&profile.root).join("references/cli.md")),
        include_str!("../../../skills/multi-search/references/cli.md")
    );
    assert_eq!(
        read(&skill_dir(&profile.root).join("references/verification.md")),
        include_str!("../../../skills/multi-search/references/verification.md")
    );
}

#[test]
fn update_preserves_unknown_files_and_nested_user_content() {
    let profile = common::Profile::new();
    install_global(&profile);
    let target = skill_dir(&profile.root);
    fs::write(target.join("SKILL.md"), "local edit").unwrap();
    fs::write(target.join("notes.bin"), [0, 255, 19]).unwrap();
    fs::create_dir_all(target.join("references/user/nested")).unwrap();
    fs::write(
        target.join("references/user/nested/notes.txt"),
        "keep nested notes",
    )
    .unwrap();
    let update = manager(&profile).skill_update("claude-code", "global", None, true);
    assert_eq!(update.status, "updated", "{}", update.reason);
    assert_eq!(fs::read(target.join("notes.bin")).unwrap(), [0, 255, 19]);
    assert_eq!(
        read(&target.join("references/user/nested/notes.txt")),
        "keep nested notes"
    );
    assert_eq!(
        manager(&profile)
            .skill_status("claude-code", "global", None)
            .unwrap()
            .state,
        multi_search_desktop::InstallState::Current
    );
}

#[test]
fn local_modification_requires_confirmation_and_is_backed_up_before_overwrite() {
    let profile = common::Profile::new();
    install_global(&profile);
    let target = skill_dir(&profile.root);
    fs::write(target.join("SKILL.md"), "my local customization").unwrap();

    let status = manager(&profile).skill_status("claude-code", "global", None).unwrap();
    assert_eq!(status.state, multi_search_desktop::InstallState::Modified);
    assert_eq!(status.modified_files, vec!["SKILL.md".to_string()]);

    // Without confirmation nothing is overwritten.
    let blocked = manager(&profile).skill_update("claude-code", "global", None, false);
    assert_eq!(blocked.status, "blocked");
    assert!(
        blocked.reason.contains("需要确认"),
        "{}",
        blocked.reason
    );
    assert_eq!(read(&target.join("SKILL.md")), "my local customization");

    // With confirmation: the edit is backed up, then replaced by the release.
    let update = manager(&profile).skill_update("claude-code", "global", None, true);
    assert_eq!(update.status, "updated", "{}", update.reason);
    let backup = PathBuf::from(update.backup.expect("backup path"));
    assert_eq!(read(&backup.join("SKILL.md")), "my local customization");
    assert_eq!(
        backup.parent(),
        Some(profile.root.join(".claude").as_path()),
        "backup must not be discoverable as an installed skill"
    );
    // Release files are stored with CRLF; compare the normalized header so the check is line-ending neutral.
    let restored = read(&target.join("SKILL.md")).replace("\r\n", "\n");
    assert!(
        restored.starts_with("---\nname: multi-search\n"),
        "{restored:.60}"
    );
    assert_ne!(read(&target.join("SKILL.md")), "my local customization");
}

#[test]
fn status_exposes_target_release_requirements_and_blocks_incompatible_update() {
    let profile = common::Profile::new();
    install_global(&profile);
    let target = skill_dir(&profile.root);
    fs::write(target.join("SKILL.md"), "edited").unwrap();
    let mut environment = profile.environment.clone();
    environment
        .variables
        .insert("FIXTURE_HELP".into(), "stale".into());
    let status = serde_json::to_value(
        DesktopManager::new(environment)
            .skill_status("claude-code", "global", None)
            .unwrap(),
    )
    .unwrap();
    assert_eq!(status["can_update"], false);
    assert_eq!(status["cli_compatible"], false);
    assert!(status["cli_requirements"]
        .as_str()
        .unwrap()
        .contains("--expand"));
    assert!(status["compatibility_reason"]
        .as_str()
        .unwrap()
        .contains("--expand"));
}

#[cfg(windows)]
#[test]
fn filesystem_update_failure_keeps_old_skill_and_retry_succeeds() {
    use std::os::windows::fs::OpenOptionsExt;
    let profile = common::Profile::new();
    install_global(&profile);
    let target = skill_dir(&profile.root);
    let marker = target.join(".multi-search-install.json");
    fs::write(
        &marker,
        read(&marker).replace(&format!("\"skill_version\":\"{}\"", skill_version()), "\"skill_version\":\"0\""),
    )
    .unwrap();
    let before = read(&target.join("SKILL.md"));
    let locked = fs::OpenOptions::new()
        .read(true)
        .share_mode(1)
        .open(target.join("SKILL.md"))
        .unwrap();
    let failed = manager(&profile).skill_update("claude-code", "global", None, false);
    assert_eq!(failed.status, "failed");
    assert!(!failed.verified);
    assert_eq!(read(&target.join("SKILL.md")), before);
    assert_eq!(
        manager(&profile)
            .skill_status("claude-code", "global", None)
            .unwrap()
            .installed_version
            .as_deref(),
        Some("0")
    );
    drop(locked);
    assert_eq!(
        manager(&profile).skill_update("claude-code", "global", None, false).status,
        "updated"
    );
}

#[test]
fn failed_update_keeps_the_old_usable_skill() {
    let profile = common::Profile::new();
    install_global(&profile);
    let target = skill_dir(&profile.root);
    let marker = target.join(".multi-search-install.json");
    let text = read(&marker).replace(&format!("\"skill_version\":\"{}\"", skill_version()), "\"skill_version\":\"0\"");
    fs::write(&marker, text).unwrap();
    // Make the CLI incompatible so the update is refused before any write happens.
    let mut environment: RuntimeEnvironment = profile.environment.clone();
    environment
        .variables
        .insert("FIXTURE_HELP".into(), "stale".into());
    let blocked = DesktopManager::new(environment).skill_update("claude-code", "global", None, false);
    assert_eq!(blocked.status, "blocked");
    assert!(blocked.reason.contains("--expand"), "{}", blocked.reason);
    // Old skill is still in place and still usable.
    assert!(read(&target.join("SKILL.md")).contains("multi-search CLI"));
    let leftovers: Vec<_> = fs::read_dir(profile.root.join(".claude/skills"))
        .unwrap()
        .map(|e| e.unwrap().file_name().to_string_lossy().into_owned())
        .collect();
    assert_eq!(leftovers, vec!["multi-search".to_string()]);
}

#[test]
fn retry_after_failed_update_does_not_misreport_completion() {
    let profile = common::Profile::new();
    install_global(&profile);
    let target = skill_dir(&profile.root);
    let marker = target.join(".multi-search-install.json");
    let text = read(&marker).replace(&format!("\"skill_version\":\"{}\"", skill_version()), "\"skill_version\":\"0\"");
    fs::write(&marker, text).unwrap();
    let mut environment: RuntimeEnvironment = profile.environment.clone();
    environment
        .variables
        .insert("FIXTURE_HELP".into(), "stale".into());
    let first = DesktopManager::new(environment).skill_update("claude-code", "global", None, false);
    assert_ne!(first.status, "updated");
    // Retry with the compatible CLI: it succeeds for real, not from the earlier attempt.
    let second = manager(&profile).skill_update("claude-code", "global", None, false);
    assert_eq!(second.status, "updated", "{}", second.reason);
    assert!(second.verified);
}

#[test]
fn unknown_folder_is_never_updated_or_removed() {
    let profile = common::Profile::new();
    let target = skill_dir(&profile.root);
    fs::create_dir_all(&target).unwrap();
    fs::write(target.join("SKILL.md"), "hand written, no marker").unwrap();
    let status = manager(&profile).skill_status("claude-code", "global", None).unwrap();
    assert_eq!(status.state, multi_search_desktop::InstallState::Unknown);
    let update = manager(&profile).skill_update("claude-code", "global", None, true);
    assert_eq!(update.status, "blocked");
    let remove = manager(&profile).skill_remove("claude-code", "global", None, true);
    assert_eq!(remove.status, "blocked");
    assert_eq!(read(&target.join("SKILL.md")), "hand written, no marker");
}

#[test]
fn removal_requires_confirmation_and_deletes_only_tool_owned_files() {
    let profile = common::Profile::new();
    install_global(&profile);
    let target = skill_dir(&profile.root);
    // The user added their own file and a sibling skill; both must survive.
    fs::write(target.join("notes.md"), "my notes").unwrap();
    fs::create_dir_all(profile.root.join(".claude/skills/other")).unwrap();
    fs::write(profile.root.join(".claude/skills/other/SKILL.md"), "other").unwrap();

    let plan = manager(&profile).skill_remove_plan("claude-code", "global", None).unwrap();
    assert!(plan.will_delete.contains(&"SKILL.md".to_string()));
    assert!(plan.will_keep.contains(&"notes.md".to_string()));
    assert!(!plan.will_delete.iter().any(|n| n == "notes.md"));

    let unconfirmed = manager(&profile).skill_remove("claude-code", "global", None, false);
    assert_eq!(unconfirmed.status, "blocked");
    assert!(
        target.join("SKILL.md").is_file(),
        "nothing deleted without confirmation"
    );

    let removed = manager(&profile).skill_remove("claude-code", "global", None, true);
    assert_eq!(removed.status, "removed", "{}", removed.reason);
    assert!(!target.join("SKILL.md").exists());
    assert!(!target.join(".multi-search-install.json").exists());
    assert_eq!(read(&target.join("notes.md")), "my notes", "user file kept");
    assert_eq!(
        read(&profile.root.join(".claude/skills/other/SKILL.md")),
        "other",
        "other skill kept"
    );
    assert!(
        profile.root.join(".claude/skills").is_dir(),
        "skills folder never deleted"
    );
    // The user file keeps the skill folder alive; it is no longer ours, so it
    // is reported as Unknown rather than Absent, and nothing else was deleted.
    assert_eq!(
        manager(&profile).skill_status("claude-code", "global", None).unwrap().state,
        multi_search_desktop::InstallState::Unknown
    );
}

#[test]
fn complete_removal_clears_managed_subfolders_and_reports_absent() {
    // Managed files live in agents/ and references/ too. If those folders are
    // left behind, the skill folder survives and the status flips to Unknown,
    // so a finished removal looks half-done.
    let profile = common::Profile::new();
    install_global(&profile);
    let target = skill_dir(&profile.root);
    assert!(target.join("agents/interface.yaml").is_file());
    let removed = manager(&profile).skill_remove("claude-code", "global", None, true);
    assert_eq!(removed.status, "removed", "{}", removed.reason);
    assert!(!target.join("agents").exists(), "empty agents/ is gone too");
    assert!(!target.exists(), "the skill folder itself is gone");
    assert!(profile.root.join(".claude/skills").is_dir());
    assert_eq!(
        manager(&profile).skill_status("claude-code", "global", None).unwrap().state,
        multi_search_desktop::InstallState::Absent
    );
}

/// The UI reads these exact JSON keys; a rename on either side would silently break the panel.
#[test]
fn outcomes_serialize_the_field_names_the_ui_reads() {
    let profile = common::Profile::new();
    let manager = manager(&profile);
    let status = serde_json::to_value(manager.skill_status("claude-code", "global", None).unwrap()).unwrap();
    for key in [
        "state",
        "installed_version",
        "release_version",
        "modified_files",
        "unknown_entries",
        "reason",
        "target",
    ] {
        assert!(
            status.get(key).is_some(),
            "status is missing {key}: {status}"
        );
    }
    let update = serde_json::to_value(manager.skill_update("claude-code", "global", None, false)).unwrap();
    for key in ["status", "reason", "backup", "verified"] {
        assert!(
            update.get(key).is_some(),
            "update outcome is missing {key}: {update}"
        );
    }
    let plan = serde_json::to_value(manager.skill_remove_plan("claude-code", "global", None).unwrap()).unwrap();
    for key in ["will_delete", "will_keep", "can_remove", "reason"] {
        assert!(
            plan.get(key).is_some(),
            "remove plan is missing {key}: {plan}"
        );
    }
    let removed = serde_json::to_value(manager.skill_remove("claude-code", "global", None, false)).unwrap();
    for key in ["status", "deleted", "kept", "reason"] {
        assert!(
            removed.get(key).is_some(),
            "remove outcome is missing {key}: {removed}"
        );
    }
}

#[test]
fn managed_path_replaced_with_user_folder_is_preserved() {
    let profile = common::Profile::new();
    install_global(&profile);
    let target = skill_dir(&profile.root);
    fs::remove_file(target.join("SKILL.md")).unwrap();
    fs::create_dir(target.join("SKILL.md")).unwrap();
    fs::write(target.join("SKILL.md/user.txt"), "user folder").unwrap();
    assert!(
        !manager(&profile)
            .skill_remove_plan("claude-code", "global", None)
            .unwrap()
            .can_remove
    );
    assert_eq!(
        manager(&profile).skill_remove("claude-code", "global", None, true).status,
        "blocked"
    );
    assert_eq!(read(&target.join("SKILL.md/user.txt")), "user folder");
    assert!(target.join(".multi-search-install.json").is_file());
}

#[cfg(windows)]
#[test]
fn linked_references_never_modify_external_files() {
    let profile = common::Profile::new();
    install_global(&profile);
    let target = skill_dir(&profile.root);
    let outside = profile.root.join("outside");
    fs::rename(target.join("references"), &outside).unwrap();
    let link = target.join("references");
    let result = std::process::Command::new("cmd.exe")
        .args(["/C", "mklink", "/J"])
        .arg(&link)
        .arg(&outside)
        .output()
        .unwrap();
    assert!(
        result.status.success(),
        "{}",
        String::from_utf8_lossy(&result.stderr)
    );
    let plan = manager(&profile).skill_remove_plan("claude-code", "global", None).unwrap();
    let outcome = manager(&profile).skill_remove("claude-code", "global", None, true);
    // Remove our junction explicitly before the disposable profile cleanup.
    if fs::symlink_metadata(&link).is_ok() {
        fs::remove_dir(&link).unwrap();
    }
    assert!(!plan.can_remove);
    assert_eq!(outcome.status, "blocked");
    assert!(outside.join("cli.md").is_file());
    assert!(target.join("SKILL.md").is_file());
}

#[test]
fn missing_managed_file_can_be_repaired_after_confirmation() {
    let profile = common::Profile::new();
    install_global(&profile);
    let target = skill_dir(&profile.root);
    fs::remove_file(target.join("references/cli.md")).unwrap();
    assert_eq!(
        manager(&profile).skill_update("claude-code", "global", None, false).status,
        "blocked"
    );
    let repaired = manager(&profile).skill_update("claude-code", "global", None, true);
    assert_eq!(repaired.status, "updated", "{}", repaired.reason);
    assert!(target.join("references/cli.md").is_file());
}

#[cfg(windows)]
#[test]
fn partial_removal_keeps_ownership_for_retry() {
    use std::os::windows::fs::OpenOptionsExt;
    let profile = common::Profile::new();
    install_global(&profile);
    let target = skill_dir(&profile.root);
    let locked = fs::OpenOptions::new()
        .read(true)
        .share_mode(1)
        .open(target.join("references/cli.md"))
        .unwrap();
    let failed = manager(&profile).skill_remove("claude-code", "global", None, true);
    assert_eq!(failed.status, "failed");
    assert!(
        target.join(".multi-search-install.json").is_file(),
        "ownership must remain for retry"
    );
    drop(locked);
    assert_eq!(
        manager(&profile).skill_remove("claude-code", "global", None, true).status,
        "removed"
    );
    assert_eq!(
        manager(&profile)
            .skill_status("claude-code", "global", None)
            .unwrap()
            .state,
        multi_search_desktop::InstallState::Absent
    );
}

#[test]
fn incomplete_ownership_marker_never_authorizes_delete_or_update() {
    let profile = common::Profile::new();
    install_global(&profile);
    let target = skill_dir(&profile.root);
    let marker_path = target.join(".multi-search-install.json");
    let mut marker: serde_json::Value = serde_json::from_str(&read(&marker_path)).unwrap();
    marker["files"] = serde_json::json!(["references/cli.md", "../other/SKILL.md"]);
    fs::write(&marker_path, marker.to_string()).unwrap();
    assert!(
        !manager(&profile)
            .skill_remove_plan("claude-code", "global", None)
            .unwrap()
            .can_remove
    );
    assert_eq!(
        manager(&profile).skill_remove("claude-code", "global", None, true).status,
        "blocked"
    );
    assert_eq!(
        manager(&profile).skill_update("claude-code", "global", None, true).status,
        "blocked"
    );
    assert!(target.join("SKILL.md").is_file());
    assert!(marker_path.is_file());
}

#[test]
fn removal_reports_absent_state_without_deleting_anything() {
    let profile = common::Profile::new();
    let plan = manager(&profile).skill_remove_plan("claude-code", "global", None).unwrap();
    assert_eq!(plan.status, "nothing_to_remove");
    assert!(!plan.can_remove);
    let outcome = manager(&profile).skill_remove("claude-code", "global", None, true);
    assert_eq!(outcome.status, "blocked");
}

fn mark_outdated(target: &std::path::Path) {
    let marker = target.join(".multi-search-install.json");
    let text = read(&marker).replace(
        &format!("\"skill_version\":\"{}\"", skill_version()),
        "\"skill_version\":\"0\"",
    );
    fs::write(&marker, text).unwrap();
}

fn assert_no_update_leftovers(home: &std::path::Path) {
    let entries: Vec<String> = fs::read_dir(home.join(".claude"))
        .unwrap()
        .map(|e| e.unwrap().file_name().to_string_lossy().into_owned())
        .collect();
    assert!(
        !entries.iter().any(|name| {
            name.starts_with(".multi-search-update-") || name.starts_with(".multi-search-old-")
        }),
        "unexpected update leftovers in .claude: {entries:?}"
    );
}

#[cfg(unix)]
struct RestoreMode {
    path: PathBuf,
    mode: u32,
}

#[cfg(unix)]
impl Drop for RestoreMode {
    fn drop(&mut self) {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&self.path, fs::Permissions::from_mode(self.mode));
    }
}

#[test]
fn outdated_update_preserves_agents_custom_files_and_nested_dirs() {
    let profile = common::Profile::new();
    install_global(&profile);
    let target = skill_dir(&profile.root);
    mark_outdated(&target);

    fs::write(target.join("agents/custom.yaml"), "agent: custom\n").unwrap();
    fs::write(target.join("agents/custom.bin"), [0u8, 127, 255]).unwrap();
    fs::create_dir_all(target.join("agents/team/nested")).unwrap();
    fs::write(
        target.join("agents/team/nested/prompt.md"),
        "nested agent prompt",
    )
    .unwrap();
    fs::create_dir_all(target.join("agents/empty-dir")).unwrap();
    fs::write(target.join("references/custom.md"), "custom ref").unwrap();
    fs::write(target.join("top-notes.txt"), "top level note").unwrap();

    let expected_unknown = vec![
        "agents/custom.bin".to_string(),
        "agents/custom.yaml".to_string(),
        "agents/empty-dir".to_string(),
        "agents/team".to_string(),
        "references/custom.md".to_string(),
        "top-notes.txt".to_string(),
    ];
    let before = manager(&profile)
        .skill_status("claude-code", "global", None)
        .unwrap();
    assert_eq!(before.state, multi_search_desktop::InstallState::Outdated);
    assert!(before.modified_files.is_empty());
    assert_eq!(before.unknown_entries, expected_unknown);

    let update = manager(&profile).skill_update("claude-code", "global", None, false);
    assert_eq!(update.status, "updated", "{}", update.reason);
    assert!(update.verified);
    assert!(update.backup.is_none());
    assert_no_update_leftovers(&profile.root);

    assert_eq!(
        read(&target.join("agents/interface.yaml")),
        include_str!("../../../skills/multi-search/agents/interface.yaml")
    );
    assert_eq!(read(&target.join("agents/custom.yaml")), "agent: custom\n");
    assert_eq!(
        fs::read(target.join("agents/custom.bin")).unwrap(),
        vec![0u8, 127, 255]
    );
    assert_eq!(
        read(&target.join("agents/team/nested/prompt.md")),
        "nested agent prompt"
    );
    assert!(target.join("agents/empty-dir").is_dir());
    assert_eq!(read(&target.join("references/custom.md")), "custom ref");
    assert_eq!(read(&target.join("top-notes.txt")), "top level note");

    let after = manager(&profile)
        .skill_status("claude-code", "global", None)
        .unwrap();
    assert_eq!(after.state, multi_search_desktop::InstallState::Current);
    assert_eq!(after.unknown_entries, expected_unknown);
}

#[test]
fn confirmed_overwrite_update_preserves_agents_user_files_and_backs_up_managed_edit() {
    let profile = common::Profile::new();
    install_global(&profile);
    let target = skill_dir(&profile.root);

    fs::write(target.join("agents/interface.yaml"), "edited interface").unwrap();
    fs::write(target.join("agents/custom.yaml"), "keep custom").unwrap();
    fs::create_dir_all(target.join("agents/user/nested")).unwrap();
    fs::write(
        target.join("agents/user/nested/rule.md"),
        "keep nested agent rule",
    )
    .unwrap();
    fs::create_dir_all(target.join("references/user/nested")).unwrap();
    fs::write(
        target.join("references/user/nested/ref.md"),
        "keep nested ref",
    )
    .unwrap();
    fs::write(target.join("notes.txt"), "keep top").unwrap();

    let expected_unknown = vec![
        "agents/custom.yaml".to_string(),
        "agents/user".to_string(),
        "notes.txt".to_string(),
        "references/user".to_string(),
    ];
    let status = manager(&profile)
        .skill_status("claude-code", "global", None)
        .unwrap();
    assert_eq!(status.state, multi_search_desktop::InstallState::Modified);
    assert_eq!(
        status.modified_files,
        vec!["agents/interface.yaml".to_string()]
    );
    assert_eq!(status.unknown_entries, expected_unknown);

    let blocked = manager(&profile).skill_update("claude-code", "global", None, false);
    assert_eq!(blocked.status, "blocked");
    assert!(blocked.reason.contains("需要确认"), "{}", blocked.reason);
    assert_eq!(read(&target.join("agents/interface.yaml")), "edited interface");
    assert_eq!(read(&target.join("agents/custom.yaml")), "keep custom");

    let updated = manager(&profile).skill_update("claude-code", "global", None, true);
    assert_eq!(updated.status, "updated", "{}", updated.reason);
    assert!(updated.verified);
    let backup = PathBuf::from(updated.backup.expect("backup path"));
    assert_eq!(
        read(&backup.join("agents/interface.yaml")),
        "edited interface"
    );
    assert_eq!(
        read(&target.join("agents/interface.yaml")),
        include_str!("../../../skills/multi-search/agents/interface.yaml")
    );
    assert_eq!(read(&target.join("agents/custom.yaml")), "keep custom");
    assert_eq!(
        read(&target.join("agents/user/nested/rule.md")),
        "keep nested agent rule"
    );
    assert_eq!(
        read(&target.join("references/user/nested/ref.md")),
        "keep nested ref"
    );
    assert_eq!(read(&target.join("notes.txt")), "keep top");
    assert_no_update_leftovers(&profile.root);

    let after = manager(&profile)
        .skill_status("claude-code", "global", None)
        .unwrap();
    assert_eq!(after.state, multi_search_desktop::InstallState::Current);
    assert!(after.modified_files.is_empty());
    assert_eq!(after.unknown_entries, expected_unknown);
}

#[test]
fn remove_plan_and_removal_keep_agents_custom_files_and_nested_dirs() {
    let profile = common::Profile::new();
    install_global(&profile);
    let target = skill_dir(&profile.root);

    fs::write(target.join("agents/custom.yaml"), "keep on remove").unwrap();
    fs::create_dir_all(target.join("agents/nested/deep")).unwrap();
    fs::write(
        target.join("agents/nested/deep/note.md"),
        "keep nested on remove",
    )
    .unwrap();

    let expected_keep = vec![
        "agents/custom.yaml".to_string(),
        "agents/nested".to_string(),
    ];
    let plan = manager(&profile)
        .skill_remove_plan("claude-code", "global", None)
        .unwrap();
    assert_eq!(plan.status, "ready");
    assert!(plan.can_remove);
    assert!(plan.will_delete.contains(&"agents/interface.yaml".to_string()));
    assert_eq!(plan.will_keep, expected_keep);
    assert!(!plan
        .will_delete
        .iter()
        .any(|name| name == "agents/custom.yaml" || name == "agents/nested"));

    let removed = manager(&profile).skill_remove("claude-code", "global", None, true);
    assert_eq!(removed.status, "removed", "{}", removed.reason);
    assert_eq!(removed.kept, expected_keep);
    assert!(!target.join("SKILL.md").exists());
    assert!(!target.join("agents/interface.yaml").exists());
    assert!(!target.join(".multi-search-install.json").exists());
    assert!(
        !target.join("references").exists(),
        "empty references/ folder should still be removed"
    );
    assert_eq!(
        read(&target.join("agents/custom.yaml")),
        "keep on remove"
    );
    assert_eq!(
        read(&target.join("agents/nested/deep/note.md")),
        "keep nested on remove"
    );

    let status = manager(&profile)
        .skill_status("claude-code", "global", None)
        .unwrap();
    assert_eq!(status.state, multi_search_desktop::InstallState::Unknown);
    assert_eq!(status.unknown_entries, expected_keep);
}

#[cfg(unix)]
#[test]
fn update_aborts_and_preserves_old_dir_when_agents_contains_symlink() {
    let profile = common::Profile::new();
    install_global(&profile);
    let target = skill_dir(&profile.root);
    mark_outdated(&target);

    let outside = profile.root.join("outside.txt");
    fs::write(&outside, "external data").unwrap();
    fs::write(target.join("agents/custom.yaml"), "precious user file").unwrap();
    let direct_link = target.join("agents/link.yaml");
    std::os::unix::fs::symlink(&outside, &direct_link).unwrap();

    let failed = manager(&profile).skill_update("claude-code", "global", None, false);
    assert_eq!(failed.status, "failed");
    assert!(!failed.verified);
    assert!(failed.reason.contains("符号链接"), "{}", failed.reason);
    assert_eq!(
        read(&target.join("agents/custom.yaml")),
        "precious user file"
    );
    assert!(fs::symlink_metadata(&direct_link)
        .unwrap()
        .file_type()
        .is_symlink());
    assert_eq!(read(&outside), "external data");
    assert_no_update_leftovers(&profile.root);
    assert_eq!(
        manager(&profile)
            .skill_status("claude-code", "global", None)
            .unwrap()
            .installed_version
            .as_deref(),
        Some("0")
    );

    // A symlink nested inside a user subfolder under agents/ must also abort safely.
    fs::remove_file(&direct_link).unwrap();
    fs::create_dir_all(target.join("agents/nested")).unwrap();
    let nested_link = target.join("agents/nested/link.yaml");
    std::os::unix::fs::symlink(&outside, &nested_link).unwrap();

    let nested_failed = manager(&profile).skill_update("claude-code", "global", None, false);
    assert_eq!(nested_failed.status, "failed");
    assert!(!nested_failed.verified);
    assert!(
        nested_failed.reason.contains("符号链接"),
        "{}",
        nested_failed.reason
    );
    assert_eq!(
        read(&target.join("agents/custom.yaml")),
        "precious user file"
    );
    assert!(fs::symlink_metadata(&nested_link)
        .unwrap()
        .file_type()
        .is_symlink());
    assert_no_update_leftovers(&profile.root);
    assert_eq!(
        manager(&profile)
            .skill_status("claude-code", "global", None)
            .unwrap()
            .installed_version
            .as_deref(),
        Some("0")
    );
}

#[cfg(unix)]
#[test]
fn linked_agents_dir_is_blocked_without_modifying_external_files() {
    let profile = common::Profile::new();
    install_global(&profile);
    let target = skill_dir(&profile.root);
    mark_outdated(&target);

    let outside = profile.root.join("outside-agents");
    fs::rename(target.join("agents"), &outside).unwrap();
    fs::write(outside.join("custom.yaml"), "external custom").unwrap();
    std::os::unix::fs::symlink(&outside, target.join("agents")).unwrap();

    let status = manager(&profile)
        .skill_status("claude-code", "global", None)
        .unwrap();
    assert_eq!(status.state, multi_search_desktop::InstallState::Unknown);
    assert!(!status.can_update);

    let update = manager(&profile).skill_update("claude-code", "global", None, true);
    assert_eq!(update.status, "blocked");
    assert!(!update.verified);

    let plan = manager(&profile)
        .skill_remove_plan("claude-code", "global", None)
        .unwrap();
    assert!(!plan.can_remove);
    let remove = manager(&profile).skill_remove("claude-code", "global", None, true);
    assert_eq!(remove.status, "blocked");

    assert_eq!(read(&outside.join("custom.yaml")), "external custom");
    assert!(outside.join("interface.yaml").is_file());
    assert!(target.join("SKILL.md").is_file());
}

#[cfg(unix)]
#[test]
fn unreadable_agents_dir_blocks_update_and_preserves_old_dir() {
    use std::os::unix::fs::PermissionsExt;
    let profile = common::Profile::new();
    install_global(&profile);
    let target = skill_dir(&profile.root);
    mark_outdated(&target);

    let agents_dir = target.join("agents");
    fs::write(agents_dir.join("custom.yaml"), "must survive").unwrap();
    // Non-readable (write+execute): safe_managed_paths can stat agents/interface.yaml,
    // unprivileged unknown_entries cannot list agents/, and read-privileged processes
    // without write override can still clean up the swapped old directory.
    fs::set_permissions(&agents_dir, fs::Permissions::from_mode(0o311)).unwrap();
    let guard = RestoreMode {
        path: agents_dir.clone(),
        mode: 0o755,
    };

    let dir_restricted = match fs::read_dir(&agents_dir)
        .and_then(|entries| entries.collect::<std::io::Result<Vec<_>>>())
    {
        Err(error) if error.kind() == std::io::ErrorKind::PermissionDenied => true,
        Ok(_) => false,
        Err(error) => panic!("unexpected error probing unreadable agents dir: {error}"),
    };

    if dir_restricted {
        let status = manager(&profile)
            .skill_status("claude-code", "global", None)
            .unwrap();
        assert_eq!(status.state, multi_search_desktop::InstallState::Unknown);
        assert!(
            status.reason.contains("无法清点目录内容"),
            "{}",
            status.reason
        );

        let blocked = manager(&profile).skill_update("claude-code", "global", None, true);
        assert_eq!(blocked.status, "blocked");
        assert!(!blocked.verified);
        assert!(
            blocked.reason.contains("无法清点目录内容"),
            "{}",
            blocked.reason
        );
        assert_no_update_leftovers(&profile.root);

        drop(guard);
        assert_eq!(read(&agents_dir.join("custom.yaml")), "must survive");
        assert_eq!(
            manager(&profile)
                .skill_status("claude-code", "global", None)
                .unwrap()
                .installed_version
                .as_deref(),
            Some("0")
        );
    } else {
        // Privileged processes (e.g. root / CAP_DAC_READ_SEARCH) bypass mode 0o311;
        // verify status and update match the actual readable behavior.
        let status = manager(&profile)
            .skill_status("claude-code", "global", None)
            .unwrap();
        assert_eq!(status.state, multi_search_desktop::InstallState::Outdated);
        assert_eq!(
            status.unknown_entries,
            vec!["agents/custom.yaml".to_string()]
        );

        let updated = manager(&profile).skill_update("claude-code", "global", None, true);
        assert_eq!(updated.status, "updated", "{}", updated.reason);
        assert!(updated.verified);
        assert_no_update_leftovers(&profile.root);

        drop(guard);
        assert_eq!(read(&agents_dir.join("custom.yaml")), "must survive");
        let after = manager(&profile)
            .skill_status("claude-code", "global", None)
            .unwrap();
        assert_eq!(after.state, multi_search_desktop::InstallState::Current);
        assert_eq!(after.installed_version, Some(skill_version()));
        assert_eq!(
            after.unknown_entries,
            vec!["agents/custom.yaml".to_string()]
        );
    }
}

#[cfg(unix)]
#[test]
fn unreadable_user_file_in_agents_aborts_update_and_preserves_old_dir() {
    use std::os::unix::fs::PermissionsExt;
    let profile = common::Profile::new();
    install_global(&profile);
    let target = skill_dir(&profile.root);
    mark_outdated(&target);

    fs::write(target.join("agents/custom.yaml"), "keep sibling").unwrap();
    let secret = target.join("agents/secret.yaml");
    fs::write(&secret, "do not lose me").unwrap();
    fs::set_permissions(&secret, fs::Permissions::from_mode(0o000)).unwrap();
    let guard = RestoreMode {
        path: secret.clone(),
        mode: 0o644,
    };

    let file_restricted = match fs::read(&secret) {
        Err(error) if error.kind() == std::io::ErrorKind::PermissionDenied => true,
        Ok(_) => false,
        Err(error) => panic!("unexpected error probing unreadable user file: {error}"),
    };

    if file_restricted {
        let failed = manager(&profile).skill_update("claude-code", "global", None, false);
        assert_eq!(failed.status, "failed");
        assert!(!failed.verified);
        assert!(
            failed.reason.contains("无法保留用户文件"),
            "{}",
            failed.reason
        );
        assert_no_update_leftovers(&profile.root);

        drop(guard);
        assert_eq!(read(&secret), "do not lose me");
        assert_eq!(read(&target.join("agents/custom.yaml")), "keep sibling");
        assert_eq!(
            manager(&profile)
                .skill_status("claude-code", "global", None)
                .unwrap()
                .installed_version
                .as_deref(),
            Some("0")
        );
    } else {
        // Privileged processes (e.g. root / CAP_DAC_READ_SEARCH) bypass mode 0o000;
        // verify update succeeds while preserving both user files.
        let updated = manager(&profile).skill_update("claude-code", "global", None, false);
        assert_eq!(updated.status, "updated", "{}", updated.reason);
        assert!(updated.verified);
        assert_no_update_leftovers(&profile.root);

        drop(guard);
        assert_eq!(read(&secret), "do not lose me");
        assert_eq!(read(&target.join("agents/custom.yaml")), "keep sibling");
        let after = manager(&profile)
            .skill_status("claude-code", "global", None)
            .unwrap();
        assert_eq!(after.state, multi_search_desktop::InstallState::Current);
        assert_eq!(after.installed_version, Some(skill_version()));
        assert_eq!(
            after.unknown_entries,
            vec![
                "agents/custom.yaml".to_string(),
                "agents/secret.yaml".to_string(),
            ]
        );
    }
}

#[cfg(windows)]
#[test]
fn linked_agents_junction_never_modifies_external_files() {
    let profile = common::Profile::new();
    install_global(&profile);
    let target = skill_dir(&profile.root);
    mark_outdated(&target);
    let outside = profile.root.join("outside-agents");
    fs::rename(target.join("agents"), &outside).unwrap();
    fs::write(outside.join("custom.yaml"), "external custom").unwrap();
    let link = target.join("agents");
    let result = std::process::Command::new("cmd.exe")
        .args(["/C", "mklink", "/J"])
        .arg(&link)
        .arg(&outside)
        .output()
        .unwrap();
    assert!(
        result.status.success(),
        "{}",
        String::from_utf8_lossy(&result.stderr)
    );
    let update = manager(&profile).skill_update("claude-code", "global", None, true);
    let plan = manager(&profile)
        .skill_remove_plan("claude-code", "global", None)
        .unwrap();
    let outcome = manager(&profile).skill_remove("claude-code", "global", None, true);
    if fs::symlink_metadata(&link).is_ok() {
        fs::remove_dir(&link).unwrap();
    }
    assert_eq!(update.status, "blocked");
    assert!(!plan.can_remove);
    assert_eq!(outcome.status, "blocked");
    assert_eq!(read(&outside.join("custom.yaml")), "external custom");
    assert!(outside.join("interface.yaml").is_file());
    assert!(target.join("SKILL.md").is_file());
}

#[test]
fn missing_or_unmanaged_cli_blocks_plan_status_and_update_consistently() {
    use multi_search_desktop::user_path::UnsupportedPathStore;
    use std::sync::Arc;

    let profile = common::Profile::new();
    install_global(&profile);
    let target = skill_dir(&profile.root);
    mark_outdated(&target);

    // Only an unmanaged app_path CLI exists; user_path is empty and user-PATH registration is
    // unavailable. None of plan, status, or update may accept an unmanaged execution fallback.
    let mut unmanaged_env = profile.environment.clone();
    unmanaged_env.user_path.clear();
    let unmanaged_manager = DesktopManager::with_user_path_store(
        unmanaged_env,
        Arc::new(UnsupportedPathStore("当前平台不支持用户 PATH 注册".into())),
    );
    let detected = unmanaged_manager.detect_cli();
    assert!(!detected.managed);
    assert_eq!(detected.execution.status, "ready");
    assert_eq!(detected.user.status, "missing");

    assert_eq!(
        unmanaged_manager
            .skill_plan("agents", "global", None)
            .status,
        "cli_missing"
    );
    let status = unmanaged_manager
        .skill_status("claude-code", "global", None)
        .unwrap();
    assert_eq!(status.state, multi_search_desktop::InstallState::Outdated);
    assert!(!status.cli_compatible);
    assert!(!status.can_update);
    assert_eq!(
        unmanaged_manager
            .skill_update("claude-code", "global", None, false)
            .status,
        "blocked"
    );

    // No CLI on either app_path or user_path also blocks all three entrypoints.
    let mut absent_env = profile.environment.clone();
    absent_env.app_path.clear();
    absent_env.user_path.clear();
    let absent_manager = DesktopManager::with_user_path_store(
        absent_env,
        Arc::new(UnsupportedPathStore("当前平台不支持用户 PATH 注册".into())),
    );
    assert_eq!(
        absent_manager.skill_plan("agents", "global", None).status,
        "cli_missing"
    );
    let absent_status = absent_manager
        .skill_status("claude-code", "global", None)
        .unwrap();
    assert!(!absent_status.cli_compatible);
    assert!(!absent_status.can_update);
    assert_eq!(
        absent_manager
            .skill_update("claude-code", "global", None, false)
            .status,
        "blocked"
    );
}
