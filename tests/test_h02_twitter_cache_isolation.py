"""Offline regression tests for H02: isolate X detail cache by effective login session."""
from __future__ import annotations

import hashlib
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
from multi_search_mcp.src.scrape import fetch as fetch_mod
from multi_search_mcp.src.scrape import stage as scrape_stage
from multi_search_mcp.src.search.search_runner import ProviderSpec
from multi_search_mcp.src.state.content_store import ContentStore
from multi_search_mcp.src.state.source_registry import SourceRegistry
from multi_search_mcp.src.state.state_store import StateStore
from multi_search_mcp.src.support.concurrency import BoundedDaemonExecutor


ACCOUNT_A = {"auth_token": "synth-auth-token-account-alpha-001", "ct0": "synth-ct0-account-alpha-001"}
ACCOUNT_B = {"auth_token": "synth-auth-token-account-bravo-002", "ct0": "synth-ct0-account-bravo-002"}
ACCOUNT_C = {"auth_token": "synth-auth-token-account-charlie-003", "ct0": "synth-ct0-account-charlie-003"}
ALL_SECRETS = (
    ACCOUNT_A["auth_token"], ACCOUNT_A["ct0"],
    ACCOUNT_B["auth_token"], ACCOUNT_B["ct0"],
    ACCOUNT_C["auth_token"], ACCOUNT_C["ct0"],
)


def _tweet(tweet_id: str, text: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=tweet_id,
        text=text,
        full_text=text,
        user=SimpleNamespace(screen_name="fixture"),
        favorite_count=3,
        retweet_count=1,
        reply_count=0,
        replies=[],
    )


