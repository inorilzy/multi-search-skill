import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from multi_search_mcp.src import service
from multi_search_mcp.src.state.state_store import StateStore


class BackendCacheTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = StateStore(Path(temp.name) / "state.sqlite")
        self.calls = []

    def scrape(self, url, **kwargs):
        self.calls.append(kwargs)
        return {"url": url, "markdown": f"body {len(self.calls)}", "via": "fake"}

    def fetch(self, channel, keys, **target):
        return service.run_fetch_source(
            service.FetchSourceRequest(backends=[channel], **(target or {"url": "https://example.com/article"})),
            state_store=self.store, scraper=self.scrape, keys=keys, config={},
        )

    def test_rotation_and_removal_follow_scraper_pool(self):
        for channel, provider in (("jina_key", "jina"), ("firecrawl_key", "firecrawl"), ("exa", "exa")):
            with self.subTest(channel=channel):
                first = self.fetch(channel, {provider: ["synthetic-a"]})
                self.assertEqual(self.calls[-1][provider + "_keys"], ["synthetic-a"])
                same = self.fetch(channel, {provider: ["synthetic-a"], "github": "synthetic-other"})
                self.assertTrue(same["cache_hit"])
                rotated = self.fetch(channel, {provider: ["synthetic-b"]})
                self.assertFalse(rotated["cache_hit"])
                self.assertNotEqual(first["body"], rotated["body"])
                self.assertEqual(self.calls[-1][provider + "_keys"], ["synthetic-b"])
                self.assertFalse(self.fetch(channel, {})["cache_hit"])
                self.assertEqual(self.calls[-1][provider + "_keys"], [])
                history = self.fetch(channel, {}, source_id=first["source_id"])
                self.assertEqual(history["body"], first["body"])
        self.assertNotIn("synthetic-", str(self.store.rows("SELECT * FROM content_sources")))

    def test_missing_key_cannot_reuse_old_unscoped_body(self):
        for provider in ("jina", "firecrawl"):
            with self.subTest(provider=provider):
                channel = provider + "_key"
                first = self.fetch(channel, {provider: "synthetic-old"})
                old_scope = hashlib.sha256(json.dumps({
                    "providers": ["direct"], "backends": [channel], "keys": {},
                }, sort_keys=True).encode()).hexdigest()
                with self.store.connect() as conn:
                    conn.execute("UPDATE content_sources SET cache_scope = ? WHERE source_id = ?",
                                 (old_scope, first["source_id"]))
                self.assertFalse(self.fetch(channel, {})["cache_hit"])

    def test_anonymous_channels_ignore_provider_keys(self):
        for provider in ("jina", "firecrawl"):
            with self.subTest(provider=provider):
                channel = provider + "_anon"
                self.fetch(channel, {provider: "synthetic-a"})
                self.assertTrue(self.fetch(channel, {provider: "synthetic-b"})["cache_hit"])
                self.assertTrue(self.fetch(channel, {})["cache_hit"])

    def test_default_chain_tracks_both_pools(self):
        def fetch(keys):
            return service.run_fetch_source(
                service.FetchSourceRequest(url="https://example.com/article"),
                state_store=self.store, scraper=self.scrape, keys=keys, config={},
            )

        keys = {"jina": "synthetic-a", "firecrawl": "synthetic-b"}
        self.assertFalse(fetch(keys)["cache_hit"])
        for provider in ("jina", "firecrawl"):
            keys.pop(provider)
            self.assertFalse(fetch(keys)["cache_hit"])
            self.assertTrue(fetch(keys)["cache_hit"])
