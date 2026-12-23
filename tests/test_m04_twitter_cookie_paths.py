"""Offline regression tests for M04: unify explicit ~/ cookie path resolution across X flows."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from multi_search_mcp.src import service
from multi_search_mcp.src.plugins.builtin import twitter as twitter_plugin
from multi_search_mcp.src.providers.xkit import (
    TwitterCookiesMissing,
    load_twitter_cookies,
)
from multi_search_mcp.src.providers.xkit_session import twitter_session_status
from multi_search_mcp.src.scrape import fetch as fetch_mod
from multi_search_mcp.src.scrape import stage as scrape_stage
from multi_search_mcp.src.scrape.scrapers.twitter import scrape_url_twitter
from multi_search_mcp.src.search.searchers.twitter import search_twitter
from multi_search_mcp.src.state import runtime
from multi_search_mcp.src.state.key_state import key_fingerprint
from multi_search_mcp.src.state.keys import write_keys_file_atomic
from multi_search_mcp.src.state.state_store import StateStore
from multi_search_mcp.src.support.concurrency import BoundedDaemonExecutor


ACCOUNT_A = {"auth_token": "synth-m04-auth-alpha-101", "ct0": "synth-m04-ct0-alpha-101"}
ACCOUNT_B = {"auth_token": "synth-m04-auth-bravo-202", "ct0": "synth-m04-ct0-bravo-202"}
ACCOUNT_C = {"auth_token": "synth-m04-auth-charlie-303", "ct0": "synth-m04-ct0-charlie-303"}
ACCOUNT_TRAP = {"auth_token": "synth-m04-auth-trap-999", "ct0": "synth-m04-ct0-trap-999"}
ALL_SECRETS = (
    ACCOUNT_A["auth_token"], ACCOUNT_A["ct0"],
    ACCOUNT_B["auth_token"], ACCOUNT_B["ct0"],
    ACCOUNT_C["auth_token"], ACCOUNT_C["ct0"],
    ACCOUNT_TRAP["auth_token"], ACCOUNT_TRAP["ct0"],
)


def _tweet(tweet_id: str, text: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=tweet_id,
        text=text,
        full_text=text,
        user=SimpleNamespace(screen_name="fixture"),
        favorite_count=2,
        retweet_count=1,
        reply_count=0,
        replies=[],
    )


class _SessionAwareXKit:
    """Fake XKit client distinguishing sessions without network I/O."""

    def __init__(self) -> None:
        self.search_calls: list[str] = []
        self.detail_calls: list[tuple[str, str]] = []
        self.labels = {
            ACCOUNT_A["auth_token"]: "Account Alpha",
            ACCOUNT_B["auth_token"]: "Account Bravo",
            ACCOUNT_C["auth_token"]: "Account Charlie",
            ACCOUNT_TRAP["auth_token"]: "TRAP CWD ACCOUNT",
        }

    def client(self, *_args, **_kwargs):
        fixture = self

        class Client:
            def __init__(self):
                self.http = SimpleNamespace(aclose=mock.AsyncMock())
                self._token = ""

            def set_cookies(self, cookies):
                self._token = str((cookies or {}).get("auth_token") or "")

            async def search_tweet(self, _query, _product, count):
                fixture.search_calls.append(self._token)
                label = fixture.labels.get(self._token, f"Unknown({self._token})")
                return [_tweet("4041", f"Search result for {label}")][:count]

            async def get_tweet_by_id(self, tweet_id):
                fixture.detail_calls.append((tweet_id, self._token))
                label = fixture.labels.get(self._token, f"Unknown({self._token})")
                return _tweet(tweet_id, f"Detail body for {label} [tweet {tweet_id}]")

            async def user(self):
                label = fixture.labels.get(self._token, "unknown")
                handle = label.lower().replace(" ", "_")
                return SimpleNamespace(screen_name=handle, id="404", name=label)

        return Client()

    def patched(self):
        return mock.patch.dict(sys.modules, {"xkit": SimpleNamespace(Client=self.client)})


class M04TwitterTildePathConsistencyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="m04-x-paths-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.work = self.root / "work"
        self.home.mkdir()
        self.work.mkdir()

        self.old_cwd = os.getcwd()
        os.chdir(self.work)
        self.addCleanup(os.chdir, self.old_cwd)

        self.config_path = self.home / "config.json"
        self.config_path.write_text("{}", encoding="utf-8")
        self.config_db_path = self.home / ".multi-search" / "config.sqlite"
        self.keys_path = self.home / ".multi-search" / "keys.json"

        env_patch = mock.patch.dict(
            os.environ,
            {
                "HOME": str(self.home),
                "USERPROFILE": str(self.home),
                "MULTI_SEARCH_CONFIG": str(self.config_path),
                "MULTI_SEARCH_CONFIG_DB": str(self.config_db_path),
                "TWITTER_COOKIES_PATH": "",
            },
        )
        env_patch.start()
        self.addCleanup(env_patch.stop)

        scrape_pool = BoundedDaemonExecutor(
            max_workers=4, thread_name_prefix="test-m04-fetch",
        )
        pool_patch = mock.patch.object(scrape_stage, "_SCRAPE_POOL", scrape_pool)
        pool_patch.start()
        self.addCleanup(pool_patch.stop)
        self.addCleanup(scrape_pool.shutdown, wait=True)

        self.store = StateStore(self.root / "state.sqlite")
        self.url = "https://x.com/fixture/status/4041"

    def _write_json(self, path: Path, payload) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")

    def _plant_cwd_trap(self, rel_under_home: str, payload: dict | None = None) -> Path:
        trap = self.work / "~" / rel_under_home
        self._write_json(trap, payload or ACCOUNT_TRAP)
        return trap

    def _assert_no_secrets_or_home(self, *values: object) -> None:
        tables = (
            "content_sources",
            "content_objects",
            "search_sources",
            "scrape_attempts",
            "site_scraper_stats",
        )
        dump = "\n".join(
            str(self.store.rows(f"SELECT * FROM {table}")) for table in tables
        )
        if values:
            dump += "\n" + "\n".join(str(item) for item in values)
        for secret in ALL_SECRETS:
            self.assertNotIn(secret, dump)
        for item in values:
            self.assertNotIn(str(self.home), str(item))

    def _exercise_source_lifecycle(
        self,
        *,
        rel_name: str,
        expected_source: str,
        config: dict,
        env_updates: dict[str, str] | None = None,
        keys_file_payload: dict | None = None,
    ) -> None:
        home_cookie = self.home / rel_name
        tilde_ref = f"~/{rel_name}"
        self._write_json(home_cookie, ACCOUNT_A)
        self._plant_cwd_trap(rel_name, ACCOUNT_TRAP)

        if self.keys_path.exists():
            self.keys_path.unlink()
        if keys_file_payload is not None:
            write_keys_file_atomic(self.keys_path, keys_file_payload)

        api = _SessionAwareXKit()
        env_ctx = mock.patch.dict(os.environ, env_updates or {})
        with env_ctx, api.patched():
            # 1) Active file: status (including verify=True), search, scrape, fetch, and H02 snapshot all use HOME Account A.
            status_a = twitter_session_status(config, verify=True)
            self.assertTrue(status_a["configured"])
            self.assertEqual(status_a["source"], expected_source)
            self.assertEqual(status_a["status"], "valid")
            self.assertEqual(status_a["screen_name"], "account_alpha")
            self.assertEqual(status_a["path_display"], os.path.join("~", rel_name))
            self.assertEqual(status_a["auth_token_fp"], key_fingerprint(ACCOUNT_A["auth_token"]))
            self.assertEqual(status_a["ct0_fp"], key_fingerprint(ACCOUNT_A["ct0"]))

            runtime_keys = runtime.load_runtime_keys(config)
            snap_tilde = twitter_plugin.PLUGIN.platform_scraper.resolve_credential_snapshot(runtime_keys)
            snap_abs = twitter_plugin.PLUGIN.platform_scraper.resolve_credential_snapshot(
                {"twitter": str(home_cookie)},
            )
            self.assertIsNotNone(snap_tilde)
            self.assertIsNotNone(snap_abs)
            self.assertEqual(snap_tilde.identity, snap_abs.identity)
            self.assertEqual(snap_tilde.credential, ACCOUNT_A)

            search_a = service.run_search_web(
                {"query": "m04", "sources": ["twitter"], "count": 1},
                state_store=self.store,
                config=config,
            )
            self.assertEqual(search_a["errors"], [])
            self.assertIn("Account Alpha", search_a["scrapes"][0]["markdown"])
            self.assertNotIn("TRAP", search_a["scrapes"][0]["markdown"])

            scrape_a = service.run_scrape(
                {"url": self.url, "use_state": False, "output": "json"},
                config=config,
            )
            self.assertNotIn("error", scrape_a["result"])
            self.assertIn("Account Alpha", scrape_a["result"]["markdown"])
            self.assertNotIn("TRAP", scrape_a["result"]["markdown"])

            # Direct fetch with ~/ caches Account A; equivalent absolute path hits the same H02 cache.
            fetch_a = service.run_fetch_source(
                {"url": self.url},
                state_store=self.store,
                config=config,
            )
            self.assertFalse(fetch_a["cache_hit"])
            self.assertIn("Account Alpha", fetch_a["body"])

            fetch_a_abs = service.run_fetch_source(
                {"url": self.url},
                state_store=self.store,
                keys={"twitter": str(home_cookie)},
                config={},
            )
            self.assertTrue(fetch_a_abs["cache_hit"])
            self.assertIn("Account Alpha", fetch_a_abs["body"])

            # 2) Rotate HOME file in place to Account B (cwd trap still holds ACCOUNT_TRAP).
            self._write_json(home_cookie, ACCOUNT_B)

            status_b = twitter_session_status(config)
            self.assertTrue(status_b["configured"])
            self.assertEqual(status_b["auth_token_fp"], key_fingerprint(ACCOUNT_B["auth_token"]))

            fetch_b = service.run_fetch_source(
                {"url": self.url},
                state_store=self.store,
                config=config,
            )
            self.assertFalse(fetch_b["cache_hit"])
            self.assertIn("Account Bravo", fetch_b["body"])
            self.assertNotIn("Account Alpha", fetch_b["body"])
            self.assertNotIn("TRAP", fetch_b["body"])

            search_b = service.run_search_web(
                {"query": "m04", "sources": ["twitter"], "count": 1},
                state_store=self.store,
                config=config,
            )
            self.assertEqual(search_b["errors"], [])
            self.assertIn("Account Bravo", search_b["scrapes"][0]["markdown"])
            self.assertNotIn("TRAP", search_b["scrapes"][0]["markdown"])

            # 3) Delete HOME file while cwd/~/... trap still exists: all paths must report missing.
            home_cookie.unlink()

            status_missing = twitter_session_status(config)
            self.assertFalse(status_missing["configured"])
            self.assertEqual(status_missing["source"], expected_source)
            self.assertEqual(status_missing["status"], "missing")
            self.assertEqual(status_missing["path_display"], os.path.join("~", rel_name))

            self.assertIsNone(
                twitter_plugin.PLUGIN.platform_scraper.resolve_credential_snapshot(
                    runtime.load_runtime_keys(config),
                ),
            )

            search_missing = service.run_search_web(
                {"query": "m04", "sources": ["twitter"], "count": 1},
                state_store=self.store,
                config=config,
            )
            self.assertEqual(search_missing["results"], [])
            self.assertEqual(len(search_missing["errors"]), 1)
            self.assertEqual(search_missing["errors"][0]["source"], "twitter")
            self.assertIn("cookies file not found", search_missing["errors"][0]["error"])

            direct_search_missing = search_twitter("m04", count=1, cookies=tilde_ref, timeout=5)
            self.assertEqual(len(direct_search_missing), 1)
            self.assertEqual(direct_search_missing[0].get("error_type"), "missing_key")
            self.assertIn("cookies file not found", direct_search_missing[0]["error"])

            scrape_missing = service.run_scrape(
                {"url": self.url, "use_state": False},
                config=config,
            )
            self.assertIn("cookies file not found", scrape_missing["result"]["error"])

            with self.assertRaisesRegex(ValueError, "cookies file not found") as raised:
                service.run_fetch_source(
                    {"url": self.url},
                    state_store=self.store,
                    config=config,
                )

            with self.assertRaises(TwitterCookiesMissing) as direct_missing:
                load_twitter_cookies(tilde_ref)
            self.assertIn(os.path.join("~", rel_name), str(direct_missing.exception))

        self.assertNotIn(ACCOUNT_TRAP["auth_token"], api.search_calls)
        self.assertNotIn(ACCOUNT_TRAP["auth_token"], [tok for _, tok in api.detail_calls])
        self._assert_no_secrets_or_home(
            status_a, status_b, status_missing,
            search_a, search_b, search_missing,
            scrape_a, scrape_missing,
            fetch_a, fetch_b, raised.exception, direct_missing.exception,
        )

    def test_config_tilde_path_consistent_across_status_search_scrape_and_cache_with_cwd_trap(self):
        self._exercise_source_lifecycle(
            rel_name="config-cookies.json",
            expected_source="settings",
            config={"twitter_cookies_path": "~/config-cookies.json"},
        )

    def test_env_tilde_path_consistent_across_status_search_scrape_and_cache_with_cwd_trap(self):
        self._exercise_source_lifecycle(
            rel_name="env-cookies.json",
            expected_source="env",
            config={},
            env_updates={"TWITTER_COOKIES_PATH": "~/env-cookies.json"},
        )

    def test_keys_file_twitter_tilde_path_consistent_with_cwd_trap(self):
        self._exercise_source_lifecycle(
            rel_name="keys-cookies.json",
            expected_source="keys_file",
            config={},
            keys_file_payload={"twitter": "~/keys-cookies.json"},
        )

    def test_keys_file_twitter_cookies_alias_tilde_path_consistent_with_cwd_trap(self):
        self._exercise_source_lifecycle(
            rel_name="keys-alias-cookies.json",
            expected_source="keys_file",
            config={},
            keys_file_payload={"twitter_cookies": "~/keys-alias-cookies.json"},
        )

    def test_direct_search_scrape_and_pathlike_expand_tilde_and_ignore_cwd_trap(self):
        home_cookie = self.home / "direct-cookies.json"
        self._write_json(home_cookie, ACCOUNT_A)
        self._plant_cwd_trap("direct-cookies.json", ACCOUNT_TRAP)

        api = _SessionAwareXKit()
        with api.patched():
            self.assertEqual(load_twitter_cookies("~/direct-cookies.json"), ACCOUNT_A)
            self.assertEqual(load_twitter_cookies(Path("~/direct-cookies.json")), ACCOUNT_A)

            rows = search_twitter("m04", count=1, cookies="~/direct-cookies.json", timeout=5)
            self.assertEqual(len(rows), 1)
            self.assertNotIn("error", rows[0])
            self.assertIn("Account Alpha", rows[0]["title"])

            scraped = scrape_url_twitter(self.url, cookies="~/direct-cookies.json", timeout=5)
            self.assertNotIn("error", scraped)
            self.assertIn("Account Alpha", scraped["markdown"])

        self.assertEqual(api.search_calls, [ACCOUNT_A["auth_token"]])
        self.assertEqual(api.detail_calls, [("4041", ACCOUNT_A["auth_token"])])

    def test_priority_order_and_whitespace_handling_stay_consistent(self):
        self._write_json(self.home / "env.json", ACCOUNT_A)
        self._write_json(self.home / "cfg.json", ACCOUNT_B)
        self._write_json(self.home / "keys.json", ACCOUNT_C)
        self._plant_cwd_trap("env.json", ACCOUNT_TRAP)
        self._plant_cwd_trap("cfg.json", ACCOUNT_TRAP)
        self._plant_cwd_trap("keys.json", ACCOUNT_TRAP)
        write_keys_file_atomic(self.keys_path, {"twitter": "~/keys.json"})

        api = _SessionAwareXKit()
        with api.patched():
            # env > settings > keys.json (with surrounding whitespace tolerated)
            with mock.patch.dict(os.environ, {"TWITTER_COOKIES_PATH": "  ~/env.json  "}):
                cfg = {"twitter_cookies_path": " ~/cfg.json "}
                status = twitter_session_status(cfg)
                self.assertEqual(status["source"], "env")
                self.assertEqual(status["auth_token_fp"], key_fingerprint(ACCOUNT_A["auth_token"]))
                fetched = service.run_fetch_source({"url": self.url}, state_store=self.store, config=cfg)
                self.assertIn("Account Alpha", fetched["body"])
                searched = service.run_search_web(
                    {"query": "p", "sources": ["twitter"], "count": 1},
                    state_store=self.store,
                    config=cfg,
                )
                self.assertIn("Account Alpha", searched["scrapes"][0]["markdown"])

            # whitespace-only env falls through to settings consistently
            with mock.patch.dict(os.environ, {"TWITTER_COOKIES_PATH": "   "}):
                cfg = {"twitter_cookies_path": " ~/cfg.json "}
                status = twitter_session_status(cfg)
                self.assertEqual(status["source"], "settings")
                self.assertEqual(status["auth_token_fp"], key_fingerprint(ACCOUNT_B["auth_token"]))
                fetched = service.run_fetch_source({"url": self.url}, state_store=self.store, config=cfg)
                self.assertIn("Account Bravo", fetched["body"])
                searched = service.run_search_web(
                    {"query": "p", "sources": ["twitter"], "count": 1},
                    state_store=self.store,
                    config=cfg,
                )
                self.assertIn("Account Bravo", searched["scrapes"][0]["markdown"])

            # whitespace-only settings falls through to keys.json consistently
            with mock.patch.dict(os.environ, {"TWITTER_COOKIES_PATH": "   "}):
                cfg = {"twitter_cookies_path": "   "}
                status = twitter_session_status(cfg)
                self.assertEqual(status["source"], "keys_file")
                self.assertEqual(status["auth_token_fp"], key_fingerprint(ACCOUNT_C["auth_token"]))
                fetched = service.run_fetch_source({"url": self.url}, state_store=self.store, config=cfg)
                self.assertIn("Account Charlie", fetched["body"])

            # explicit keys lookup order: twitter_cookies_path > twitter > twitter_cookies
            explicit_keys = {
                "twitter_cookies_path": "~/env.json",
                "twitter": "~/cfg.json",
                "twitter_cookies": "~/keys.json",
            }
            searched_explicit = service.run_search_web(
                {"query": "p", "sources": ["twitter"], "count": 1},
                state_store=self.store,
                keys=explicit_keys,
                config={},
            )
            self.assertEqual(searched_explicit["errors"], [])
            self.assertIn("Account Alpha", searched_explicit["scrapes"][0]["markdown"])
            self.assertEqual(api.search_calls[-1], ACCOUNT_A["auth_token"])

    def test_preserves_default_path_inline_objects_and_single_snapshot_toctou_with_tilde(self):
        # 1) Empty dict bypass and inline dict/list objects remain intact.
        self.assertEqual(load_twitter_cookies({}), {})
        self.assertEqual(load_twitter_cookies(dict(ACCOUNT_A)), ACCOUNT_A)
        self.assertEqual(
            load_twitter_cookies([
                {"name": "auth_token", "value": ACCOUNT_A["auth_token"], "domain": ".x.com"},
                {"name": "ct0", "value": ACCOUNT_A["ct0"], "domain": ".x.com"},
            ]),
            ACCOUNT_A,
        )

        # 2) Default ~/.mcp-twikit/cookies.json fallback ignores cwd/~/.mcp-twikit/cookies.json trap.
        default_cookie = self.home / ".mcp-twikit" / "cookies.json"
        self._write_json(default_cookie, ACCOUNT_A)
        self._plant_cwd_trap(".mcp-twikit/cookies.json", ACCOUNT_TRAP)
        self.assertEqual(load_twitter_cookies(""), ACCOUNT_A)

        # 3) Single-read H02 snapshot prevents TOCTOU cache poisoning when using an explicit ~/ path.
        toctou_rel = "toctou-cookies.json"
        toctou_file = self.home / toctou_rel
        self._write_json(toctou_file, ACCOUNT_A)
        self._plant_cwd_trap(toctou_rel, ACCOUNT_TRAP)
        cfg = {"twitter_cookies_path": f"~/{toctou_rel}"}
        cfg_before = dict(cfg)

        api = _SessionAwareXKit()
        orig_run_scrape_raw = fetch_mod.run_scrape_raw
        switched = False

        def switch_a_to_b_on_entry(*args, **kwargs):
            nonlocal switched
            if not switched:
                switched = True
                self._write_json(toctou_file, ACCOUNT_B)
            return orig_run_scrape_raw(*args, **kwargs)

        with (
            api.patched(),
            mock.patch.object(fetch_mod, "run_scrape_raw", side_effect=switch_a_to_b_on_entry),
        ):
            first = service.run_fetch_source({"url": self.url}, state_store=self.store, config=cfg)
            self.assertTrue(switched)
            self.assertFalse(first["cache_hit"])
            self.assertIn("Account Alpha", first["body"])
            self.assertNotIn("Account Bravo", first["body"])

            # Restore Account A -> cache hit returns Account A.
            self._write_json(toctou_file, ACCOUNT_A)
            second = service.run_fetch_source({"url": self.url}, state_store=self.store, config=cfg)
            self.assertTrue(second["cache_hit"])
            self.assertIn("Account Alpha", second["body"])

            # Switch to Account B -> cache miss fetches Account B.
            self._write_json(toctou_file, ACCOUNT_B)
            third = service.run_fetch_source({"url": self.url}, state_store=self.store, config=cfg)
            self.assertFalse(third["cache_hit"])
            self.assertIn("Account Bravo", third["body"])

        self.assertEqual(cfg, cfg_before)
        self.assertEqual(
            api.detail_calls,
            [("4041", ACCOUNT_A["auth_token"]), ("4041", ACCOUNT_B["auth_token"])],
        )
        self._assert_no_secrets_or_home(first, second, third)


if __name__ == "__main__":
    unittest.main()
