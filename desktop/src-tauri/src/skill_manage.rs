//! Status, safe update, and safe removal of the CLI-only Skill this tool installed.
//! Only files listed in our marker are ever touched; unknown files and other skills are never deleted.
use crate::skill::{record_target, STAGING_ID};
use crate::skill_common::{self, reload_hint, skill_version, FILES, MARKER};
use crate::windows_util::is_link;
use crate::skill::SkillManager;
use serde::Serialize;
use std::{
    collections::BTreeSet,
    fs,
    path::{Path, PathBuf},
};

/// What is currently at the skill target.
#[derive(Clone, Serialize, PartialEq, Debug)]
#[cfg_attr(feature = "ts", derive(ts_rs::TS))]
#[serde(rename_all = "snake_case")]
#[cfg_attr(feature = "ts", ts(export_to = "types.d.ts"))]
pub enum InstallState {
    /// Nothing at the target.
    Absent,
    /// Our marker is present and every managed file matches the shipped content.
    Current,
    /// Our marker is present but it was written by an older release of this tool.
    Outdated,
    /// Our marker is present, but one or more managed files were edited by the user.
    Modified,
    /// A folder exists at the target but it has no valid marker from this tool.
    Unknown,
}

#[derive(Clone, Serialize, Debug)]
#[cfg_attr(feature = "ts", derive(ts_rs::TS))]
#[cfg_attr(feature = "ts", ts(export_to = "types.d.ts"))]
pub struct SkillStatus {
    pub host: String,
    pub scope: String,
    pub target: Option<String>,
    pub state: InstallState,
    pub installed_version: Option<String>,
    pub release_version: String,
    pub cli_requirements: String,
    pub cli_compatible: bool,
    pub compatibility_reason: String,
    pub can_update: bool,
    /// Shipped files this tool manages (paths relative to the target).
    pub managed_files: Vec<String>,
    /// Managed files whose content differs from the shipped release or the recorded hash.
    pub modified_files: Vec<String>,
    /// Entries in the target that are not managed by this tool; never deleted.
    pub unknown_entries: Vec<String>,
    pub reason: String,
}

#[derive(Clone, Serialize, Debug)]
#[cfg_attr(feature = "ts", derive(ts_rs::TS))]
#[cfg_attr(feature = "ts", ts(export_to = "types.d.ts"))]
pub struct UpdatePlan {
    /// absent | current | unknown | ready | needs_confirmation, or a new value added later; UI must fall back to a raw string.
    pub status: String,
    pub reason: String,
    pub state: InstallState,
    pub backup_required: bool,
    pub modified_files: Vec<String>,
    pub unknown_entries: Vec<String>,
    pub can_update: bool,
}

#[derive(Clone, Serialize, Debug)]
#[cfg_attr(feature = "ts", derive(ts_rs::TS))]
#[cfg_attr(feature = "ts", ts(export_to = "types.d.ts"))]
pub struct RemovePlan {
    /// ready | nothing_to_remove, or a new value added later; UI must fall back to a raw string.
    pub status: String,
    pub reason: String,
    /// Exactly what would be deleted: our marker plus managed files, nothing else.
    pub will_delete: Vec<String>,
    /// Entries kept because we did not create them.
    pub will_keep: Vec<String>,
    pub can_remove: bool,
}

#[derive(Clone, Serialize, Debug)]
#[cfg_attr(feature = "ts", derive(ts_rs::TS))]
#[cfg_attr(feature = "ts", ts(export_to = "types.d.ts"))]
pub struct UpdateOutcome {
    /// updated | blocked | failed, or a new value added later; UI must fall back to a raw string.
    pub status: String,
    pub verified: bool,
    pub backup: Option<String>,
    pub reason: String,
}

#[derive(Clone, Serialize, Debug)]
#[cfg_attr(feature = "ts", derive(ts_rs::TS))]
#[cfg_attr(feature = "ts", ts(export_to = "types.d.ts"))]
pub struct RemoveOutcome {
    /// removed | blocked | failed, or a new value added later; UI must fall back to a raw string.
    pub status: String,
    pub deleted: Vec<String>,
    pub kept: Vec<String>,
    pub reason: String,
}

