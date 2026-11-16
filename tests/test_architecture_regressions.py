"""Behavioral regressions reproduced during the 2026-09-05 architecture audit."""
import ast
import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from multi_search_mcp.src import service
from multi_search_mcp.src.plugins import registry as plugin_registry
from multi_search_mcp.src.plugins.base import PlatformScraperSpec, ProviderPlugin
from multi_search_mcp.src.scrape.fetch import _scope_keys
from multi_search_mcp.src.scrape.scrape import uses_delegated_backends
from multi_search_mcp.src.scrape.service import run_scrape_raw
from multi_search_mcp.src.search.search_runner import ProviderSpec
from multi_search_mcp.src.state.content_store import ContentStore, DEFAULT_MAX_OBJECT_BYTES
from multi_search_mcp.src.state.source_registry import SourceRegistry
from multi_search_mcp.src.state.state_store import StateStore
from multi_search_mcp.src.support.requests import ScrapeRequest

class ContentFlowRegressionTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = StateStore(Path(self.temp.name) / "state.sqlite")
        self.fetch_options = dict(
            state_store=self.store, keys={}, config={},

        )

    def search(self, row):
        name = row["source"]
        provider = ProviderSpec(name=name, public_name=name, call=lambda *_args: [row])
        return service.run_search_candidates(
            service.SearchWebRequest("evidence", sources=[name], count=1),
            providers={name: provider}, keys={}, config={}, state_store=self.store,
        )["results"][0]

    def test_short_preview_preserves_body_for_larger_fetch_and_read(self):
        body = "x" * 1000
        calls = []

        def scraper(url, **_kwargs):
            calls.append(url)
            return {"url": url, "markdown": body, "length": len(body), "via": "fake"}

        first = service.run_fetch_source(
            service.FetchSourceRequest(url="https://evidence.example/article", max_chars=10),
            scraper=scraper, **self.fetch_options,
        )
        second = service.run_fetch_source(
            service.FetchSourceRequest(source_id=first["source_id"], max_chars=1000),
            scraper=scraper, **self.fetch_options,
        )
        rest = service.run_read_source(
            service.ReadSourceRequest(first["source_id"], offset=10, limit=1000),
            state_store=self.store,
        )
        self.assertEqual(first["body"], body[:10])
        self.assertTrue(first["truncated"])
        self.assertEqual(second["body"], body)
        self.assertTrue(second["cache_hit"])
        self.assertFalse(second["truncated"])
        self.assertEqual(rest["content"], body[10:])
        self.assertEqual(rest["content_length"], 1000)
        self.assertEqual(len(calls), 1)

    def test_short_preview_does_not_bypass_content_store_capacity(self):
        def scraper(url, **_kwargs):
            return {"url": url, "markdown": "x" * (DEFAULT_MAX_OBJECT_BYTES + 1), "via": "fake"}

        # A short preview must not let an oversize body into the cache; the
        # preview is still returned, explicitly marked as not persisted.
        result = service.run_fetch_source(
            service.FetchSourceRequest(url="https://evidence.example/large", max_chars=10),
            scraper=scraper, **self.fetch_options,
        )
        self.assertEqual(result["body"], "x" * 10)
        self.assertTrue(result["truncated"])
        self.assertFalse(result["persisted"])
        self.assertEqual(result["persist_error"]["reason"], "content_too_large")
        self.assertEqual(self.store.rows("SELECT * FROM content_objects"), [])

    def test_backend_acquisition_limit_is_independent_of_preview_size(self):
        body = "complete acquired body" * 100

        def scraper(url, **kwargs):
            acquired = body[:kwargs["scrape_chars"]]
            return {"url": url, "markdown": acquired, "via": "bounded-backend"}

        first = service.run_fetch_source(
            service.FetchSourceRequest(url="https://evidence.example/bounded", max_chars=10),
            scraper=scraper, **self.fetch_options,
        )
        cached = ContentStore(self.store).get(first["source_id"])
        self.assertEqual(cached["content"], body)
        self.assertEqual(first["body"], body[:10])
        self.assertTrue(first["truncated"])

    def test_twitter_search_excerpt_is_not_cached_as_body(self):
        body = "Full post and replies"
        hit = self.search({
            "source": "twitter", "title": "Post", "url": "https://x.com/example/status/1",
            "description": "Post excerpt", "scraped_content": "",
            "content_kind": "excerpt",
        })
        self.assertFalse(hit["body_available"])
        self.assertNotIn(body, hit["content"])
        self.assertNotIn("body", hit)
        fetched = service.run_fetch_source(
            service.FetchSourceRequest(source_id=hit["source_id"]),
            scraper=lambda url, **_kwargs: {"url": url, "markdown": body, "via": "twitter"},
            **self.fetch_options,
        )
        self.assertEqual(fetched["body"], body)
        self.assertFalse(fetched["cache_hit"])
        self.assertEqual(ContentStore(self.store).get(hit["source_id"])["content"], body)

    def test_body_row_preserves_its_independent_excerpt(self):
        hit = self.search({
            "source": "baidu", "title": "Page", "url": "https://evidence.example/baidu",
            "description": "Useful excerpt", "scraped_content": "Full page body", "content_kind": "body",
        })
        self.assertEqual(hit["content"], "Useful excerpt")
        self.assertEqual(hit["content_kind"], "excerpt")
        self.assertTrue(hit["body_available"])
        self.assertEqual(ContentStore(self.store).get(hit["source_id"])["content"], "Full page body")

    def test_exa_highlights_are_not_cached_as_body(self):
        hit = self.search({
            "source": "exa", "title": "Page", "url": "https://evidence.example/excerpt",
            "description": "Only highlights", "scraped_content": "Only highlights", "content_kind": "excerpt",
        })
        self.assertEqual(hit["content"], "Only highlights")
        self.assertFalse(hit["body_available"])
        self.assertIsNone(ContentStore(self.store).get(hit["source_id"]))

