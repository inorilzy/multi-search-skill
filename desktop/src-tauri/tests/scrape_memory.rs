//! state.sqlite 站点记忆只读/写入接口；全部使用临时目录和合成统计。
use multi_search_desktop::{scrape_memory, RuntimeEnvironment};
use std::{collections::BTreeMap, path::PathBuf};

struct Sandbox(PathBuf);
impl Sandbox {
    fn new(tag: &str) -> Self {
        let p = std::env::temp_dir().join(format!(
            "ms-scrape-memory-{tag}-{}",
            std::process::id()
        ));
        let _ = std::fs::remove_dir_all(&p);
        std::fs::create_dir_all(&p).unwrap();
        Self(p)
    }
    fn db(&self) -> PathBuf {
        self.0.join("state.sqlite")
    }
    fn env(&self) -> RuntimeEnvironment {
        RuntimeEnvironment {
            app_path: vec![],
            user_path: vec![],
            variables: BTreeMap::from([
                ("USERPROFILE".into(), self.0.to_string_lossy().into_owned()),
                ("MULTI_SEARCH_STATE_DB".into(), self.db().to_string_lossy().into_owned()),
            ]),
            cwd: self.0.clone(),
        }
    }
    fn create(&self) {
        let c = rusqlite::Connection::open(self.db()).unwrap();
        c.execute_batch(
            "PRAGMA user_version=1; CREATE TABLE site_scraper_stats (
               site TEXT NOT NULL, scraper TEXT NOT NULL,
               success_count INTEGER NOT NULL DEFAULT 0, failure_count INTEGER NOT NULL DEFAULT 0,
               blocked_count INTEGER NOT NULL DEFAULT 0, timeout_count INTEGER NOT NULL DEFAULT 0,
               avg_content_length INTEGER, last_success_at TEXT, last_failure_at TEXT,
               last_error_type TEXT, last_error_message TEXT, cooldown_until TEXT,
               sample_url TEXT, manually_pinned INTEGER NOT NULL DEFAULT 0,
               manual_priority INTEGER, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
               PRIMARY KEY (site, scraper));
             CREATE TABLE scrape_attempts (
               id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL, site TEXT NOT NULL,
               scraper TEXT NOT NULL, success INTEGER NOT NULL, content_length INTEGER,
               error_type TEXT, error_message TEXT, elapsed_ms INTEGER, created_at TEXT NOT NULL);",
        )
        .unwrap();
    }
    fn insert(&self, site: &str, scraper: &str, successes: i64, failures: i64, cooldown: Option<&str>) {
        let c = rusqlite::Connection::open(self.db()).unwrap();
        c.execute(
            "INSERT INTO site_scraper_stats
             (site, scraper, success_count, failure_count, cooldown_until, created_at, updated_at)
             VALUES (?1, ?2, ?3, ?4, ?5, '2026-10-22T10:00:00+08:00', '2026-10-22T10:00:00+08:00')",
            rusqlite::params![site, scraper, successes, failures, cooldown],
        )
        .unwrap();
    }
    fn count(&self, sql: &str) -> i64 {
        rusqlite::Connection::open(self.db())
            .unwrap()
            .query_row(sql, [], |row| row.get(0))
            .unwrap()
    }
}
impl Drop for Sandbox {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

#[test]
fn missing_state_database_reports_unavailable_and_writes_nothing() {
    let s = Sandbox::new("missing");
    let view = scrape_memory::view(&s.env(), None);
    assert!(!view.available);
    assert!(view.rows.is_empty());
    assert_eq!(view.reason, "尚无抓取状态数据");
    assert!(!s.db().exists());

    let pinned = scrape_memory::pin(&s.env(), "example.com", "jina_key").unwrap();
    assert!(!pinned.available);
    assert!(!s.db().exists(), "pin must not create state.sqlite");

    let reset = scrape_memory::reset(&s.env(), Some("example.com")).unwrap();
    assert!(!reset.available);
    assert!(!s.db().exists());
}

#[test]
fn missing_table_reports_unavailable_with_reason() {
    let s = Sandbox::new("no-table");
    rusqlite::Connection::open(s.db())
        .unwrap()
        .execute_batch("PRAGMA user_version=1; CREATE TABLE unrelated(value TEXT);")
        .unwrap();
    let view = scrape_memory::view(&s.env(), None);
    assert!(!view.available);
    assert!(view.reason.contains("尚无抓取状态数据"));
}

#[test]
fn reads_rows_sorted_by_site_pin_success_and_scraper() {
    let s = Sandbox::new("read");
    s.create();
    s.insert("a.example", "jina", 3, 1, None);
    s.insert("a.example", "exa", 9, 0, None);
    s.insert("a.example", "tavily", 0, 2, None);
    s.insert("b.example", "jina", 1, 0, None);
    let view = scrape_memory::view(&s.env(), None);
    assert!(view.available);
    assert!(view.reason.is_empty());
    assert_eq!(
        view.rows
            .iter()
            .map(|row| (row.site.as_str(), row.scraper.as_str()))
            .collect::<Vec<_>>(),
        [
            ("a.example", "exa"),
            ("a.example", "jina"),
            ("a.example", "tavily"),
            ("b.example", "jina"),
        ]
    );
    let filtered = scrape_memory::view(&s.env(), Some("b.example"));
    assert_eq!(filtered.rows.len(), 1);
    assert_eq!(filtered.rows[0].scraper, "jina");
    assert_eq!(filtered.rows[0].success_count, 1);
}

#[test]
fn pin_inserts_row_and_puts_backend_first() {
    let s = Sandbox::new("pin");
    s.create();
    s.insert("example.com", "exa", 10, 0, None);
    s.insert("example.com", "tavily", 5, 0, None);
    let view = scrape_memory::pin(&s.env(), "example.com", "firecrawl_key").unwrap();
    assert!(view.available);
    let first = &view.rows[0];
    assert_eq!(first.scraper, "firecrawl_key");
    assert!(first.manually_pinned);
    assert_eq!(first.manual_priority, Some(-1));

    let again = scrape_memory::pin(&s.env(), "example.com", "tavily").unwrap();
    let row = again
        .rows
        .iter()
        .find(|row| row.scraper == "tavily")
        .unwrap();
    assert!(row.manually_pinned);
    assert!(row.manual_priority.unwrap() < 0);
    assert_eq!(again.rows[0].scraper, "tavily");
    // 其他站点的行不受影响。
    assert!(scrape_memory::view(&s.env(), Some("other.com")).rows.is_empty());
}

#[test]
fn pin_rejects_unknown_scraper() {
    let s = Sandbox::new("pin-invalid");
    s.create();
    let error = scrape_memory::pin(&s.env(), "example.com", "bing").unwrap_err();
    assert!(error.contains("不支持的抓取后端：bing"));
    assert_eq!(s.count("SELECT count(*) FROM site_scraper_stats"), 0);
    let blank = scrape_memory::pin(&s.env(), "example.com", "  ").unwrap_err();
    assert!(blank.contains("不支持的抓取后端"));
}

#[test]
fn pin_is_atomic_and_rolls_back_the_insert_when_update_fails() {
    let s = Sandbox::new("pin-atomic");
    s.create();
    s.insert("example.com", "jina", 1, 0, None);
    let c = rusqlite::Connection::open(s.db()).unwrap();
    c.execute_batch(
        "CREATE TRIGGER deny_pin BEFORE UPDATE ON site_scraper_stats \
         BEGIN SELECT RAISE(ABORT, 'denied'); END;",
    )
    .unwrap();
    drop(c);

    let error = scrape_memory::pin(&s.env(), "example.com", "exa").unwrap_err();
    assert!(error.contains("无法写入"));
    // SELECT MIN 之后的新行 INSERT 必须随 UPDATE 一起回滚。
    assert_eq!(
        s.count("SELECT count(*) FROM site_scraper_stats WHERE scraper='exa'"),
        0
    );
    assert_eq!(
        s.count("SELECT count(*) FROM site_scraper_stats WHERE manually_pinned != 0"),
        0
    );
}

#[test]
fn concurrent_pins_get_distinct_priorities_without_lost_writes() {
    let s = Sandbox::new("pin-concurrent");
    s.create();
    let env = s.env();
    let mut handles = Vec::new();
    for scraper in ["jina_key", "exa", "tavily", "firecrawl_anon"] {
        let env = env.clone();
        handles.push(std::thread::spawn(move || {
            scrape_memory::pin(&env, "example.com", scraper).map(|_| scraper)
        }));
    }
    for handle in handles {
        handle.join().unwrap().expect("concurrent pin should succeed");
    }
    let view = scrape_memory::view(&env, Some("example.com"));
    assert_eq!(view.rows.len(), 4);
    let mut priorities: Vec<i64> = view
        .rows
        .iter()
        .map(|row| row.manual_priority.expect("pinned rows carry a priority"))
        .collect();
    priorities.sort_unstable();
    priorities.dedup();
    assert_eq!(priorities.len(), 4, "priorities must be unique");
    assert!(view.rows.iter().all(|row| row.manually_pinned));
    // 每次 pin 都比已有最小值再小 1：-1、-2、-3、-4。
    assert_eq!(priorities, [-4, -3, -2, -1]);
}

#[test]
fn reset_requires_one_site_and_preserves_other_rows() {
    let s = Sandbox::new("reset");
    s.create();
    s.insert("a.example", "jina", 1, 0, None);
    s.insert("b.example", "exa", 1, 0, None);
    let c = rusqlite::Connection::open(s.db()).unwrap();
    for site in ["a.example", "b.example"] {
        c.execute(
            "INSERT INTO scrape_attempts(url, site, scraper, success, created_at) \
             VALUES ('https://x', ?1, 'jina', 1, '2026-10-22T10:00:00+08:00')",
            [site],
        )
        .unwrap();
    }
    drop(c);

    let after_site = scrape_memory::reset(&s.env(), Some("a.example")).unwrap();
    assert_eq!(after_site.rows.len(), 1);
    assert_eq!(after_site.rows[0].site, "b.example");
    assert_eq!(
        s.count("SELECT count(*) FROM scrape_attempts WHERE site='a.example'"),
        0
    );
    assert_eq!(s.count("SELECT count(*) FROM scrape_attempts"), 1);

    for site in [None, Some(""), Some("  ")] {
        assert!(scrape_memory::reset(&s.env(), site).is_err());
        assert_eq!(s.count("SELECT count(*) FROM site_scraper_stats"), 1);
        assert_eq!(s.count("SELECT count(*) FROM scrape_attempts"), 1);
    }
}

#[test]
fn cooldown_is_derived_from_iso_time_and_bad_time_is_not_cooldown() {
    let s = Sandbox::new("cooldown");
    s.create();
    s.insert("past.example", "jina", 0, 1, Some("2000-01-01T00:00:00+08:00"));
    s.insert("future.example", "jina", 0, 1, Some("2999-01-01T00:00:00Z"));
    s.insert("bad.example", "jina", 0, 1, Some("not-a-time"));
    s.insert("zone.example", "jina", 0, 1, Some("2999-01-01T00:00:00.123456+08:00"));
    let rows = scrape_memory::view(&s.env(), None).rows;
    let find = |site: &str| rows.iter().find(|row| row.site == site).unwrap();
    assert!(!find("past.example").in_cooldown);
    assert!(find("future.example").in_cooldown);
    assert!(!find("bad.example").in_cooldown);
    assert!(find("zone.example").in_cooldown);
}

#[test]
fn state_path_prefers_env_then_userprofile_then_home() {
    let s = Sandbox::new("path");
    let custom = s.0.join("custom/state.sqlite");
    let env = RuntimeEnvironment {
        app_path: vec![],
        user_path: vec![],
        variables: BTreeMap::from([(
            "MULTI_SEARCH_STATE_DB".into(),
            custom.to_string_lossy().into_owned(),
        )]),
        cwd: s.0.clone(),
    };
    assert_eq!(scrape_memory::state_path(&env).unwrap(), custom);
    let home = RuntimeEnvironment {
        app_path: vec![],
        user_path: vec![],
        variables: BTreeMap::from([
            ("USERPROFILE".into(), String::new()),
            ("HOME".into(), s.0.to_string_lossy().into_owned()),
        ]),
        cwd: s.0.clone(),
    };
    assert_eq!(
        scrape_memory::state_path(&home).unwrap(),
        s.0.join(".multi-search/state.sqlite")
    );
}

#[test]
fn future_schema_and_invalid_site_never_mutate_memory() {
    let s = Sandbox::new("schema-site");
    s.create();
    for site in ["", "https://example.com/path", "a..b", "-bad.example", "example.com:443", "bad\n.example"] {
        assert!(scrape_memory::pin(&s.env(), site, "jina").is_err());
    }
    let c = rusqlite::Connection::open(s.db()).unwrap();
    c.pragma_update(None, "user_version", 99).unwrap();
    assert!(!scrape_memory::view(&s.env(), None).available);
    assert!(scrape_memory::pin(&s.env(), "example.com", "jina").is_err());
    assert!(scrape_memory::reset(&s.env(), Some("example.com")).is_err());
    assert_eq!(s.count("SELECT count(*) FROM site_scraper_stats"), 0);
}

#[test]
fn python_v2_creation_and_v1_migration_support_category_view_pin_reset() {
    for migrate in [false, true] {
        let s = Sandbox::new(if migrate { "python-migrate" } else { "python-create" });
        let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..").canonicalize().unwrap();
        let script = r#"
import sys, json, sqlite3
from multi_search_mcp.src.state.state_store import StateStore
from multi_search_mcp.src.state.site_memory import site_key
path=sys.argv[1]
StateStore(path)
if sys.argv[2]=='true':
    with sqlite3.connect(path) as conn:
        conn.execute('ALTER TABLE content_sources DROP COLUMN truncated')
        conn.execute('PRAGMA user_version=1')
    StateStore(path)
urls=['https://github.com/a/b','https://github.com/a/b/issues/1','https://github.com/a/b/pull/2','https://github.com/a/b/discussions/3']
keys=[site_key(u) for u in urls]
with sqlite3.connect(path) as conn:
    assert conn.execute('PRAGMA user_version').fetchone()[0]==2
    for key in keys:
        conn.execute("INSERT INTO site_scraper_stats(site,scraper,created_at,updated_at) VALUES(?, 'jina','2026-01-01','2026-01-01')",(key,))
print(json.dumps(keys))
"#;
        let out = std::process::Command::new("python").args(["-B", "-c", script]).arg(s.db()).arg(migrate.to_string())
            .env("PYTHONPATH", &root).env("HOME", &s.0).env("USERPROFILE", &s.0).current_dir(&s.0).output().unwrap();
        assert!(out.status.success(), "{}", String::from_utf8_lossy(&out.stderr));
        let keys: Vec<String> = serde_json::from_slice(&out.stdout).unwrap();
        assert_eq!(keys, ["github.com/repo","github.com/issues","github.com/pull","github.com/discussions"]);
        for key in keys {
            let view = scrape_memory::view(&s.env(), Some(&key));
            assert!(view.available, "{}",view.reason); assert_eq!(view.rows.len(),1);
            assert!(scrape_memory::pin(&s.env(), &key, "exa").unwrap().available);
            assert_eq!(scrape_memory::view(&s.env(),Some(&key)).rows.len(),2);
            scrape_memory::reset(&s.env(),Some(&key)).unwrap();
            assert!(scrape_memory::view(&s.env(),Some(&key)).rows.is_empty());
        }
        for invalid in ["github.com/../repo","github.com/repo/extra","github.com/%2frepo","github.com/arbitrary","https://github.com/repo"] {
            assert!(scrape_memory::pin(&s.env(), invalid, "jina").is_err());
            assert!(scrape_memory::reset(&s.env(),Some(invalid)).is_err());
            assert!(!scrape_memory::view(&s.env(),Some(invalid)).available);
        }
    }
}

#[test]
fn bare_ipv6_underscore_and_legacy_keys_roundtrip_with_python_and_reject_invalid_inputs() {
    let s = Sandbox::new("l07-ipv6-underscore");
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../..")
        .canonicalize()
        .unwrap();
    let seed = r#"
import sys, json, sqlite3
from multi_search_mcp.src.state.state_store import StateStore
from multi_search_mcp.src.state.site_memory import ScrapeAttempt, SiteScraperMemory, site_key
path = sys.argv[1]
mem = SiteScraperMemory(StateStore(path))
urls = [
    "HTTPS://User:Pass@[2001:DB8::1]:8443/article",
    "https://[2001:0db8:0000:0000:0000:0000:0000:0002]/article",
    "https://[::1]/article",
    "https://[::ffff:192.0.2.1]/article",
    "https://sub_domain.example.com/article",
    "https://_dmarc.example.com/article",
    "https://github.com/owner/repo/issues/1",
]
keys = [site_key(u) for u in urls]
for u in urls:
    mem.record_attempt(ScrapeAttempt(u, "jina", True, content_length=500))
# Simulate a legacy non-compressed lowercase IPv6 key already stored before canonical compression.
legacy_ipv6 = "2001:0db8:0000::9"
with sqlite3.connect(path) as conn:
    conn.execute(
        "INSERT INTO site_scraper_stats(site, scraper, created_at, updated_at) VALUES(?, 'jina', '2026-01-01', '2026-01-01')",
        (legacy_ipv6,),
    )
print(json.dumps({"keys": keys, "legacy": legacy_ipv6}))
"#;
    let out = std::process::Command::new("python")
        .args(["-B", "-c", seed])
        .arg(s.db())
        .env("PYTHONPATH", &root)
        .env("HOME", &s.0)
        .env("USERPROFILE", &s.0)
        .current_dir(&s.0)
        .output()
        .unwrap();
    assert!(out.status.success(), "{}", String::from_utf8_lossy(&out.stderr));
    let payload: serde_json::Value = serde_json::from_slice(&out.stdout).unwrap();
    let keys: Vec<String> = serde_json::from_value(payload["keys"].clone()).unwrap();
    let legacy = payload["legacy"].as_str().unwrap().to_string();
    assert_eq!(
        keys,
        [
            "2001:db8::1",
            "2001:db8::2",
            "::1",
            "::ffff:192.0.2.1",
            "sub_domain.example.com",
            "_dmarc.example.com",
            "github.com/issues",
        ]
    );
    let mut all_keys = keys.clone();
    all_keys.push(legacy.clone());

    // Desktop reads and pins every key written by Python (plus legacy uncompressed IPv6).
    for key in &all_keys {
        let view = scrape_memory::view(&s.env(), Some(key));
        assert!(view.available, "key={key}: {}", view.reason);
        assert_eq!(view.rows.len(), 1, "key={key}");
        assert_eq!(view.rows[0].site, *key);
        assert!(scrape_memory::pin(&s.env(), key, "exa").unwrap().available);
        let pinned = scrape_memory::view(&s.env(), Some(key));
        assert_eq!(pinned.rows.len(), 2, "key={key}");
        assert!(pinned.rows.iter().any(|r| r.scraper == "exa" && r.manually_pinned));
    }

    // Python observes every pin written by Desktop on canonical keys.
    let verify = r#"
import sys, json
from multi_search_mcp.src.state.state_store import StateStore
from multi_search_mcp.src.state.site_memory import SiteScraperMemory
mem = SiteScraperMemory(StateStore(sys.argv[1]))
keys = json.loads(sys.argv[2])
for k in keys:
    rows = mem.stats(k)
    assert any(r["scraper"] == "exa" and r["manually_pinned"] == 1 for r in rows), (k, rows)
all_rows = mem.stats(None)
assert any(r["site"] == sys.argv[3] and r["scraper"] == "exa" and r["manually_pinned"] == 1 for r in all_rows)
"#;
    let vout = std::process::Command::new("python")
        .args(["-B", "-c", verify])
        .arg(s.db())
        .arg(serde_json::to_string(&keys).unwrap())
        .arg(&legacy)
        .env("PYTHONPATH", &root)
        .env("HOME", &s.0)
        .env("USERPROFILE", &s.0)
        .current_dir(&s.0)
        .output()
        .unwrap();
    assert!(vout.status.success(), "{}", String::from_utf8_lossy(&vout.stderr));

    // Desktop resets every key cleanly without affecting remaining keys.
    for key in &all_keys {
        scrape_memory::reset(&s.env(), Some(key)).unwrap();
        assert!(scrape_memory::view(&s.env(), Some(key)).rows.is_empty(), "key={key}");
    }
    assert!(scrape_memory::view(&s.env(), None).rows.is_empty());

    // Reject uppercase IPv6, brackets, ports, paths, scope IDs, invalid labels and bad categories.
    let before = s.count("SELECT count(*) FROM site_scraper_stats");
    for invalid in [
        "2001:DB8::1",
        "[2001:db8::1]",
        "[2001:db8::1]:8443",
        "fe80::1%eth0",
        "fe80::1%25eth0",
        "2001:db8::1/article",
        "example.com:443",
        "example.com/path",
        "example.com.",
        "-bad_host.example",
        "bad_host-.example",
        "a..b",
        "bad\n.example",
        "github.com/repo/",
        "github.com/repo/extra",
        "github.com/../repo",
        "github.com/%2frepo",
        "github.com/arbitrary",
    ] {
        assert!(scrape_memory::pin(&s.env(), invalid, "jina").is_err(), "pin accepted {invalid:?}");
        assert!(scrape_memory::reset(&s.env(), Some(invalid)).is_err(), "reset accepted {invalid:?}");
        assert!(!scrape_memory::view(&s.env(), Some(invalid)).available, "view accepted {invalid:?}");
    }
    assert_eq!(s.count("SELECT count(*) FROM site_scraper_stats"), before);
}
