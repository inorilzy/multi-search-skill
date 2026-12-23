use super::{cookie, Sandbox};
use std::fs;

#[test]
fn invalid_settings_leave_managed_copy_untouched() {
    let s = Sandbox::new();
    s.seed();
    s.set_settings("{invalid");
    fs::write(s.managed(), b"old").unwrap();
    let db = fs::read(s.db()).unwrap();
    assert!(cookie::import(&s.env(), &s.source(), true).is_err());
    assert_eq!(fs::read(s.managed()).unwrap(), b"old");
    assert!(cookie::delete(&s.env(), true).is_err());
    assert_eq!(fs::read(s.managed()).unwrap(), b"old");
    assert_eq!(fs::read(s.db()).unwrap(), db);
}

#[test]
fn denied_first_insert_leaves_no_managed_copy() {
    let s = Sandbox::new();
    s.seed();
    cookie::delete(&s.env(), true).unwrap();
    rusqlite::Connection::open(s.db()).unwrap().execute_batch(
        "CREATE TRIGGER deny BEFORE INSERT ON settings BEGIN SELECT RAISE(ABORT,'denied'); END;",
    ).unwrap();
    assert!(cookie::import(&s.env(), &s.source(), true).is_err());
    assert_eq!(s.settings_count(), 0);
    assert!(!s.managed().exists());
}

#[test]
fn failed_commit_restores_creation_overwrite_and_deletion() {
    for (exists, delete) in [(false, false), (true, false), (true, true)] {
        let s = Sandbox::new();
        s.seed();
        s.set_settings(&serde_json::json!({
            "twitter_cookies_path": if delete { s.managed() } else { s.source() },
            "future": 7,
        }).to_string());
        if exists { fs::write(s.managed(), b"old").unwrap(); }
        let before = s.settings();
        // The UPDATE succeeds. Only COMMIT checks this deferred constraint.
        rusqlite::Connection::open(s.db()).unwrap().execute_batch(
            "CREATE TABLE child(id INTEGER REFERENCES settings(id) DEFERRABLE INITIALLY DEFERRED);
             CREATE TRIGGER deny AFTER UPDATE ON settings BEGIN INSERT INTO child VALUES(2); END;",
        ).unwrap();
        let result = if delete { cookie::delete(&s.env(), true) }
                     else { cookie::import(&s.env(), &s.source(), true) };
        let error = result.unwrap_err();
        assert!(error.contains("已恢复原状"));
        assert!(!error.contains("synthetic"));
        assert_eq!(s.settings(), before);
        assert_eq!(s.managed().exists(), exists);
        if exists { assert_eq!(fs::read(s.managed()).unwrap(), b"old"); }
        #[cfg(unix)]
        if exists {
            use std::os::unix::fs::PermissionsExt;
            assert_eq!(fs::metadata(s.managed()).unwrap().permissions().mode() & 0o777, 0o600);
        }
        assert_eq!(fs::read_dir(s.db().parent().unwrap()).unwrap().count(), 1 + usize::from(exists));
    }
}

#[cfg(unix)]
#[test]
fn managed_link_never_copies_or_deletes_external_contents() {
    let s = Sandbox::new();
    let original = s.seed();
    s.set_settings(&serde_json::json!({"twitter_cookies_path": s.source()}).to_string());
    let before = s.settings();
    std::os::unix::fs::symlink(s.source(), s.managed()).unwrap();
    assert!(cookie::import(&s.env(), &s.source(), true).is_err());
    assert!(cookie::delete(&s.env(), true).is_err());
    assert_eq!(fs::read_link(s.managed()).unwrap(), s.source());
    assert_eq!(fs::read(s.source()).unwrap(), original);
    assert_eq!(s.settings(), before);
}

#[test]
fn failed_file_change_rolls_back_settings_and_success_cleans_backups() {
    let s = Sandbox::new();
    s.seed();
    cookie::import(&s.env(), &s.source(), true).unwrap();
    let before = s.settings();
    #[cfg(target_os = "macos")]
    {
        // Allow creating a sibling backup, but make unlinking the original fail.
        let flag = |value: &str| std::process::Command::new("/usr/bin/chflags")
            .arg(value).arg(s.managed()).status().unwrap().success();
        let original = fs::read(s.managed()).unwrap();
        assert!(flag("uchg"));
        let result = cookie::delete(&s.env(), true);
        assert!(flag("nouchg"));
        assert!(result.unwrap_err().contains("文件操作失败"));
        assert_eq!(fs::read(s.managed()).unwrap(), original);
        assert_eq!(s.settings(), before);
        assert_eq!(fs::read_dir(s.db().parent().unwrap()).unwrap().count(), 2);
    }
    fs::remove_file(s.managed()).unwrap();
    fs::create_dir(s.managed()).unwrap();
    assert!(cookie::delete(&s.env(), true).is_err());
    assert_eq!(s.settings(), before);
    fs::remove_dir(s.managed()).unwrap();
    cookie::import(&s.env(), &s.source(), true).unwrap();
    cookie::import(&s.env(), &s.source(), true).unwrap();
    cookie::delete(&s.env(), true).unwrap();
    assert_eq!(fs::read_dir(s.db().parent().unwrap()).unwrap().count(), 1);
}
