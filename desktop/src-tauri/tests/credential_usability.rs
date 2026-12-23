//! L03a: where a credential comes from and whether it is usable are separate answers. Compiled as
//! a unit-test module of `credential_commands` (see the `#[path]` there). Synthetic keys only.
use super::*;
use serde_json::json;

const KEY: &str = "synthetic-usable-key-0001";

struct Home(PathBuf);
impl Home {
    fn new(entry: &str, value: Value) -> Self {
        let home = Self(crate::secure_temp::create_dir(&std::env::temp_dir(), "ms-l03a-").unwrap());
        std::fs::create_dir_all(home.0.join(".multi-search")).unwrap();
        std::fs::write(home.0.join(".multi-search/keys.json"), json!({ entry: value }).to_string()).unwrap();
        home
    }
    fn vars(&self) -> BTreeMap<String, String> {
        let home = self.0.to_string_lossy().into_owned();
        BTreeMap::from([("HOME".into(), home.clone()), ("USERPROFILE".into(), home)])
    }
}
impl Drop for Home {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

/// The overview as `credential_status` returns it, given Core's row for the provider.
fn status(variables: &BTreeMap<String, String>, source: &str, row: Option<Value>) -> CredentialOverview {
    let entry = resolve_source(source).unwrap();
    let doctor = row.map_or(json!({}), |row| json!({"key_sources": { entry.provider: row }}));
    let mut view = overview(variables, &entry);
    apply_core_source(&mut view, core_key_sources(&doctor).get(entry.provider), variables);
    view
}
fn file_row(count: usize) -> Value {
    json!({"effective_source": "file", "env_vars_set": [], "file_present": true, "file_key_count": count})
}
fn env_row(name: &str) -> Value {
    json!({"effective_source": "env", "env_vars_set": [name], "file_present": true, "file_key_count": 1})
}

#[test]
fn invalid_file_entries_keep_their_source_but_are_not_usable() {
    for (source, value) in [
        ("jina", json!(12345)),
        ("jina", json!({"token": KEY})),
        ("jina", json!({"key": 5})),
        ("jina", json!([{"key": KEY, "exhausted": true}])),
        ("jina", json!([{"key": KEY, "exhausted": 1}])),
        ("tavily", json!(12345)),
        ("tavily", json!(true)),
        ("tavily", json!({"key": KEY})),
        ("tavily", json!([[KEY], 7])),
        ("tavily", json!("   ")),
        ("tavily", json!("bad\u{7}key")),
    ] {
        let home = Home::new(source, value.clone());
        let view = status(&home.vars(), source, Some(file_row(1)));
        assert_eq!(view.effective_source, "file", "{value}");
        assert_eq!(view.usable, Some(false), "{value}");
        assert!(!serde_json::to_string(&view).unwrap().contains(KEY), "no plaintext in the status");
        // The same answer without a Core report.
        assert_eq!(status(&home.vars(), source, None).usable, Some(false), "{value}");
    }
}

#[test]
fn a_file_entry_with_one_real_key_is_usable() {
    for (source, value) in [
        ("tavily", json!(KEY)),
        ("tavily", json!(["", 7, KEY])),
        ("jina", json!(KEY)),
        ("jina", json!({"key": KEY, "exhausted": 0})),
        ("jina", json!([{"key": "synthetic-spent", "exhausted": true}, 9, {"key": KEY}])),
    ] {
        let home = Home::new(source, value.clone());
        let view = status(&home.vars(), source, Some(file_row(1)));
        assert_eq!((view.effective_source.as_str(), view.usable), ("file", Some(true)), "{value}");
        assert!(!serde_json::to_string(&view).unwrap().contains(KEY));
    }
}

#[test]
fn a_valid_environment_key_overrides_a_broken_file_entry() {
    let home = Home::new("tavily", json!(12345));
    let mut variables = home.vars();
    variables.insert("TAVILY_API_KEY".into(), KEY.into());
    let view = status(&variables, "tavily", Some(env_row("TAVILY_API_KEY")));
    assert_eq!(view.store.state, "unreadable");
    assert_eq!((view.effective_source.as_str(), view.usable), ("env", Some(true)));
    assert!(!serde_json::to_string(&view).unwrap().contains(KEY));

    // A blank variable still wins in Core, so a good file key does not rescue it.
    let home = Home::new("tavily", json!(KEY));
    let mut variables = home.vars();
    variables.insert("TAVILY_API_KEY".into(), "   ".into());
    let view = status(&variables, "tavily", Some(env_row("TAVILY_API_KEY")));
    assert_eq!((view.effective_source.as_str(), view.usable), ("env", Some(false)));
}

#[test]
fn sources_that_cannot_be_judged_omit_the_field() {
    let home = Home::new("brave", json!(KEY));
    // No tavily entry here although Core reports one, and a source added by a newer Core.
    for row in [file_row(1), json!({"effective_source": "future_store"})] {
        let view = status(&home.vars(), "tavily", Some(row));
        assert_eq!(view.usable, None);
        assert!(serde_json::to_value(&view).unwrap().get("usable").is_none());
    }
    assert_eq!(status(&home.vars(), "tavily", Some(json!({"effective_source": "none"}))).usable, Some(false));
    // A Cookie object is a valid X credential, not a malformed API key.
    let home = Home::new("twitter", json!({"auth_token": "synthetic", "ct0": "synthetic"}));
    assert_eq!(overview(&home.vars(), &resolve_overview_source("twitter").unwrap()).usable, None);
}