/// Entries inside the target (including inside any managed parent directory) that we did not place there.
fn unknown_entries(directory: &Path) -> Result<Vec<String>, String> {
    unknown_entries_for(directory, FILES.iter().map(|(name, _)| *name))
}

fn unknown_entries_for<'a>(
    directory: &Path,
    managed_file_list: impl IntoIterator<Item = &'a str>,
) -> Result<Vec<String>, String> {
    let managed_files_vec: Vec<&'a str> = managed_file_list.into_iter().collect();
    let managed_dirs: BTreeSet<String> =
        skill_common::managed_parent_dirs_from(managed_files_vec.iter().copied())
            .into_iter()
            .collect();
    let managed_files: BTreeSet<&'a str> = managed_files_vec
        .into_iter()
        .chain(std::iter::once(MARKER))
        .collect();
    let mut found = Vec::new();
    collect_unknown_entries(directory, "", &managed_dirs, &managed_files, &mut found)?;
    found.sort();
    Ok(found)
}

fn collect_unknown_entries(
    directory: &Path,
    relative_dir: &str,
    managed_dirs: &BTreeSet<String>,
    managed_files: &BTreeSet<&str>,
    found: &mut Vec<String>,
) -> Result<(), String> {
    let current = if relative_dir.is_empty() {
        directory.to_path_buf()
    } else {
        directory.join(relative_dir)
    };
    // A missing managed subfolder can be repaired; any other inventory or link check failure blocks mutation.
    let metadata = match fs::symlink_metadata(&current) {
        Ok(metadata) => metadata,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound && !relative_dir.is_empty() => {
            return Ok(());
        }
        Err(error) => return Err(format!("无法清点目录内容：{error}")),
    };
    if is_link(&metadata) || !metadata.is_dir() {
        return Err("受管路径含符号链接或非普通文件，未做修改。".into());
    }
    let entries: Vec<fs::DirEntry> = fs::read_dir(&current)
        .and_then(|entries| entries.collect())
        .map_err(|e| format!("无法清点目录内容：{e}"))?;
    for entry in entries {
        let file_name = entry
            .file_name()
            .into_string()
            .map_err(|_| "文件名无法安全表示")?;
        let relative = if relative_dir.is_empty() {
            file_name
        } else {
            format!("{relative_dir}/{file_name}")
        };
        if managed_files.contains(relative.as_str()) {
            continue;
        }
        if managed_dirs.contains(&relative) {
            collect_unknown_entries(directory, &relative, managed_dirs, managed_files, found)?;
            continue;
        }
        found.push(relative);
    }
    Ok(())
}

