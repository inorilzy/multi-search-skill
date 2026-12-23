"""L07 & V04 regressions: canonical IPv6/underscore site keys and lock-free migrated open."""
from __future__ import annotations

import sqlite3
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from multi_search_mcp.src.state import state_store as state_store_mod
from multi_search_mcp.src.state.operations import (
    reset_site_scraper_stats,
    set_site_scraper_preference,
    site_scraper_stats,
)
from multi_search_mcp.src.state.site_memory import (
    ScrapeAttempt,
    SiteScraperMemory,
    normalize_site_key,
    site_key,
)
from multi_search_mcp.src.state.state_store import StateStore
from multi_search_mcp.src.support.url_security import UrlSecurityError, normalize_http_host


class SiteKeyContractTests(unittest.TestCase):
    def test_ipv6_urls_and_bare_keys_canonicalize_to_same_compressed_key(self):
        expected = "2001:db8::1"
        for candidate in (
            "HTTPS://User:Pass@[2001:DB8::1]:8443/article",
            "https://[2001:0db8:0000:0000:0000:0000:0000:0001]/article",
            "2001:db8::1",
            "2001:DB8::1",
            "2001:0db8:0000::1",
        ):
            with self.subTest(candidate=candidate):
                self.assertEqual(normalize_site_key(candidate), expected)
        self.assertEqual(site_key("https://[2001:0db8:0000::1]:8443/p"), expected)
        self.assertEqual(normalize_site_key("::1"), "::1")
        self.assertEqual(normalize_site_key("::ffff:192.0.2.1"), "::ffff:192.0.2.1")
        self.assertEqual(normalize_site_key("::ffff:c000:201"), "::ffff:192.0.2.1")

    def test_underscore_host_matches_url_security_contract(self):
        for host in ("sub_domain.example.com", "_dmarc.example.com"):
            with self.subTest(host=host):
                self.assertEqual(normalize_http_host(host), host)
                self.assertEqual(site_key(f"https://{host}/page"), host)
                self.assertEqual(normalize_site_key(host), host)

    def test_github_categories_and_trailing_dot_and_www_remain_compatible(self):
        for category in (
            "github.com/repo",
            "github.com/issues",
            "github.com/pull",
            "github.com/discussions",
        ):
            with self.subTest(category=category):
                self.assertEqual(normalize_site_key(category), category)
                self.assertEqual(normalize_site_key(category.upper()), category)
        self.assertEqual(site_key("https://EXAMPLE.COM./article"), "example.com")
        self.assertEqual(normalize_site_key("WWW.EXAMPLE.COM."), "example.com")
        self.assertEqual(normalize_site_key("192.0.2.1"), "192.0.2.1")

    def test_invalid_site_keys_are_rejected(self):
        for bad in (
            "example.com/path",
            "2001:db8::1/article",
            "github.com/repo/",
            "github.com/repo/extra",
            "github.com/../repo",
            "github.com/%2frepo",
            "github.com/arbitrary",
            "example.com:443",
            "[2001:db8::1]",
            "[2001:db8::1]:8443",
            "fe80::1%eth0",
            "fe80::1%25eth0",
            "https://[fe80::1%25eth0]/article",
            "a..b",
            "-bad.example",
            "bad-.example",
            "-bad_host.example",
            "bad_host-.example",
            "bad\n.example",
            "bad host",
            "example.com?q=1",
            "example.com#frag",
            ".",
            ".example.com",
            "example.com..",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    normalize_site_key(bad)
        with self.assertRaises(ValueError):
            site_key("https://[fe80::1%25eth0]/article")
        with self.assertRaises(UrlSecurityError):
            normalize_http_host("fe80::1%eth0")

    def test_operations_reject_invalid_site_before_creating_state_db(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "state.sqlite"
            with mock.patch.dict("os.environ", {"MULTI_SEARCH_STATE_DB": str(db)}):
                with self.assertRaises(ValueError):
                    set_site_scraper_preference("example.com/path", "exa")
                with self.assertRaises(ValueError):
                    site_scraper_stats("example.com:443")
                with self.assertRaises(ValueError):
                    reset_site_scraper_stats("[2001:db8::1]:8443")
            self.assertFalse(db.exists())

    def test_ipv6_urls_and_bare_key_address_the_same_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state.sqlite")
            mem = SiteScraperMemory(store)
            mem.record_attempt(
                ScrapeAttempt("https://[2001:0db8:0000::1]/a", "jina", True, content_length=400),
            )
            set_site_scraper_preference("2001:DB8::1", "exa", priority=0, store=store)
            rows = site_scraper_stats("https://[2001:db8::1]:8443/b", store=store)
            self.assertEqual(
                [(r["site"], r["scraper"], r["manually_pinned"]) for r in rows],
                [("2001:db8::1", "exa", 1), ("2001:db8::1", "jina", 0)],
            )
            self.assertEqual(
                mem.reorder_backends("https://[2001:0db8::1]/c", ["jina", "exa"]),
                ["exa", "jina"],
            )
            self.assertEqual(reset_site_scraper_stats("2001:db8::1", store=store), 2)
            self.assertEqual(site_scraper_stats("2001:db8::1", store=store), [])


class PrivacyMigrationConcurrencyTests(unittest.TestCase):
    def test_already_migrated_store_opens_without_waiting_on_write_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "state.sqlite"
            store = StateStore(db)
            mem = SiteScraperMemory(store)
            mem.record_attempt(ScrapeAttempt("https://example.com/a", "jina", True, 500))

            ready = threading.Event()
            release = threading.Event()
            released = threading.Event()

            def hold_write_lock():
                conn = sqlite3.connect(str(db), timeout=10)
                try:
                    conn.execute("PRAGMA busy_timeout=10000")
                    conn.execute("BEGIN IMMEDIATE")
                    ready.set()
                    release.wait(timeout=5)
                finally:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    conn.close()
                    released.set()

            def assert_write_lock_held():
                probe = sqlite3.connect(str(db), timeout=0)
                try:
                    probe.execute("PRAGMA busy_timeout=0")
                    with self.assertRaises(sqlite3.OperationalError):
                        probe.execute("BEGIN IMMEDIATE")
                finally:
                    probe.close()

            holder = threading.Thread(target=hold_write_lock)
            holder.start()
            self.assertTrue(ready.wait(timeout=5))
            orig_timeout = state_store_mod.BUSY_TIMEOUT_SECONDS
            # Short busy timeout: if SiteScraperMemory still took BEGIN IMMEDIATE,
            # every worker would fail with OperationalError: database is locked.
            state_store_mod.BUSY_TIMEOUT_SECONDS = 0.05
            try:
                assert_write_lock_held()
                barrier = threading.Barrier(8, timeout=5)

                def open_memory(_):
                    barrier.wait()
                    t0 = time.perf_counter()
                    SiteScraperMemory(store)
                    return time.perf_counter() - t0

                with ThreadPoolExecutor(max_workers=8) as pool:
                    elapsed = list(pool.map(open_memory, range(8)))

                # All workers must finish while the holder still owns the write lock.
                self.assertFalse(released.is_set())
                self.assertTrue(holder.is_alive())
                assert_write_lock_held()
            finally:
                state_store_mod.BUSY_TIMEOUT_SECONDS = orig_timeout
                release.set()
                holder.join(timeout=5)

            self.assertTrue(released.is_set())
            self.assertFalse(holder.is_alive())
            self.assertLess(max(elapsed), 0.2)

    def test_unmigrated_store_migrates_exactly_once_under_concurrency(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "state.sqlite"
            store = StateStore(db)
            mem = SiteScraperMemory(store)
            mem.record_attempt(ScrapeAttempt("https://example.com/a", "jina", True, 500))
            mem.set_preference("example.com", "exa", priority=2)
            secret = "https://user:pass@example.com/private?token=secret#frag"
            store.execute("DELETE FROM privacy_migrations")
            store.execute("UPDATE scrape_attempts SET url=?, error_message='raw-secret'", (secret,))
            store.execute(
                "UPDATE site_scraper_stats SET sample_url=?, last_error_message='raw-secret'",
                (secret,),
            )

            barrier = threading.Barrier(8)

            def open_memory(_):
                barrier.wait()
                SiteScraperMemory(store)

            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(open_memory, range(8)))

            markers = store.rows("SELECT name FROM privacy_migrations")
            self.assertEqual(markers, [{"name": "site-origin-v1"}])
            attempts = store.rows("SELECT url, error_message FROM scrape_attempts")
            self.assertEqual(attempts, [{"url": "https://example.com/", "error_message": ""}])
            stats = {r["scraper"]: r for r in mem.stats("example.com")}
            self.assertEqual(stats["jina"]["sample_url"], "https://example.com/")
            self.assertEqual(stats["jina"]["last_error_message"], "")
            self.assertEqual(stats["jina"]["success_count"], 1)
            self.assertEqual(stats["exa"]["manually_pinned"], 1)
            self.assertEqual(stats["exa"]["manual_priority"], 2)


if __name__ == "__main__":
    unittest.main()
