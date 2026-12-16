//! Ticket 08: the desktop imports a parseable user JSON config once, on the first
//! settings write, and never reads it again. All paths are disposable.
use multi_search_desktop::{
    cookie, settings_fixture::{self as fixture, SettingsInput},
    RuntimeEnvironment,
};
use std::{collections::BTreeMap, path::PathBuf};

struct Sandbox(PathBuf);

impl Sandbox {
    fn new(tag: &str) -> Self {
        let p = std::env::temp_dir().join(format!("ms-config-shadow-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&p);
        std::fs::create_dir_all(&p).unwrap();
        Self(p)
    }
    fn db(&self) -> PathBuf {
        self.0.join(".multi-search/config.sqlite")
    }
    fn user_json(&self) -> PathBuf {
        self.0.join(".multi-search/multi-search-config.json")
    }
    fn seed_user_json(&self, body: &str) {
        std::fs::create_dir_all(self.user_json().parent().unwrap()).unwrap();
        std::fs::write(self.user_json(), body).unwrap();
    }
    fn env(&self, extra: &[(&str, String)]) -> RuntimeEnvironment {
        let mut variables =
            BTreeMap::from([("USERPROFILE".into(), self.0.to_string_lossy().into_owned())]);
        for (key, value) in extra {
            variables.insert((*key).into(), value.clone());
        }
        RuntimeEnvironment {
            app_path: vec![],
            user_path: vec![],
            variables,
            cwd: self.0.clone(),
        }
    }
    fn object(&self) -> serde_json::Value {
        let connection = rusqlite::Connection::open(self.db()).unwrap();
        let text: String = connection
            .query_row("SELECT data FROM settings WHERE id=1", [], |row| row.get(0))
            .unwrap();
        serde_json::from_str(&text).unwrap()
    }
    fn replace(&self, body: &str) {
        let connection = rusqlite::Connection::open(self.db()).unwrap();
        connection
            .execute("UPDATE settings SET data=?1 WHERE id=1", [body])
            .unwrap();
    }
}

impl Drop for Sandbox {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

fn input(route: &str, timeout: u32) -> SettingsInput {
    SettingsInput {
        route: Some(route.into()),
        timeout: Some(timeout),
        disabled_sources: Some(vec![]),
        expected_disabled_sources: None,
        routes: None,
        twitter_cookies_path: None,
        scrape_backends: None,
        ranking: None,
        max_results_per_site: None,
    }
}

const ADVANCED_JSON: &str = r#"{
    "count": 7,
    "counts": {"brave": 3, "tavily": 2},
    "query_fusion": {"mode": "weighted", "primary_weight": 2, "variant_budget": 4},
    "expand": ["比较", "对比"],
    "expand_queries": ["版本差异"],
    "serpapi_engines": ["google", "bing"],
    "no_scrape": true,
    "future_field": {"nested": [1, 2]}
}"#;

#[test]
fn first_save_imports_user_json_advanced_settings_and_applies_the_edit() {
    let s = Sandbox::new("first-save");
    s.seed_user_json(ADVANCED_JSON);
    let view = fixture::save(&s.env(&[]), &input("dev", 45)).unwrap();

    let object = s.object();
    assert_eq!(object["type"], "dev", "the edit wins over the JSON base");
    assert_eq!(object["timeout"], 45);
    assert_eq!(object["count"], 7);
    assert_eq!(object["counts"]["brave"], 3);
    assert_eq!(object["counts"]["tavily"], 2);
    assert_eq!(object["query_fusion"]["mode"], "weighted");
    assert_eq!(object["query_fusion"]["primary_weight"], 2);
    assert_eq!(object["query_fusion"]["variant_budget"], 4);
    assert_eq!(object["expand"], serde_json::json!(["比较", "对比"]));
    assert_eq!(object["expand_queries"], serde_json::json!(["版本差异"]));
    assert_eq!(
        object["serpapi_engines"],
        serde_json::json!(["google", "bing"])
    );
    assert_eq!(object["no_scrape"], true);
    assert_eq!(object["future_field"]["nested"], serde_json::json!([1, 2]));
    assert_eq!(view.route, "dev");
    assert_eq!(view.read_source, "sqlite");
}

#[test]
fn first_debug_log_switch_imports_user_json_advanced_settings() {
    let s = Sandbox::new("first-switch");
    s.seed_user_json(
        r#"{"counts":{"brave":4},"query_fusion":{"mode":"weighted"},"expand":["同义词"]}"#,
    );
    let view = fixture::save_debug_log(&s.env(&[]), true).unwrap();

    assert!(view.debug_log);
    let object = s.object();
    assert_eq!(object["debug_log"], true);
    assert_eq!(object["counts"]["brave"], 4);
    assert_eq!(object["query_fusion"]["mode"], "weighted");
    assert_eq!(object["expand"], serde_json::json!(["同义词"]));
}

#[test]
fn later_saves_never_read_the_user_json_again() {
    let s = Sandbox::new("later-save");
    s.seed_user_json(r#"{"count":7,"query_fusion":{"mode":"weighted"}}"#);
    let env = s.env(&[]);
    fixture::save(&env, &input("default", 60)).unwrap();

    s.seed_user_json(r#"{"count":99,"query_fusion":{"mode":"rrf"},"new_field":true}"#);
    fixture::save(&env, &input("fast", 30)).unwrap();

    let object = s.object();
    assert_eq!(object["count"], 7, "the imported value is authoritative");
    assert_eq!(object["query_fusion"]["mode"], "weighted");
    assert!(
        object.get("new_field").is_none(),
        "later JSON edits are ignored"
    );
    assert_eq!(object["type"], "fast");
    assert_eq!(object["timeout"], 30);
}

#[test]
fn an_empty_settings_row_still_blocks_a_second_import() {
    let s = Sandbox::new("empty-row");
    s.seed_user_json(r#"{"count":7}"#);
    let env = s.env(&[]);
    fixture::save(&env, &input("default", 60)).unwrap();
    s.replace("{}");

    s.seed_user_json(r#"{"count":99}"#);
    fixture::save(&env, &input("default", 60)).unwrap();

    assert!(s.object().get("count").is_none());
}

#[test]
fn unparseable_or_non_object_user_json_blocks_first_save() {
    for (index, body) in ["{ not json", "[]", "null", "7"].into_iter().enumerate() {
        let s = Sandbox::new(&format!("invalid-{index}"));
        s.seed_user_json(body);
        let env = s.env(&[]);
        assert_eq!(fixture::view(&env).status, "config_unreadable");
        assert!(fixture::save(&env, &input("default", 60)).is_err());
        assert!(fixture::save_debug_log(&env, true).is_err());
        assert_eq!(std::fs::read_to_string(s.user_json()).unwrap(), body);
        // An empty database is not a successful import. Repairing JSON must recover.
        s.seed_user_json(r#"{"type":"dev"}"#);
        assert_eq!(fixture::view(&env).route, "dev");
    }
}

#[test]
fn settings_view_reports_cli_env_as_the_read_source() {
    let s = Sandbox::new("cli-env");
    let explicit = s.0.join("explicit.json");
    std::fs::write(&explicit, r#"{"type":"social","counts":{"brave":1}}"#).unwrap();
    let environment = s.env(&[(
        "MULTI_SEARCH_CONFIG",
        explicit.to_string_lossy().into_owned(),
    )]);

    let before_save = fixture::view(&environment);
    assert_eq!(before_save.read_source, "cli_env");
    assert_eq!(before_save.path_source, "user");
    assert_eq!(
        before_save.route, "default",
        "the desktop page still shows SQLite/defaults, not the CLI-only file"
    );

    fixture::save(&environment, &input("default", 60)).unwrap();
    assert_eq!(fixture::view(&environment).read_source, "cli_env");
    assert_eq!(fixture::view(&s.env(&[])).read_source, "sqlite");
}

const POLICY: &str = r#"{
    "type":"dev", "disabled_sources":["brave"], "counts":{"brave":3},
    "ranking":{"mode":"rrf_model","model":"demo","base_url":"https://model.invalid/v1","model_weight":0.357},
    "twitter_cookies_path":"/old/cookies.json", "future":{"keep":true}
}"#;

fn patch(data: serde_json::Value) -> SettingsInput {
    serde_json::from_value(data).unwrap()
}

// Use the production CLI resolver, not a second Rust interpretation of route selection.
// No search is started; even the model endpoint and Cookie are synthetic.
fn cli_plan(s: &Sandbox, source: &str, disabled: &str, timeout: u32) {
    let script = r#"
import sys
from multi_search_mcp.src.support.config import load_config, resolve_config_path_source
from multi_search_mcp.src.search.resolve import SearchPlanRequest, resolve_search_plan, resolve_active_sources
from multi_search_mcp.src.search.rerank import RerankPolicy
assert resolve_config_path_source()[1] == sys.argv[1]
config = load_config()
plan = resolve_search_plan(SearchPlanRequest(), config)
assert plan.route == 'dev' and plan.timeout == int(sys.argv[3])
assert plan.disabled_sources == set(sys.argv[2].split(','))
assert plan.effective_counts['brave'] == 3
_, active = resolve_active_sources(plan.route, plan.sources, plan.disabled_sources, plan.route_sources)
assert active == {'github_repos', 'stackoverflow', 'hackernews'} - plan.disabled_sources
ranking = RerankPolicy.from_config(config)
assert ranking.enabled and ranking.model == 'demo' and ranking.model_weight == 0.357
"#;
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
    let output = std::process::Command::new("python")
        .args(["-B", "-c", script, source, disabled, &timeout.to_string()])
        .env("PYTHONPATH", &root)
        .env("HOME", &s.0)
        .env("USERPROFILE", &s.0)
        .env_remove("MULTI_SEARCH_CONFIG")
        .env_remove("MULTI_SEARCH_CONFIG_DB")
        .current_dir(&s.0)
        .output()
        .unwrap();
    assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
}

#[test]
fn first_writes_preserve_the_real_cli_policy() {
    for action in ["timeout", "cookie", "toggle"] {
        let s = Sandbox::new(action);
        s.seed_user_json(&format!("\u{feff}{POLICY}"));
        let env = s.env(&[]);
        let initial = fixture::view(&env);
        assert_eq!(initial.read_source, "user");
        assert_eq!(initial.route, "dev");
        assert_eq!(initial.disabled_sources, ["brave"]);
        assert_eq!(initial.ranking.model_weight, 0.357);
        assert_eq!(cookie::status(&env).unwrap().configured_path.as_deref(), Some("/old/cookies.json"));
        let no_edit = patch(serde_json::json!({"route":null,"disabled_sources":null,"timeout":null}));
        assert_eq!(fixture::save(&env, &no_edit).unwrap().read_source, "user");
        assert!(!s.db().exists(), "preview and no-op must not create SQLite");
        cli_plan(&s, "user", "brave", 60);
        let mut expected: serde_json::Value = serde_json::from_str(POLICY).unwrap();
        match action {
            "cookie" => {
                let input = s.0.join("cookie.json");
                std::fs::write(&input, r#"{"auth_token":"synthetic-token","ct0":"synthetic-ct0"}"#).unwrap();
                let status = cookie::import(&env, &input, true).unwrap();
                expected["twitter_cookies_path"] = status.path.unwrap().into();
                cli_plan(&s, "sqlite", "brave", 60);
            }
            "timeout" => {
                fixture::save(&env, &patch(serde_json::json!({"timeout":20}))).unwrap();
                expected["timeout"] = 20.into();
                cli_plan(&s, "sqlite", "brave", 20);
            }
            _ => {
                let toggle = patch(serde_json::json!({
                    "disabled_sources":["brave","hackernews"], "expected_disabled_sources":["brave"]
                }));
                fixture::save(&env, &toggle).unwrap();
                expected["disabled_sources"] = serde_json::json!(["brave", "hackernews"]);
                cli_plan(&s, "sqlite", "brave,hackernews", 60);
                let stale = patch(serde_json::json!({"disabled_sources":[], "expected_disabled_sources":["brave"]}));
                assert!(fixture::save(&env, &stale).is_err());
            }
        }
        assert_eq!(s.object(), expected);
    }
}

#[test]
fn invalid_or_secret_json_never_creates_a_record_or_changes_the_managed_copy() {
    for (n, body) in [
        r#"{"partial":"sentinel""#,
        r#"{"type":"missing"}"#,
        r#"{"disabled_sources":"brave"}"#,
        r#"{"BRAVE_API_KEY":"sentinel"}"#,
        r#"{"brave":["sentinel"]}"#,
        r#"{"exa_admin":"sentinel"}"#,
        r#"{"twitter_cookies_path":"auth_token=sentinel; ct0=fake"}"#,
        r#"{"ranking":{"api_key":"sentinel"}}"#,
        r#"{"ranking":{"base_url":"https://u:sentinel@example.invalid"}}"#,
        r#"{"twitter_cookies":{"auth_token":"sentinel","ct0":"ct"}}"#,
    ].into_iter().enumerate() {
        let s = Sandbox::new(&format!("invalid-cookie-{n}"));
        let env = s.env(&[]);
        s.seed_user_json(body);
        let managed = s.0.join(".multi-search/twitter-cookies.json");
        std::fs::write(&managed, "old").unwrap();
        let input = s.0.join("cookie.json");
        std::fs::write(&input, r#"{"auth_token":"synthetic","ct0":"synthetic"}"#).unwrap();
        let view = fixture::view(&env);
        assert_eq!(view.status, "config_unreadable");
        assert!(!serde_json::to_string(&view).unwrap().contains("sentinel"));
        let error = cookie::import(&env, &input, true).unwrap_err();
        assert!(!error.contains("sentinel"));
        assert!(cookie::delete(&env, true).is_err());
        assert!(fixture::save(&env, &patch(serde_json::json!({"timeout":20}))).is_err());
        assert_eq!(std::fs::read_to_string(managed).unwrap(), "old");
        assert!(!String::from_utf8_lossy(&std::fs::read(s.db()).unwrap()).contains("sentinel"));
        s.seed_user_json(POLICY);
        assert_eq!(fixture::view(&env).read_source, "user");
    }
}