/// Classifies the folder. A file is `modified` when its bytes differ from the hash recorded at install time.
pub(crate) fn classify(
    directory: &Path,
) -> (
    InstallState,
    Option<String>,
    Vec<String>,
    Vec<String>,
    String,
) {
    if fs::symlink_metadata(directory).is_err_and(|e| e.kind() == std::io::ErrorKind::NotFound) {
        return (
            InstallState::Absent,
            None,
            vec![],
            vec![],
            "这里没有安装 Skill。".into(),
        );
    }
    if !skill_common::safe_managed_paths(directory) {
        return (
            InstallState::Unknown,
            None,
            vec![],
            vec![],
            "受管路径含符号链接或非普通文件，未做修改。".into(),
        );
    }
    let unknown = match unknown_entries(directory) {
        Ok(entries) => entries,
        Err(reason) => return (InstallState::Unknown, None, vec![], vec![], reason),
    };
    let Some(marker) = skill_common::read_marker(directory) else {
        return (
            InstallState::Unknown,
            None,
            vec![],
            unknown,
            "该目录已存在，但不是本工具安装的，不会改动。".into(),
        );
    };
    let mut modified = Vec::new();
    let mut marker_unverified = false;
    for (name, _shipped) in FILES {
        // Verified baseline only: the hash recorded at install time. A marker
        // without hashes (pre-schema releases) cannot prove the on-disk bytes
        // are unmodified, so such an install is classified Outdated rather
        // than treating the shipped content as if it had been verified.
        let baseline = marker.hashes.as_ref().and_then(|hashes| hashes.get(name));
        let on_disk = fs::read_to_string(directory.join(name))
            .ok()
            .map(|content| skill_common::sha256_hex(&content));
        match baseline {
            Some(hash) if on_disk.as_deref() == Some(hash.as_str()) => {}
            Some(_) => modified.push(name.to_string()),
            None => marker_unverified = true,
        }
    }
    let state = if !modified.is_empty() {
        InstallState::Modified
    } else if marker_unverified
        || marker.marker_schema != Some(skill_common::MARKER_SCHEMA)
        || marker.skill_version != skill_version()
    {
        InstallState::Outdated
    } else {
        InstallState::Current
    };
    let reason = match state {
        InstallState::Current => "已安装，与本版本一致。".into(),
        InstallState::Outdated if marker_unverified => format!(
            "安装记录没有文件哈希（schema {:?}），无法校验，按旧版本处理。",
            marker.marker_schema
        ),
        InstallState::Outdated => format!(
            "已装版本 {} 与本版本 {} 不同。",
            marker.skill_version,
            skill_version()
        ),
        InstallState::Modified => format!(
            "以下受管文件有本地修改：{}。",
            modified.join(", ")
        ),
        _ => String::new(),
    };
    (state, Some(marker.skill_version), modified, unknown, reason)
}

fn join_target(
    manager: &SkillManager<'_>,
    host: &str,
    scope: &str,
    project: Option<PathBuf>,
) -> Result<PathBuf, String> {
    skill_common::target_directory(&manager.environment, host, scope, project.as_deref())
}

/// Copies every modified managed file into a timestamped backup folder beside the skill, before overwrite.
fn backup_modified(directory: &Path, modified: &[String]) -> Result<Option<PathBuf>, String> {
    if modified.is_empty() {
        return Ok(None);
    }
    let base = directory
        .parent()
        .and_then(Path::parent)
        .ok_or("目标目录无效")?;
    let stamp = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_millis())
        .unwrap_or_default();
    let backup = base.join(format!(
        ".multi-search-backup-{stamp}-{}-{}",
        std::process::id(),
        STAGING_ID.fetch_add(1, std::sync::atomic::Ordering::Relaxed)
    ));
    fs::create_dir(&backup).map_err(|e| format!("无法创建备份目录：{e}"))?;
    for name in modified {
        let source = directory.join(name);
        if fs::symlink_metadata(&source).is_err_and(|e| e.kind() == std::io::ErrorKind::NotFound) {
            continue; // A locally deleted file has no bytes to back up.
        }
        let destination = backup.join(name);
        if let Some(parent) = destination.parent() {
            fs::create_dir_all(parent).map_err(|e| format!("无法创建备份目录：{e}"))?;
        }
        fs::copy(&source, &destination).map_err(|e| format!("无法备份 {name}：{e}"))?;
    }
    Ok(Some(backup))
}

fn copy_user_entry(source: &Path, destination: &Path) -> Result<(), String> {
    let metadata =
        fs::symlink_metadata(source).map_err(|e| format!("无法检查目录内容：{e}"))?;
    if is_link(&metadata) {
        return Err(
            "符号链接内容无法安全复制，原内容未改动。".into(),
        );
    }
    if metadata.is_dir() {
        fs::create_dir_all(destination).map_err(|e| format!("无法保留用户目录：{e}"))?;
        for entry in fs::read_dir(source).map_err(|e| format!("无法读取用户目录：{e}"))? {
            let entry = entry.map_err(|e| format!("无法读取目录项：{e}"))?;
            copy_user_entry(&entry.path(), &destination.join(entry.file_name()))?;
        }
    } else if metadata.is_file() {
        if let Some(parent) = destination.parent() {
            fs::create_dir_all(parent).map_err(|e| format!("无法保留用户目录：{e}"))?;
        }
        fs::copy(source, destination).map_err(|e| format!("无法保留用户文件：{e}"))?;
    } else {
        return Err("不支持的目录项，原内容未改动。".into());
    }
    Ok(())
}

