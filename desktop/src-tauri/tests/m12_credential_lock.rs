use super::*;
use std::io::{BufRead, BufReader};
use std::process::{Command, Stdio};

#[test]
fn python_writer_waits_for_rust_and_reads_the_replacement() {
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
    let home = std::env::temp_dir().join(format!("ms-m12-{}", std::process::id()));
    std::fs::create_dir(&home).unwrap();
    let vars = BTreeMap::from([("HOME".into(), home.to_str().unwrap().into())]);
    let target = path(&vars).unwrap();
    let initial = serde_json::json!({"obsolete": "synthetic", "keep": 42});
    write(&target, initial.as_object().unwrap()).unwrap();

    let failed = update::<()>(&vars, "obsolete", |_| Err("abort".into()));
    assert_eq!(failed.unwrap_err(), "abort");
    assert_eq!(read(&target).unwrap(), *initial.as_object().unwrap());

    let mut child = update(&vars, "obsolete", |old| {
        assert!(old.is_some());
        let mut child = Command::new("python")
            .args(["-B", "-c", "from test_m12_credential_concurrency import competing_writer; competing_writer('keys')"])
            .current_dir(&root)
            .env("PYTHONPATH", root.join("tests"))
            .env("HOME", &home)
            .env("USERPROFILE", &home)
            .stdout(Stdio::piped())
            .spawn().unwrap();
        let mut marker = String::new();
        BufReader::new(child.stdout.take().unwrap()).read_line(&mut marker).unwrap();
        assert_eq!(marker.trim(), "waiting");
        Ok((None, child))
    }).unwrap();
    assert!(child.wait().unwrap().success());
    let expected = serde_json::json!({"exa": "synthetic-new", "keep": 42});
    assert_eq!(read(&target).unwrap(), *expected.as_object().unwrap());
    std::fs::remove_dir_all(home).unwrap();
}