class SourceRegistryLifecycleRegressionTests(unittest.TestCase):
    def test_register_purges_expired_rows_without_deleting_live_sources(self):
        with TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state.sqlite")
            start = datetime(2026, 9, 5, tzinfo=timezone.utc)
            expired = SourceRegistry(store, ttl_seconds=10, clock=lambda: start)
            live = SourceRegistry(store, ttl_seconds=100, clock=lambda: start)
            expired.register("old", [{"source_id": "expired", "url": "https://evidence.example/expired"}])
            live.register("live", [{"source_id": "live", "url": "https://evidence.example/live"}])

            current = SourceRegistry(store, clock=lambda: start + timedelta(seconds=10))
            current.register("new", [{"source_id": "new", "url": "https://evidence.example/new"}])
            rows = store.rows("SELECT source_id FROM search_sources ORDER BY source_id")
            self.assertEqual([row["source_id"] for row in rows], ["live", "new"])


_CALL_SITE_PATHS = (
    "multi_search_mcp/src/scrape/scrape.py",
    "multi_search_mcp/src/scrape/fetch.py",
    "multi_search_mcp/src/scrape/service.py",
    "multi_search_mcp/src/search/candidates.py",
)


def _imports_twitter_scraper(source: str, filename: str) -> bool:
    tree = ast.parse(source, filename=filename)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if "scrapers.twitter" in module:
                return True
            if module.endswith("scrapers") and any(alias.name == "twitter" for alias in node.names):
                return True
        elif isinstance(node, ast.Import):
            if any("scrapers.twitter" in alias.name for alias in node.names):
                return True
    return False


class PlatformScraperArchitectureTests(unittest.TestCase):
    def test_call_sites_do_not_import_twitter_scraper_or_hardcode_scope_prefix(self):
        root = Path(__file__).resolve().parents[1]
        for rel_path in _CALL_SITE_PATHS:
            path = root / rel_path
            text = path.read_text(encoding="utf-8")
            with self.subTest(file=rel_path):
                self.assertFalse(
                    _imports_twitter_scraper(text, rel_path),
                    f"{rel_path} must query plugins.registry instead of importing scrapers.twitter",
                )
                self.assertNotIn(
                    "twitter-detail-v1:",
                    text,
                    f"{rel_path} must read cache_scope_prefix from PlatformScraperSpec",
                )

    def test_call_sites_dispatch_through_platform_scraper_registry(self):
        seen = []

        def fake_scrape(url, credential, *, timeout, deadline):
            seen.append((url, credential, timeout, deadline))
            return {"url": url, "markdown": "platform body", "via": "custom_platform"}

        custom_plugin = ProviderPlugin(
            id="custom_platform",
            label="Custom Platform",
            key_provider=None,
            platform_scraper=PlatformScraperSpec(
                name="custom_platform",
                matches=lambda url: url.startswith("https://platform.example/"),
                validate=lambda url: url.strip(),
                scrape=fake_scrape,
                credential_entries=("custom_primary", "custom_fallback"),
                cache_scope_prefix="custom-detail-v1:",
                excludes_prefetched_body=True,
            ),
        )
        plugins = plugin_registry.builtin_plugins() + (custom_plugin,)
        with (
            TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, {"HOME": tmp, "USERPROFILE": tmp}),
            mock.patch.object(plugin_registry, "builtin_plugins", return_value=plugins),
        ):
            store = StateStore(Path(tmp) / "state.sqlite")
            url = "https://platform.example/post/42"
            self.assertFalse(uses_delegated_backends(url, ["exa"]))

            raw, _updates, _chars = run_scrape_raw(
                ScrapeRequest(url=url),
                state_store=store,
                keys={"custom_primary": "", "custom_fallback": "cred-2"},
                config={},
            )
            self.assertEqual(raw["via"], "custom_platform")
            self.assertEqual(seen[0][:2], (url, "cred-2"))

            scoped = _scope_keys(
                {"custom_primary": "p1", "custom_fallback": "p2", "unrelated": "x"},
                ["unknown_source_id", "custom_platform"],
                [],
            )
            self.assertEqual(scoped, {"custom_primary": "p1", "custom_fallback": "p2"})

            provider = ProviderSpec(
                name="baidu",
                public_name="baidu",
                call=lambda *_args: [{
                    "source": "baidu",
                    "title": "Platform post",
                    "url": url,
                    "description": "excerpt",
                    "scraped_content": "prefetched generic body",
                    "content_kind": "body",
                }],
            )
            prefetched = {}
            search_res = service.run_search_candidates(
                service.SearchWebRequest("platform", sources=["baidu"], count=1),
                providers={"baidu": provider},
                keys={},
                config={},
                state_store=store,
                prefetched_bodies=prefetched,
            )
            source_id = search_res["results"][0]["source_id"]
            self.assertEqual(prefetched, {})
            self.assertIsNone(ContentStore(store).get(source_id))

            fetched = service.run_fetch_source(
                service.FetchSourceRequest(source_id=source_id),
                state_store=store,
                keys={"custom_fallback": "cred-2"},
                config={},
            )
            self.assertEqual(fetched["backend"], "custom_platform")
            self.assertEqual(fetched["body"], "platform body")
            self.assertTrue(
                ContentStore(store).get(source_id)["cache_scope"].startswith("custom-detail-v1:")
            )


if __name__ == "__main__":
    unittest.main()