impl SkillManager<'_> {
    /// Updates an installed skill that this tool manages. Modified files need `confirm_overwrite`
    /// and are backed up first. The old skill stays in place until the new one is verified.
    pub fn skill_update(
        &self,
        host: &str,
        scope: &str,
        project: Option<PathBuf>,
        confirm_overwrite: bool,
    ) -> UpdateOutcome {
        let target = match join_target(self, host, scope, project.clone()) {
            Ok(target) => target,
            Err(reason) => {
                return UpdateOutcome {
                    status: "blocked".into(),
                    verified: false,
                    backup: None,
                    reason,
                }
            }
        };
        let (state, _, modified, unknown, classify_reason) = classify(&target);
        let plan = plan_update(&state, &modified, &unknown);
        if !plan.can_update {
            return UpdateOutcome {
                status: "blocked".into(),
                verified: false,
                backup: None,
                reason: if state == InstallState::Unknown && !classify_reason.is_empty() {
                    classify_reason
                } else {
                    plan.reason
                },
            };
        }
        if plan.backup_required && !confirm_overwrite {
            return UpdateOutcome {
                status: "blocked".into(),
                verified: false,
                backup: None,
                reason: format!(
                    "需要确认：以下文件有本地修改：{}。",
                    modified.join(", ")
                ),
            };
        }
        // Compatibility is checked by the same path as install; an incompatible CLI blocks the update.
        let cli = self.discovery.detect().user;
        if cli.status != "ready" {
            return UpdateOutcome {
                status: "blocked".into(),
                verified: false,
                backup: None,
                reason: format!(
                    "在用户 PATH 中找不到 multi-search CLI（{}）。请先在“安装 CLI”页安装并加入 PATH，然后重启本应用。",
                    cli.status
                ),
            };
        }
        if let Err(reason) = crate::skill::check_compatibility(self.environment, cli.path.as_deref().unwrap_or_default()) {
            return UpdateOutcome {
                status: "blocked".into(),
                verified: false,
                backup: None,
                reason,
            };
        }
        let backup = match backup_modified(&target, &modified) {
            Ok(backup) => backup,
            Err(reason) => {
                return UpdateOutcome {
                    status: "failed".into(),
                    verified: false,
                    backup: None,
                    reason,
                }
            }
        };
        let backup_text = backup.as_ref().map(|p| p.to_string_lossy().into_owned());
        // Stage the new release beside the target so a failed write never leaves a half-updated skill.
        let Some(base) = target.parent().and_then(Path::parent) else {
            return UpdateOutcome {
                status: "failed".into(),
                verified: false,
                backup: backup_text,
                reason: "目标无效".into(),
            };
        };
        let staging = base.join(format!(
            ".multi-search-update-{}-{}",
            std::process::id(),
            STAGING_ID.fetch_add(1, std::sync::atomic::Ordering::Relaxed)
        ));
        if let Err(error) = fs::create_dir(&staging) {
            return UpdateOutcome {
                status: "failed".into(),
                verified: false,
                backup: backup_text,
                reason: format!(
                    "无法创建临时目录，已安装的 Skill 未改动：{error}"
                ),
            };
        }
        if let Err(reason) = skill_common::write_directory(&staging) {
            let _ = fs::remove_dir_all(&staging);
            return UpdateOutcome {
                status: "failed".into(),
                verified: false,
                backup: backup_text,
                reason: format!("更新失败，已保留原 Skill。{reason}"),
            };
        }
        for name in &unknown {
            if let Err(reason) = copy_user_entry(&target.join(name), &staging.join(name)) {
                let _ = fs::remove_dir_all(&staging);
                return UpdateOutcome {
                    status: "failed".into(),
                    verified: false,
                    backup: backup_text,
                    reason,
                };
            }
        }
        // Swap: move the old folder aside, put the verified new folder in place, then drop the old one.
        let old = base.join(format!(
            ".multi-search-old-{}-{}",
            std::process::id(),
            STAGING_ID.fetch_add(1, std::sync::atomic::Ordering::Relaxed)
        ));
        if let Err(error) = fs::rename(&target, &old) {
            let _ = fs::remove_dir_all(&staging);
            return UpdateOutcome {
                status: "failed".into(),
                verified: false,
                backup: backup_text,
                reason: format!("更新失败，已保留原 Skill。{error}"),
            };
        }
        if let Err(error) = fs::rename(&staging, &target) {
            // Restore the old folder so the user keeps a usable skill.
            let restored = fs::rename(&old, &target);
            let _ = fs::remove_dir_all(&staging);
            let recovery = match restored {
                Ok(()) => "已恢复原 Skill。".into(),
                Err(restore_error) => format!(
                    "自动恢复失败（{restore_error}），原文件仍在 {}。",
                    old.display()
                ),
            };
            return UpdateOutcome {
                status: "failed".into(),
                verified: false,
                backup: backup_text,
                reason: format!("更新失败。{recovery} {error}"),
            };
        }
        match skill_common::verify_directory(&target).and_then(|()| record_target(&self.environment, &target, true)) {
            Ok(()) => {
                let _ = fs::remove_dir_all(&old);
                UpdateOutcome {
                    status: "updated".into(),
                    verified: true,
                    backup: backup_text,
                    reason: format!("已更新并校验。{}。", reload_hint(host)),
                }
            }
            Err(reason) => {
                // Verification failed: remove the new folder and restore the old one.
                let restored = fs::remove_dir_all(&target).and_then(|()| fs::rename(&old, &target));
                let recovery = match restored {
                    Ok(()) => "已恢复原 Skill。".into(),
                    Err(error) => format!(
                        "自动恢复失败（{error}），原文件仍在 {}。",
                        old.display()
                    ),
                };
                UpdateOutcome {
                    status: "failed".into(),
                    verified: false,
                    backup: backup_text,
                    reason: format!("更新后未通过校验。{recovery} {reason}"),
                }
            }
        }
    }

    /// Plans removal: shows exactly which files would be deleted and which are kept.
    pub fn skill_remove_plan(
        &self,
        host: &str,
        scope: &str,
        project: Option<PathBuf>,
    ) -> Result<RemovePlan, String> {
        let target = join_target(self, host, scope, project)?;
        let (state, _, _, unknown, _) = classify(&target);
        Ok(plan_remove(&state, &unknown))
    }

    /// Removes only the files this tool installed, after confirmation. Never deletes the skills folder.
    pub fn skill_remove(
        &self,
        host: &str,
        scope: &str,
        project: Option<PathBuf>,
        confirmed: bool,
    ) -> RemoveOutcome {
        let target = match join_target(self, host, scope, project) {
            Ok(target) => target,
            Err(reason) => {
                return RemoveOutcome {
                    status: "blocked".into(),
                    deleted: vec![],
                    kept: vec![],
                    reason,
                }
            }
        };
        let (state, _, _, unknown, _) = classify(&target);
        let plan = plan_remove(&state, &unknown);
        if !plan.can_remove {
            return RemoveOutcome {
                status: "blocked".into(),
                deleted: vec![],
                kept: plan.will_keep,
                reason: plan.reason,
            };
        }
        if !confirmed {
            return RemoveOutcome {
                status: "blocked".into(),
                deleted: vec![],
                kept: plan.will_keep,
                reason: "移除前需要确认要删除的文件。".into(),
            };
        }
        let mut deleted = Vec::new();
        for name in plan
            .will_delete
            .iter()
            .filter(|name| name.as_str() != MARKER)
        {
            let path = target.join(name);
            if path.is_file() && fs::remove_file(&path).is_ok() {
                deleted.push(name.clone());
            }
        }
        // Keep proof of ownership when a managed file could not be removed, so retry stays safe.
        let content_left = FILES
            .iter()
            .any(|(name, _)| fs::symlink_metadata(target.join(name)).is_ok());
        if !content_left && fs::remove_file(target.join(MARKER)).is_ok() {
            deleted.push(MARKER.into());
        }
        // Managed files live in subfolders as well (agents/, references/). Remove
        // those folders once they are empty, deepest first, so the skill folder
        // itself can go; otherwise a leftover empty folder is later classified as
        // Unknown and a completed removal looks half-done.
        let mut managed_parents = skill_common::managed_parent_dirs();
        managed_parents.sort_by(|a, b| {
            b.matches('/')
                .count()
                .cmp(&a.matches('/').count())
                .then_with(|| a.cmp(b))
        });
        for name in &managed_parents {
            // remove_dir refuses a non-empty folder, which is exactly the guard
            // we want: user content in there is never deleted.
            let _ = fs::remove_dir(target.join(name));
        }
        let _ = fs::remove_dir(&target);
        let kept = plan.will_keep.clone();
        // Success means every managed file is gone; kept user content never counts against it.
        let managed_left = plan
            .will_delete
            .iter()
            .any(|name| target.join(name).exists());
        if !managed_left {
            if let Err(reason) = record_target(&self.environment, &target, false) {
                return RemoveOutcome { status: "failed".into(), deleted, kept, reason };
            }
            RemoveOutcome {
                status: "removed".into(),
                deleted,
                kept,
                reason: "已移除。其他文件和 Skill 均保留。".into(),
            }
        } else {
            RemoveOutcome {
                status: "failed".into(),
                deleted,
                kept,
                reason: "无法确认已移除，请重新检查该目录。".into(),
            }
        }
    }

    /// Read-only: reports what is installed without writing anything.
    pub fn skill_status(
        &self,
        host: &str,
        scope: &str,
        project: Option<PathBuf>,
    ) -> Result<SkillStatus, String> {
        let target = join_target(self, host, scope, project)?;
        let (state, installed_version, modified_files, unknown_entries, reason) = classify(&target);
        let cli = self.discovery.detect().user;
        let compatibility = if cli.status == "ready" {
            crate::skill::check_compatibility(self.environment, cli.path.as_deref().unwrap_or_default())
        } else {
            Err(format!(
                "在用户 PATH 中找不到 multi-search CLI（{}）。请先安装兼容的 CLI 并加入 PATH。",
                cli.status
            ))
        };
        let cli_compatible = compatibility.is_ok();
        let compatibility_reason = compatibility
            .err()
            .unwrap_or_else(|| "CLI 支持本版本需要的全部命令和参数。".into());
        let can_update =
            cli_compatible && matches!(state, InstallState::Outdated | InstallState::Modified);
        Ok(SkillStatus {
            host: host.into(),
            scope: scope.into(),
            target: Some(target.to_string_lossy().into_owned()),
            state,
            installed_version,
            release_version: skill_version(),
            cli_requirements: skill_common::REQUIRED_FLAGS
                .iter()
                .map(|(command, flags)| format!("{command}: {}", flags.join(" ")))
                .collect::<Vec<_>>()
                .join("; "),
            cli_compatible,
            compatibility_reason,
            can_update,
            managed_files: skill_common::file_names(),
            modified_files,
            unknown_entries,
            reason,
        })
    }
}