class _SessionAwareXKitFixture:
    """Fake XKit client returning session-dependent bodies without network I/O."""

    def __init__(self) -> None:
        self.detail_calls: list[tuple[str, str]] = []
        self.search_calls: list[str] = []
        self.bodies_by_token = {
            ACCOUNT_A["auth_token"]: "Body visible only to account Alpha",
            ACCOUNT_B["auth_token"]: "Body visible only to account Bravo",
            ACCOUNT_C["auth_token"]: "Body visible only to account Charlie",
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
                label = fixture.bodies_by_token.get(self._token, "Unknown session")
                return [_tweet("101", f"Search excerpt ({label})")][:count]

            async def get_tweet_by_id(self, tweet_id):
                fixture.detail_calls.append((tweet_id, self._token))
                body = fixture.bodies_by_token.get(self._token, f"Unknown session body ({self._token})")
                return _tweet(tweet_id, f"{body} [tweet {tweet_id}]")

        return Client()

    def patched(self):
        return mock.patch.dict(sys.modules, {"xkit": SimpleNamespace(Client=self.client)})


class H02TwitterCacheIsolationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        env_patch = mock.patch.dict(
            os.environ,
            {
                "HOME": str(self.home),
                "USERPROFILE": str(self.home),
                "TWITTER_COOKIES_PATH": "",
            },
        )
        env_patch.start()
        self.addCleanup(env_patch.stop)

        scrape_pool = BoundedDaemonExecutor(
            max_workers=4, thread_name_prefix="test-h02-fetch",
        )
        pool_patch = mock.patch.object(scrape_stage, "_SCRAPE_POOL", scrape_pool)
        pool_patch.start()
        self.addCleanup(pool_patch.stop)
        self.addCleanup(scrape_pool.shutdown, wait=True)

        self.store = StateStore(self.root / "state.sqlite")
        self.url = "https://x.com/fixture/status/101"

    def _assert_no_secrets_persisted(self, *extra_values: object) -> None:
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
        if extra_values:
            dump += "\n" + "\n".join(str(item) for item in extra_values)
        for secret in ALL_SECRETS:
            self.assertNotIn(secret, dump)

    def test_direct_x_url_rotates_and_deletes_cookie_object_without_reusing_old_session(self):
        api = _SessionAwareXKitFixture()
        with api.patched():
            first = service.run_fetch_source(
                {"url": self.url},
                state_store=self.store,
                keys={"twitter": dict(ACCOUNT_A)},
                config={},
            )
            self.assertFalse(first["cache_hit"])
            self.assertIn("account Alpha", first["body"])

            # Switching to Account B must miss cache and fetch Account B's body.
            second = service.run_fetch_source(
                {"url": self.url},
                state_store=self.store,
                keys={"twitter": dict(ACCOUNT_B)},
                config={},
            )
            self.assertFalse(second["cache_hit"])
            self.assertIn("account Bravo", second["body"])
            self.assertNotIn("account Alpha", second["body"])

            # Deleting cookies must not return Account A or B's cached body.
            with self.assertRaisesRegex(ValueError, "cookies file not found") as raised:
                service.run_fetch_source(
                    {"url": self.url},
                    state_store=self.store,
                    keys={},
                    config={},
                )

        self.assertEqual(
            api.detail_calls,
            [("101", ACCOUNT_A["auth_token"]), ("101", ACCOUNT_B["auth_token"])],
        )
        self._assert_no_secrets_persisted(first, second, raised.exception)

    def test_non_twitter_search_source_isolates_x_cache_by_effective_session(self):
        api = _SessionAwareXKitFixture()
        exa_provider = ProviderSpec(
            name="exa",
            public_name="exa",
            key_required=False,
            call=lambda *_args: [{
                "source": "exa",
                "url": self.url,
                "title": "X post found via Exa",
                "description": "excerpt",
                "content_kind": "excerpt",
            }],
        )
        with api.patched():
            first = service.run_search_web(
                {"query": "x post", "sources": ["exa"], "count": 1},
                providers={"exa": exa_provider},
                state_store=self.store,
                keys={"twitter": dict(ACCOUNT_A)},
                config={},
            )
            self.assertEqual(first["errors"], [])
            self.assertEqual(first["scrapes"][0]["via"], "twitter")
            self.assertIn("account Alpha", first["scrapes"][0]["markdown"])

            # Same source + same X session reuses cache without calling XKit again.
            second = service.run_search_web(
                {"query": "x post", "sources": ["exa"], "count": 1},
                providers={"exa": exa_provider},
                state_store=self.store,
                keys={"twitter": dict(ACCOUNT_A)},
                config={},
            )
            self.assertEqual(second["errors"], [])
            self.assertEqual(second["scrapes"][0]["via"], "content-store")
            self.assertIn("account Alpha", second["scrapes"][0]["markdown"])

            # Same non-Twitter source + different X account must miss cache.
            third = service.run_search_web(
                {"query": "x post", "sources": ["exa"], "count": 1},
                providers={"exa": exa_provider},
                state_store=self.store,
                keys={"twitter": dict(ACCOUNT_B)},
                config={},
            )
            self.assertEqual(third["errors"], [])
            self.assertEqual(third["scrapes"][0]["via"], "twitter")
            self.assertIn("account Bravo", third["scrapes"][0]["markdown"])
            self.assertNotIn("account Alpha", third["scrapes"][0]["markdown"])

            # Same non-Twitter source + deleted cookies must fail instead of returning old body.
            fourth = service.run_search_web(
                {"query": "x post", "sources": ["exa"], "count": 1},
                providers={"exa": exa_provider},
                state_store=self.store,
                keys={},
                config={},
            )
            self.assertEqual(len(fourth["errors"]), 1)
            self.assertIn("cookies file not found", fourth["errors"][0]["error"])
            self.assertFalse(fourth["results"][0]["body_available"])

        self.assertEqual(
            api.detail_calls,
            [("101", ACCOUNT_A["auth_token"]), ("101", ACCOUNT_B["auth_token"])],
        )
        self._assert_no_secrets_persisted(first, second, third, fourth)

    def test_in_place_cookie_file_overwrite_and_deletion_invalidate_direct_and_twitter_caches(self):
        cookie_file = self.root / "twitter-cookies.json"
        cookie_file.write_text(json.dumps(ACCOUNT_A), encoding="utf-8")
        api = _SessionAwareXKitFixture()

        with api.patched():
            # Load via the real config -> runtime.load_runtime_keys path (keys=None).
            cfg = {"twitter_cookies_path": str(cookie_file)}
            direct_a = service.run_fetch_source(
                {"url": self.url},
                state_store=self.store,
                config=cfg,
            )
            self.assertFalse(direct_a["cache_hit"])
            self.assertIn("account Alpha", direct_a["body"])

            # Same file unchanged -> normal cache hit.
            direct_a_hit = service.run_fetch_source(
                {"url": self.url},
                state_store=self.store,
                config=cfg,
            )
            self.assertTrue(direct_a_hit["cache_hit"])
            self.assertIn("account Alpha", direct_a_hit["body"])

            # Twitter search source with same cookie file path.
            search_a = service.run_search_web(
                {"query": "alpha", "sources": ["twitter"], "count": 1},
                state_store=self.store,
                config=cfg,
            )
            self.assertEqual(search_a["errors"], [])
            self.assertIn("account Alpha", search_a["scrapes"][0]["markdown"])

            # Overwrite the exact same file path in place with Account B.
            cookie_file.write_text(json.dumps(ACCOUNT_B), encoding="utf-8")

            direct_b = service.run_fetch_source(
                {"url": self.url},
                state_store=self.store,
                config=cfg,
            )
            self.assertFalse(direct_b["cache_hit"])
            self.assertIn("account Bravo", direct_b["body"])
            self.assertNotIn("account Alpha", direct_b["body"])

            search_b = service.run_search_web(
                {"query": "alpha", "sources": ["twitter"], "count": 1},
                state_store=self.store,
                config=cfg,
            )
            self.assertEqual(search_b["errors"], [])
            self.assertEqual(search_b["scrapes"][0]["via"], "twitter")
            self.assertIn("account Bravo", search_b["scrapes"][0]["markdown"])
            self.assertNotIn("account Alpha", search_b["scrapes"][0]["markdown"])

            # Overwrite with corrupt/incomplete file -> unreliable identity, must not reuse.
            cookie_file.write_text('{"auth_token": "only-one-field"}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "missing required credentials"):
                service.run_fetch_source(
                    {"url": self.url},
                    state_store=self.store,
                    config=cfg,
                )

            # Delete file at the same path -> must not reuse Account A or B.
            cookie_file.unlink()
            with self.assertRaisesRegex(ValueError, "cookies file not found"):
                service.run_fetch_source(
                    {"url": self.url},
                    state_store=self.store,
                    config=cfg,
                )

        self.assertEqual(
            api.detail_calls,
            [
                ("101", ACCOUNT_A["auth_token"]),
                ("101", ACCOUNT_A["auth_token"]),
                ("101", ACCOUNT_B["auth_token"]),
                ("101", ACCOUNT_B["auth_token"]),
            ],
        )
        self._assert_no_secrets_persisted(direct_a, direct_b, search_a, search_b)

    def test_unreliable_identity_never_reuses_or_publishes_shared_url_cache(self):
        calls = []

        def fake_scraper(url, **_kwargs):
            calls.append(url)
            return {"url": url, "markdown": f"unauthenticated fetch #{len(calls)}", "via": "twitter"}

        first = service.run_fetch_source(
            {"url": self.url},
            state_store=self.store,
            scraper=fake_scraper,
            keys={},
            config={},
        )
        second = service.run_fetch_source(
            {"url": self.url},
            state_store=self.store,
            scraper=fake_scraper,
            keys={},
            config={},
        )
        self.assertFalse(first["cache_hit"])
        self.assertFalse(second["cache_hit"])
        self.assertEqual(len(calls), 2)
        # Explicit read_source on the returned source_id still works.
        read_first = service.run_read_source(
            {"source_id": first["source_id"]},
            state_store=self.store,
        )
        self.assertEqual(read_first["content"], "unauthenticated fetch #1")
        # Stored row must not carry a reusable cache_scope.
        self.assertEqual(ContentStore(self.store).get(first["source_id"])["cache_scope"], "")

    def test_same_normalized_identity_reuses_across_formats_key_names_and_unrelated_rotations(self):
        api = _SessionAwareXKitFixture()
        cookie_list_file = self.root / "browser-export.json"
        cookie_list_file.write_text(
            json.dumps({
                "cookies": [
                    {"name": "unrelated", "value": "ignored", "domain": ".example.com"},
                    {"name": "auth_token", "value": ACCOUNT_A["auth_token"], "domain": ".x.com"},
                    {"name": "ct0", "value": ACCOUNT_A["ct0"], "domain": ".twitter.com"},
                ]
            }),
            encoding="utf-8",
        )
        with api.patched():
            first = service.run_fetch_source(
                {"url": self.url},
                state_store=self.store,
                keys={"twitter": dict(ACCOUNT_A), "exa": "exa-key-1"},
                config={},
            )
            self.assertFalse(first["cache_hit"])

            # Reordered dict + unrelated key rotation + different generic backend -> cache hit.
            second = service.run_fetch_source(
                {"url": self.url, "backends": ["exa"]},
                state_store=self.store,
                keys={
                    "twitter_cookies": {"ct0": ACCOUNT_A["ct0"], "auth_token": ACCOUNT_A["auth_token"]},
                    "exa": "exa-key-2",
                },
                config={},
            )
            self.assertTrue(second["cache_hit"])
            self.assertEqual(second["body"], first["body"])

            # Browser-exported wrapped list file resolving to the exact same normalized cookies -> cache hit.
            third = service.run_fetch_source(
                {"url": self.url},
                state_store=self.store,
                keys={"twitter_cookies_path": str(cookie_list_file)},
                config={},
            )
            self.assertTrue(third["cache_hit"])
            self.assertEqual(third["body"], first["body"])

        self.assertEqual(api.detail_calls, [("101", ACCOUNT_A["auth_token"])])
        self._assert_no_secrets_persisted(first, second, third)

    def test_legacy_pre_h02_twitter_detail_cache_is_not_reused_by_new_requests(self):
        # Seed a legacy pre-H02 cache row produced by direct URL fetch (keys={}).
        legacy_digest = hashlib.sha256(json.dumps({
            "providers": ["direct"],
            "backends": ["jina_key", "jina_anon", "exa", "tavily", "firecrawl_key", "firecrawl_anon"],
            "keys": {},
        }, sort_keys=True).encode("utf-8")).hexdigest()
        legacy_scope = twitter_plugin.PLUGIN.platform_scraper.cache_scope_prefix + legacy_digest
        SourceRegistry(self.store).register("resp_legacy", [{
            "source_id": "src_legacy_h02",
            "url": self.url,
            "canonical_url": self.url,
            "title": "Legacy X",
            "content": "",
            "content_kind": "metadata",
            "providers": ["direct"],
            "body_available": True,
        }])
        ContentStore(self.store).put(
            "src_legacy_h02",
            "Legacy unscoped Account Alpha body",
            canonical_url=self.url,
            cache_scope=legacy_scope,
        )

        api = _SessionAwareXKitFixture()
        with api.patched():
            # A new direct URL request under Account B must NOT reuse the legacy pre-H02 row.
            fresh = service.run_fetch_source(
                {"url": self.url},
                state_store=self.store,
                keys={"twitter": dict(ACCOUNT_B)},
                config={},
            )
            self.assertFalse(fresh["cache_hit"])
            self.assertIn("account Bravo", fresh["body"])
            self.assertNotIn("Legacy unscoped", fresh["body"])

            # A new direct URL request with deleted cookies must fail, not reuse the legacy row.
            with self.assertRaisesRegex(ValueError, "cookies file not found"):
                service.run_fetch_source(
                    {"url": self.url},
                    state_store=self.store,
                    keys={},
                    config={},
                )

            # Explicit historical read of the existing source_id remains available.
            hist_read = service.run_read_source(
                {"source_id": "src_legacy_h02"},
                state_store=self.store,
            )
            self.assertEqual(hist_read["content"], "Legacy unscoped Account Alpha body")

        self.assertEqual(api.detail_calls, [("101", ACCOUNT_B["auth_token"])])

    def test_explicit_historical_source_id_read_and_cross_source_isolation_preserved(self):
        api = _SessionAwareXKitFixture()
        exa_provider = ProviderSpec(
            name="exa",
            public_name="exa",
            key_required=False,
            call=lambda *_args: [{
                "source": "exa",
                "url": self.url,
                "title": "X via Exa",
                "description": "excerpt",
                "content_kind": "excerpt",
            }],
        )
        with api.patched():
            direct_a = service.run_fetch_source(
                {"url": self.url},
                state_store=self.store,
                keys={"twitter": dict(ACCOUNT_A)},
                config={},
            )
            sid_a = direct_a["source_id"]

            # Cross-source request (exa) with Account B must never return direct Account A's body.
            exa_b = service.run_search_web(
                {"query": "x post", "sources": ["exa"], "count": 1},
                providers={"exa": exa_provider},
                state_store=self.store,
                keys={"twitter": dict(ACCOUNT_B)},
                config={},
            )
            self.assertEqual(exa_b["errors"], [])
            self.assertIn("account Bravo", exa_b["scrapes"][0]["markdown"])
            self.assertNotIn("account Alpha", exa_b["scrapes"][0]["markdown"])

            # Explicit historical read by source_id stays intact after switching/deleting credentials.
            read_a = service.run_read_source(
                {"source_id": sid_a},
                state_store=self.store,
            )
            self.assertIn("account Alpha", read_a["content"])
            fetch_a_by_id = service.run_fetch_source(
                {"source_id": sid_a, "full_content": True},
                state_store=self.store,
                keys={},
                config={},
            )
            self.assertTrue(fetch_a_by_id["cache_hit"])
            self.assertIn("account Alpha", fetch_a_by_id["body"])

        self.assertEqual(
            api.detail_calls,
            [("101", ACCOUNT_A["auth_token"]), ("101", ACCOUNT_B["auth_token"])],
        )

    def test_env_cookie_path_override_and_default_fallback_file_isolation(self):
        default_dir = self.home / ".mcp-twikit"
        default_dir.mkdir(parents=True)
        default_cookie = default_dir / "cookies.json"
        default_cookie.write_text(json.dumps(ACCOUNT_A), encoding="utf-8")

        env_cookie = self.root / "env-cookies.json"
        env_cookie.write_text(json.dumps(ACCOUNT_C), encoding="utf-8")

        api = _SessionAwareXKitFixture()
        with api.patched():
            # No config or keys -> uses default ~/.mcp-twikit/cookies.json (Account A).
            first = service.run_fetch_source(
                {"url": self.url},
                state_store=self.store,
                config={},
            )
            self.assertFalse(first["cache_hit"])
            self.assertIn("account Alpha", first["body"])

            # Same default file -> hits cache.
            hit = service.run_fetch_source(
                {"url": self.url},
                state_store=self.store,
                config={},
            )
            self.assertTrue(hit["cache_hit"])

            # Env TWITTER_COOKIES_PATH overrides default file -> fetches Account C.
            with mock.patch.dict(os.environ, {"TWITTER_COOKIES_PATH": str(env_cookie)}):
                env_res = service.run_fetch_source(
                    {"url": self.url},
                    state_store=self.store,
                    config={},
                )
            self.assertFalse(env_res["cache_hit"])
            self.assertIn("account Charlie", env_res["body"])

            # Overwrite default file with Account B -> misses cache.
            default_cookie.write_text(json.dumps(ACCOUNT_B), encoding="utf-8")
            rotated = service.run_fetch_source(
                {"url": self.url},
                state_store=self.store,
                config={},
            )
            self.assertFalse(rotated["cache_hit"])
            self.assertIn("account Bravo", rotated["body"])

        self.assertEqual(
            api.detail_calls,
            [
                ("101", ACCOUNT_A["auth_token"]),
                ("101", ACCOUNT_C["auth_token"]),
                ("101", ACCOUNT_B["auth_token"]),
            ],
        )
        self._assert_no_secrets_persisted(first, env_res, rotated)

    def test_non_twitter_channel_cache_semantics_remain_unchanged(self):
        calls = []

        def fake_scraper(url, **_kwargs):
            calls.append(url)
            return {"url": url, "markdown": f"generic body #{len(calls)}", "via": "exa"}

        url = "https://example.com/ordinary"
        first = service.run_fetch_source(
            {"url": url, "backends": ["exa"]},
            state_store=self.store,
            scraper=fake_scraper,
            keys={"exa": "synthetic-exa-a"},
            config={},
        )
        same = service.run_fetch_source(
            {"url": url, "backends": ["exa"]},
            state_store=self.store,
            scraper=fake_scraper,
            keys={"exa": "synthetic-exa-a"},
            config={},
        )
        rotated = service.run_fetch_source(
            {"url": url, "backends": ["exa"]},
            state_store=self.store,
            scraper=fake_scraper,
            keys={"exa": "synthetic-exa-b"},
            config={},
        )
        self.assertFalse(first["cache_hit"])
        self.assertTrue(same["cache_hit"])
        self.assertFalse(rotated["cache_hit"])
        self.assertEqual(len(calls), 2)

    def test_expired_x_cache_refetches_even_for_same_identity(self):
        api = _SessionAwareXKitFixture()
        with api.patched():
            first = service.run_fetch_source(
                {"url": self.url},
                state_store=self.store,
                keys={"twitter": dict(ACCOUNT_A)},
                config={},
            )
            self.assertFalse(first["cache_hit"])
            with self.store.connect() as conn:
                conn.execute("UPDATE content_sources SET expires_at = '2000-01-01T00:00:00+00:00'")
            second = service.run_fetch_source(
                {"url": self.url},
                state_store=self.store,
                keys={"twitter": dict(ACCOUNT_A)},
                config={},
            )
            self.assertFalse(second["cache_hit"])
            self.assertIn("account Alpha", second["body"])
        self.assertEqual(
            api.detail_calls,
            [("101", ACCOUNT_A["auth_token"]), ("101", ACCOUNT_A["auth_token"])],
        )

    def _assert_toctou_snapshot_consistency(
        self,
        cookie_file: Path,
        *,
        config: dict,
        keys: dict | None = None,
    ) -> None:
        cookie_file.parent.mkdir(parents=True, exist_ok=True)
        cookie_file.write_text(json.dumps(ACCOUNT_A), encoding="utf-8")
        config_before = json.loads(json.dumps(config))
        keys_before = json.loads(json.dumps(keys)) if keys is not None else None

        api = _SessionAwareXKitFixture()
        orig_run_scrape_raw = fetch_mod.run_scrape_raw
        switched = False

        def switch_a_to_b_on_entry(*args, **kwargs):
            nonlocal switched
            if not switched:
                switched = True
                cookie_file.write_text(json.dumps(ACCOUNT_B), encoding="utf-8")
            return orig_run_scrape_raw(*args, **kwargs)

        with (
            api.patched(),
            mock.patch.object(fetch_mod, "run_scrape_raw", side_effect=switch_a_to_b_on_entry),
        ):
            first = service.run_fetch_source(
                {"url": self.url},
                state_store=self.store,
                keys=keys,
                config=config,
            )
            self.assertTrue(switched)
            self.assertFalse(first["cache_hit"])
            self.assertIn("account Alpha", first["body"])
            self.assertNotIn("account Bravo", first["body"])

            # Restore file back to Account A and issue a new request for the same URL:
            # cache hit must return Account A's body, never Account B's.
            cookie_file.write_text(json.dumps(ACCOUNT_A), encoding="utf-8")
            second = service.run_fetch_source(
                {"url": self.url},
                state_store=self.store,
                keys=keys,
                config=config,
            )
            self.assertTrue(second["cache_hit"])
            self.assertIn("account Alpha", second["body"])
            self.assertNotIn("account Bravo", second["body"])

            # Switching to Account B on a fresh request must miss cache and fetch Account B.
            cookie_file.write_text(json.dumps(ACCOUNT_B), encoding="utf-8")
            third = service.run_fetch_source(
                {"url": self.url},
                state_store=self.store,
                keys=keys,
                config=config,
            )
            self.assertFalse(third["cache_hit"])
            self.assertIn("account Bravo", third["body"])
            self.assertNotIn("account Alpha", third["body"])

        self.assertEqual(
            api.detail_calls,
            [("101", ACCOUNT_A["auth_token"]), ("101", ACCOUNT_B["auth_token"])],
        )
        self.assertEqual(config, config_before)
        if keys is not None:
            self.assertEqual(keys, keys_before)
        self._assert_no_secrets_persisted(first, second, third)

    def test_explicit_cookie_path_snapshot_prevents_toctou_cache_poisoning(self):
        cookie_file = self.root / "explicit-toctou-cookies.json"
        self._assert_toctou_snapshot_consistency(
            cookie_file,
            config={"twitter_cookies_path": str(cookie_file)},
        )

    def test_default_cookie_file_snapshot_prevents_toctou_cache_poisoning(self):
        default_cookie = self.home / ".mcp-twikit" / "cookies.json"
        self._assert_toctou_snapshot_consistency(
            default_cookie,
            config={},
        )

    def test_explicit_keys_path_priority_uses_snapshot_without_reread_or_mutation(self):
        cookie_file = self.root / "priority-toctou-cookies.json"
        caller_keys = {
            "twitter_cookies_path": str(cookie_file),
            "twitter": dict(ACCOUNT_C),
        }
        self._assert_toctou_snapshot_consistency(
            cookie_file,
            config={},
            keys=caller_keys,
        )
        snapshot = twitter_plugin.PLUGIN.platform_scraper.resolve_credential_snapshot(caller_keys)
        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot.credential, ACCOUNT_B)
        self.assertNotIn(ACCOUNT_B["auth_token"], repr(snapshot))
        self.assertNotIn(ACCOUNT_B["ct0"], repr(snapshot))

    def test_missing_cookie_at_scope_time_never_publishes_reusable_cache_if_file_appears_later(self):
        cookie_file = self.root / "late-appear-cookies.json"
        cfg = {"twitter_cookies_path": str(cookie_file)}
        api = _SessionAwareXKitFixture()
        orig_run_scrape_raw = fetch_mod.run_scrape_raw

        def create_b_on_entry(*args, **kwargs):
            if not cookie_file.exists():
                cookie_file.write_text(json.dumps(ACCOUNT_B), encoding="utf-8")
            return orig_run_scrape_raw(*args, **kwargs)

        with (
            api.patched(),
            mock.patch.object(fetch_mod, "run_scrape_raw", side_effect=create_b_on_entry),
        ):
            first = service.run_fetch_source(
                {"url": self.url},
                state_store=self.store,
                config=cfg,
            )
            self.assertFalse(first["cache_hit"])
            self.assertIn("account Bravo", first["body"])
            self.assertEqual(ContentStore(self.store).get(first["source_id"])["cache_scope"], "")

            # Subsequent request with Account B must not hit the unscoped row, and
            # explicit read_source on first["source_id"] stays readable.
            second = service.run_fetch_source(
                {"url": self.url},
                state_store=self.store,
                config=cfg,
            )
            self.assertFalse(second["cache_hit"])
            self.assertIn("account Bravo", second["body"])
            read_first = service.run_read_source(
                {"source_id": first["source_id"]},
                state_store=self.store,
            )
            self.assertIn("account Bravo", read_first["content"])

        self.assertEqual(
            api.detail_calls,
            [("101", ACCOUNT_B["auth_token"]), ("101", ACCOUNT_B["auth_token"])],
        )
        self._assert_no_secrets_persisted(first, second)


if __name__ == "__main__":
    unittest.main()
