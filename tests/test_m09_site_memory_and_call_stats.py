"""M09 offline regressions: legacy site-memory pin/cooldown merging and local-skip call stats."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from multi_search_mcp.src.plugins import usage_store
from multi_search_mcp.src.scrape import scrape
from multi_search_mcp.src.scrape.fetch import run_fetch_source
from multi_search_mcp.src.scrape.service import run_scrape_raw
from multi_search_mcp.src.state.key_state import KeyOutcome, SQLiteKeyManager
from multi_search_mcp.src.state.operations import set_site_scraper_preference
from multi_search_mcp.src.state.site_memory import ScrapeAttempt, SiteScraperMemory
from multi_search_mcp.src.state.state_store import StateStore
from multi_search_mcp.src.support import debug_log
from multi_search_mcp.src.support.requests import FetchSourceRequest, ScrapeRequest


URL = "https://example.com/article"
CHAIN = ["jina_key", "jina_anon", "exa", "tavily", "firecrawl_key", "firecrawl_anon"]
QUOTA_OUTCOME = KeyOutcome(False, True, "quota_exhausted", "Firecrawl: HTTP 402 quota exhausted")


class M09SiteMemoryMergeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="m09-memory-")
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        env = mock.patch.dict(os.environ, {"HOME": str(self.home), "USERPROFILE": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        self.store = StateStore(self.home / "state.sqlite")
        self.memory = SiteScraperMemory(self.store)
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        now_patch = mock.patch("multi_search_mcp.src.state.site_memory._now", side_effect=lambda: self.now)
        now_patch.start()
        self.addCleanup(now_patch.stop)

    def test_ordinary_channel_history_does_not_shadow_legacy_provider_pin(self):
        set_site_scraper_preference("example.com", "firecrawl", priority=0, store=self.store)
        self.memory.record_attempt(ScrapeAttempt(URL, "firecrawl_key", True, content_length=800))

        order = self.memory.reorder_backends(URL, CHAIN)
        self.assertEqual(order[:2], ["firecrawl_key", "firecrawl_anon"])

    def test_legacy_provider_pin_survives_repeated_channel_scrapes(self):
        set_site_scraper_preference(URL, "firecrawl", priority=0, store=self.store)
        calls = []

        def fake_firecrawl(url, key="", **_kwargs):
            calls.append(("firecrawl", key))
            return {"url": url, "markdown": f"body via {key or 'anon'}"}

        def fake_jina(url, key="", **_kwargs):
            calls.append(("jina", key))
            return {"url": url, "markdown": "jina body"}

        with (
            mock.patch.object(scrape, "_jina_anonymous_cooling_down", return_value=False),
            mock.patch.object(scrape, "scrape_url_firecrawl", side_effect=fake_firecrawl),
            mock.patch.object(scrape, "scrape_url_jina", side_effect=fake_jina),
        ):
            first, _, _ = run_scrape_raw(
                ScrapeRequest(url=URL, use_state=True),
                state_store=self.store,
                keys={"jina": "jk-1", "firecrawl": "fk-1"},
                config={"scrape_backends": ["jina_key", "jina_anon", "firecrawl_key", "firecrawl_anon"]},
            )
            second, _, _ = run_scrape_raw(
                ScrapeRequest(url=URL, use_state=True),
                state_store=self.store,
                keys={"jina": "jk-1", "firecrawl": "fk-1"},
                config={"scrape_backends": ["jina_key", "jina_anon", "firecrawl_key", "firecrawl_anon"]},
            )

        self.assertEqual(first["via"], "firecrawl")
        self.assertEqual(second["via"], "firecrawl")
        self.assertEqual(calls, [("firecrawl", "fk-1"), ("firecrawl", "fk-1")])

    def test_explicit_channel_repin_overrides_legacy_provider_priority(self):
        set_site_scraper_preference("example.com", "firecrawl", priority=0, store=self.store)
        self.memory.record_attempt(ScrapeAttempt(URL, "firecrawl_key", True, content_length=500))

        # Explicitly repin firecrawl_key behind exa while firecrawl_anon still inherits legacy 0.
        set_site_scraper_preference("example.com", "exa", priority=1, store=self.store)
        set_site_scraper_preference("example.com", "firecrawl_key", priority=2, store=self.store)
        self.assertEqual(
            self.memory.reorder_backends(URL, CHAIN)[:3],
            ["firecrawl_anon", "exa", "firecrawl_key"],
        )

        # Explicitly repinning jina_key with a higher priority (lower integer) moves it first.
        set_site_scraper_preference("example.com", "jina_key", priority=-1, store=self.store)
        self.assertEqual(
            self.memory.reorder_backends(URL, CHAIN)[:4],
            ["jina_key", "firecrawl_anon", "exa", "firecrawl_key"],
        )

    def test_updating_legacy_provider_priority_propagates_to_unpinned_channels(self):
        set_site_scraper_preference("example.com", "firecrawl", priority=0, store=self.store)
        self.memory.record_attempt(ScrapeAttempt(URL, "firecrawl_key", True, content_length=500))
        set_site_scraper_preference("example.com", "exa", priority=1, store=self.store)
        set_site_scraper_preference("example.com", "firecrawl", priority=5, store=self.store)

        order = self.memory.reorder_backends(URL, CHAIN)
        self.assertEqual(order[:3], ["exa", "firecrawl_key", "firecrawl_anon"])

    def test_ordinary_channel_history_does_not_shadow_legacy_provider_cooldown(self):
        self.memory.record_attempt(ScrapeAttempt(URL, "firecrawl", False, error_type="blocked", error_origin="target"))
        # Channel row without a cooldown (e.g. provider-side auth error or older history).
        self.memory.record_attempt(
            ScrapeAttempt(URL, "firecrawl_key", False, error_type="auth", error_origin="provider"),
        )

        order = self.memory.reorder_backends(URL, ["firecrawl_key", "firecrawl_anon", "exa"])
        self.assertEqual(order, ["exa", "firecrawl_key", "firecrawl_anon"])

    def test_channel_cooldown_demotes_only_that_channel_when_provider_not_cooling(self):
        self.memory.record_attempt(ScrapeAttempt(URL, "firecrawl", True, content_length=1000))
        self.memory.record_attempt(
            ScrapeAttempt(URL, "firecrawl_key", False, error_type="timeout", error_origin="target"),
        )

        order = self.memory.reorder_backends(URL, ["firecrawl_key", "firecrawl_anon", "exa"])
        self.assertEqual(order, ["firecrawl_anon", "exa", "firecrawl_key"])

        self.now += timedelta(hours=1, seconds=1)
        self.assertEqual(
            self.memory.reorder_backends(URL, ["firecrawl_key", "firecrawl_anon", "exa"]),
            ["firecrawl_key", "firecrawl_anon", "exa"],
        )

    def test_pins_outrank_cooldowns_across_provider_and_channel_rows(self):
        # Legacy provider pin still wins when the channel is in cooldown.
        set_site_scraper_preference("example.com", "firecrawl", priority=0, store=self.store)
        self.memory.record_attempt(
            ScrapeAttempt(URL, "firecrawl_key", False, error_type="blocked", error_origin="target"),
        )
        self.assertEqual(
            self.memory.reorder_backends(URL, ["exa", "firecrawl_key", "firecrawl_anon"]),
            ["firecrawl_key", "firecrawl_anon", "exa"],
        )

        # Explicit channel pin wins over legacy provider cooldown while unpinned sibling stays cooling.
        self.memory.reset("example.com")
        self.memory.record_attempt(
            ScrapeAttempt(URL, "jina", False, error_type="blocked", error_origin="target"),
        )
        set_site_scraper_preference("example.com", "jina_key", priority=0, store=self.store)
        self.assertEqual(
            self.memory.reorder_backends(URL, ["jina_anon", "exa", "jina_key"]),
            ["jina_key", "exa", "jina_anon"],
        )


class M09LocalSkipCallStatsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="m09-stats-")
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        env = mock.patch.dict(os.environ, {"HOME": str(self.home), "USERPROFILE": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        self.usage_path = self.home / ".multi-search" / "usage.sqlite"
        self.store = StateStore(self.home / "state.sqlite")
        self.manager = SQLiteKeyManager(self.store)

    def _daily(self):
        snapshot = usage_store.read_usage()
        self.assertIsNone(snapshot.usage_error)
        return snapshot.daily

    def test_jina_anonymous_cooldown_preserves_diagnostic_without_counting_usage(self):
        events = []
        with (
            mock.patch.object(scrape, "_jina_anonymous_cooling_down", return_value=True),
            mock.patch.object(scrape, "scrape_url_jina", side_effect=AssertionError("must not call jina")),
            mock.patch.object(debug_log, "event", side_effect=lambda name, **kw: events.append((name, kw))),
        ):
            result, _updates, _chars = run_scrape_raw(
                ScrapeRequest(url=URL, use_state=True),
                state_store=self.store,
                keys={},
                config={"scrape_backends": ["jina_anon"]},
            )

        self.assertEqual(result["error"], "Jina: anonymous rate limit cooldown active")
        self.assertEqual(result["via"], "jina")
        self.assertNotIn("_local_skip", result)
        self.assertFalse(self.usage_path.exists())
        attempt_events = [kw for name, kw in events if name == "scrape_attempt"]
        self.assertEqual(len(attempt_events), 1)
        self.assertEqual(attempt_events[0]["status"], "skipped")
        self.assertEqual(attempt_events[0]["error"], "Jina: anonymous rate limit cooldown active")

    def test_jina_anonymous_cooldown_fallback_counts_only_issued_backend(self):
        with (
            mock.patch.object(scrape, "_jina_anonymous_cooling_down", return_value=True),
            mock.patch.object(scrape, "scrape_url_jina", side_effect=AssertionError("must not call jina")),
            mock.patch.object(scrape, "scrape_url_firecrawl", return_value={"url": URL, "markdown": "fc body"}),
        ):
            result, _updates, _chars = run_scrape_raw(
                ScrapeRequest(url=URL, use_state=True),
                state_store=self.store,
                keys={},
                config={"scrape_backends": ["jina_anon", "firecrawl_anon"]},
            )

        self.assertEqual(result["markdown"], "fc body")
        self.assertEqual(
            [(row["provider"], row["purpose"], row["calls"], row["failures"]) for row in self._daily()],
            [("firecrawl", "scrape", 1, 0)],
        )

    def test_legacy_jina_cooldown_without_usable_key_does_not_count_usage(self):
        with (
            mock.patch.object(scrape, "_jina_anonymous_cooling_down", return_value=True),
            mock.patch.object(scrape, "scrape_url_jina", side_effect=AssertionError("must not call jina")),
        ):
            result, _updates, _chars = run_scrape_raw(
                ScrapeRequest(url=URL, use_state=True),
                state_store=self.store,
                keys={},
                config={"scrape_backends": ["jina"]},
            )

        self.assertEqual(result["error"], "Jina: anonymous rate limit cooldown active")
        self.assertFalse(self.usage_path.exists())

    def test_legacy_jina_cooldown_with_keyed_retry_counts_actual_keyed_request(self):
        with (
            mock.patch.object(scrape, "_jina_anonymous_cooling_down", return_value=True),
            mock.patch.object(scrape, "scrape_url_jina", return_value={"url": URL, "markdown": "paid body"}) as stub,
        ):
            result, _updates, _chars = run_scrape_raw(
                ScrapeRequest(url=URL, use_state=True),
                state_store=self.store,
                keys={"jina": "jk-1"},
                config={"scrape_backends": ["jina"]},
            )

        self.assertEqual(result["markdown"], "paid body")
        stub.assert_called_once()
        self.assertEqual(
            [(row["provider"], row["purpose"], row["calls"], row["failures"]) for row in self._daily()],
            [("jina", "scrape", 1, 0)],
        )

    def test_firecrawl_unavailable_keys_preserve_diagnostic_without_counting_usage(self):
        candidate = self.manager.candidates("firecrawl", "fk-exhausted")[0]
        self.manager.record_result("firecrawl", candidate, QUOTA_OUTCOME)

        for backend in ("firecrawl_key", "firecrawl"):
            with self.subTest(backend=backend):
                with mock.patch.object(
                    scrape, "scrape_url_firecrawl", side_effect=AssertionError("must not call firecrawl"),
                ):
                    result, _updates, _chars = run_scrape_raw(
                        ScrapeRequest(url=URL, use_state=True),
                        state_store=self.store,
                        keys={"firecrawl": ["fk-exhausted"]},
                        config={"scrape_backends": [backend]},
                    )
                self.assertEqual(result["error"], "Firecrawl: all configured keys are unavailable")
                self.assertEqual(result["via"], "firecrawl")
                self.assertNotIn("_local_skip", result)
                self.assertFalse(self.usage_path.exists())

    def test_firecrawl_unavailable_keys_fallback_counts_only_issued_request(self):
        candidate = self.manager.candidates("firecrawl", "fk-exhausted")[0]
        self.manager.record_result("firecrawl", candidate, QUOTA_OUTCOME)

        with (
            mock.patch.object(scrape, "_jina_anonymous_cooling_down", return_value=False),
            mock.patch.object(scrape, "scrape_url_firecrawl", side_effect=AssertionError("must not call firecrawl")),
            mock.patch.object(scrape, "scrape_url_jina", return_value={"url": URL, "error": "Jina: HTTP 500"}),
        ):
            result, _updates, _chars = run_scrape_raw(
                ScrapeRequest(url=URL, use_state=True),
                state_store=self.store,
                keys={"firecrawl": ["fk-exhausted"]},
                config={"scrape_backends": ["firecrawl_key", "jina_anon"]},
            )

        self.assertEqual(result["error"], "Jina: HTTP 500")
        self.assertEqual(
            [(row["provider"], row["purpose"], row["calls"], row["failures"]) for row in self._daily()],
            [("jina", "scrape", 1, 1)],
        )

    def test_actual_request_failure_and_success_still_count_normally(self):
        with (
            mock.patch.object(scrape, "_jina_anonymous_cooling_down", return_value=False),
            mock.patch.object(scrape, "scrape_url_jina", return_value={"url": URL, "error": "Jina: HTTP 502"}),
            mock.patch.object(scrape, "scrape_url_firecrawl", return_value={"url": URL, "markdown": "ok"}),
        ):
            result, _updates, _chars = run_scrape_raw(
                ScrapeRequest(url=URL, use_state=True),
                state_store=self.store,
                keys={"firecrawl": "fk-1"},
                config={"scrape_backends": ["jina_anon", "firecrawl_key"]},
            )

        self.assertEqual(result["markdown"], "ok")
        self.assertEqual(
            sorted((row["provider"], row["purpose"], row["calls"], row["failures"]) for row in self._daily()),
            [("firecrawl", "scrape", 1, 0), ("jina", "scrape", 1, 1)],
        )

    def test_state_disabled_never_writes_usage_or_site_memory(self):
        with (
            mock.patch.object(scrape, "_jina_anonymous_cooling_down", return_value=True),
            mock.patch.object(scrape, "scrape_url_jina", side_effect=AssertionError("must not call jina")),
            mock.patch.object(scrape, "scrape_url_firecrawl", return_value={"url": URL, "error": "Firecrawl: HTTP 500"}),
        ):
            result, updates, _chars = run_scrape_raw(
                ScrapeRequest(url=URL, use_state=False),
                state_store=self.store,
                keys={"firecrawl": "fk-1"},
                config={"scrape_backends": ["jina_anon", "firecrawl_key"]},
            )

        self.assertEqual(result["error"], "Firecrawl: HTTP 500")
        self.assertEqual(updates, [])
        self.assertFalse(self.usage_path.exists())
        self.assertEqual(self.store.rows("SELECT * FROM site_scraper_stats"), [])

    def test_deadline_local_skip_and_reserve_exhaustion_do_not_count_usage(self):
        with (
            mock.patch.object(scrape, "_jina_anonymous_cooling_down", return_value=False),
            mock.patch.object(scrape, "scrape_url_jina", side_effect=AssertionError("deadline must prevent call")),
        ):
            result = scrape.scrape_url_smart(
                URL, backends=("jina_anon",), backend_timeout=0, key_manager=self.manager,
            )
        self.assertEqual(result["error"], "scrape deadline exceeded")
        self.assertFalse(self.usage_path.exists())

        with (
            mock.patch.object(self.manager, "reserve", return_value=None),
            mock.patch.object(scrape, "scrape_url_firecrawl", side_effect=AssertionError("reserve returned None")),
        ):
            result = scrape.scrape_url_smart(
                URL,
                backends=("firecrawl_key",),
                firecrawl_keys=["fk-1"],
                firecrawl_keys_configured=True,
                key_manager=self.manager,
            )
        self.assertEqual(result["error"], "Firecrawl: all configured keys are unavailable")
        self.assertFalse(self.usage_path.exists())

    def test_issued_request_before_subsequent_local_skip_still_counts_failure(self):
        # Legacy jina: anonymous issues a real failing request, then keyed retry hits local deadline skip.
        timeouts = iter([5.0, 0.0])
        with (
            mock.patch.object(scrape, "_jina_anonymous_cooling_down", return_value=False),
            mock.patch.object(scrape.ScrapeContext, "attempt_timeout", side_effect=lambda: next(timeouts)),
            mock.patch.object(
                scrape, "scrape_url_jina", return_value={"url": URL, "error": "Jina: HTTP 503"},
            ) as stub,
        ):
            result = scrape.scrape_url_smart(
                URL, backends=("jina",), jina_keys=["jk-1"], key_manager=self.manager,
            )
        self.assertEqual(result["error"], "scrape deadline exceeded")
        stub.assert_called_once()
        self.assertEqual(
            [(row["provider"], row["purpose"], row["calls"], row["failures"]) for row in self._daily()],
            [("jina", "scrape", 1, 1)],
        )

        # Keyed jina: first key issues a retryable failure, second key hits local deadline skip.
        timeouts = iter([5.0, 0.0])
        with (
            mock.patch.object(scrape.ScrapeContext, "attempt_timeout", side_effect=lambda: next(timeouts)),
            mock.patch.object(
                scrape,
                "scrape_url_jina",
                return_value={"url": URL, "error": "Jina: HTTP 402", "kind": "quota_exhausted"},
            ) as stub,
        ):
            result = scrape.scrape_url_smart(
                URL, backends=("jina_key",), jina_keys=["jk-1", "jk-2"], key_manager=self.manager,
            )
        self.assertEqual(result["error"], "scrape deadline exceeded")
        stub.assert_called_once()
        self.assertEqual(
            [(row["provider"], row["purpose"], row["calls"], row["failures"]) for row in self._daily()],
            [("jina", "scrape", 2, 2)],
        )

    def test_m02_cache_isolation_remains_intact_with_site_memory_and_usage(self):
        calls = []

        def fake_firecrawl(url, key="", **_kwargs):
            calls.append(key)
            return {"url": url, "markdown": f"body-{key}"}

        set_site_scraper_preference("example.com", "firecrawl", priority=0, store=self.store)
        with (
            mock.patch.object(scrape, "_jina_anonymous_cooling_down", return_value=True),
            mock.patch.object(scrape, "scrape_url_jina", side_effect=AssertionError("must not call jina")),
            mock.patch.object(scrape, "scrape_url_firecrawl", side_effect=fake_firecrawl),
        ):
            first = run_fetch_source(
                FetchSourceRequest(url=URL),
                state_store=self.store,
                keys={"firecrawl": "synthetic-key-a"},
                config={"scrape_backends": ["jina_anon", "firecrawl_key"]},
            )
            rotated = run_fetch_source(
                FetchSourceRequest(url=URL),
                state_store=self.store,
                keys={"firecrawl": "synthetic-key-b"},
                config={"scrape_backends": ["jina_anon", "firecrawl_key"]},
            )

        self.assertFalse(first["cache_hit"])
        self.assertFalse(rotated["cache_hit"])
        self.assertEqual(calls, ["synthetic-key-a", "synthetic-key-b"])
        self.assertEqual(
            [(row["provider"], row["purpose"], row["calls"], row["failures"]) for row in self._daily()],
            [("firecrawl", "scrape", 2, 0)],
        )


if __name__ == "__main__":
    unittest.main()