/// Pure planning: decides update eligibility from the classified state.
pub(crate) fn plan_update(
    state: &InstallState,
    modified: &[String],
    unknown: &[String],
) -> UpdatePlan {
    let (status, can_update, backup_required, reason) = match state {
        InstallState::Absent => (
            "absent",
            false,
            false,
            "没有可更新的内容，请先安装 Skill。",
        ),
        InstallState::Current => ("current", false, false, "已是最新版本。"),
        InstallState::Unknown => (
            "unknown",
            false,
            false,
            "不是本工具管理的 Skill，拒绝更新。",
        ),
        InstallState::Outdated => (
            "ready",
            true,
            false,
            "可更新到本版本（文件未被修改）。",
        ),
        InstallState::Modified => (
            "needs_confirmation",
            true,
            true,
            "检测到本地修改。确认后先备份，再用本版本覆盖。",
        ),
    };
    UpdatePlan {
        status: status.into(),
        reason: reason.into(),
        state: state.clone(),
        backup_required,
        modified_files: modified.to_vec(),
        unknown_entries: unknown.to_vec(),
        can_update,
    }
}

/// Pure planning: lists exactly what removal deletes, never the folder itself.
pub(crate) fn plan_remove(state: &InstallState, unknown: &[String]) -> RemovePlan {
    match state {
        InstallState::Absent | InstallState::Unknown => RemovePlan {
            status: "nothing_to_remove".into(),
            reason: "这里没有本工具安装的内容。".into(),
            will_delete: vec![],
            will_keep: unknown.to_vec(),
            can_remove: false,
        },
        _ => {
            let mut will_delete: Vec<String> =
                FILES.iter().map(|(n, _)| (*n).to_string()).collect();
            will_delete.push(MARKER.into());
            RemovePlan {
                status: "ready".into(),
                reason: "只删除本工具安装的文件，你的其他文件和 Skill 保留。".into(),
                will_delete,
                will_keep: unknown.to_vec(),
                can_remove: true,
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    static NEXT_TEST_DIR: AtomicU64 = AtomicU64::new(0);

    struct TempDir(PathBuf);

    impl TempDir {
        fn new() -> Self {
            let path = std::env::temp_dir().join(format!(
                "multi-search-skill-manage-unit-{}-{}",
                std::process::id(),
                NEXT_TEST_DIR.fetch_add(1, Ordering::Relaxed)
            ));
            fs::create_dir_all(&path).unwrap();
            Self(path)
        }
    }

    impl Drop for TempDir {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn unknown_entries_discovers_unmanaged_items_across_all_managed_parent_dirs() {
        let dir = TempDir::new();
        let root = &dir.0;
        let manifest = [
            "SKILL.md",
            "agents/interface.yaml",
            "agents/sub/managed.yaml",
            "references/cli.md",
        ];
        for file in manifest.iter().copied().chain(std::iter::once(MARKER)) {
            let path = root.join(file);
            if let Some(parent) = path.parent() {
                fs::create_dir_all(parent).unwrap();
            }
            fs::write(path, "managed").unwrap();
        }
        fs::write(root.join("top.txt"), "top").unwrap();
        fs::write(root.join("agents/custom.yaml"), "custom").unwrap();
        fs::create_dir_all(root.join("agents/user-dir/deep")).unwrap();
        fs::write(root.join("agents/user-dir/deep/note.txt"), "deep").unwrap();
        fs::write(root.join("agents/sub/extra.yaml"), "extra").unwrap();
        fs::create_dir_all(root.join("agents/sub/nested")).unwrap();
        fs::write(root.join("agents/sub/nested/file.txt"), "nested").unwrap();
        fs::write(root.join("references/custom.md"), "ref").unwrap();

        let unknown = unknown_entries_for(root, manifest).unwrap();
        assert_eq!(
            unknown,
            vec![
                "agents/custom.yaml",
                "agents/sub/extra.yaml",
                "agents/sub/nested",
                "agents/user-dir",
                "references/custom.md",
                "top.txt",
            ]
        );

        // A missing managed subfolder is tolerated so repair updates can proceed.
        fs::remove_dir_all(root.join("references")).unwrap();
        let without_refs = unknown_entries_for(root, manifest).unwrap();
        assert_eq!(
            without_refs,
            vec![
                "agents/custom.yaml",
                "agents/sub/extra.yaml",
                "agents/sub/nested",
                "agents/user-dir",
                "top.txt",
            ]
        );
    }
}
