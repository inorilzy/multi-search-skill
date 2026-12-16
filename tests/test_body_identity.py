"""Exact document identity and acquisition identity, without live providers."""
import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from multi_search_mcp import cli
from multi_search_mcp.src.scrape.fetch import run_fetch_source
from multi_search_mcp.src.search.candidate import fuse_search_results
from multi_search_mcp.src.search.search_runner import ProviderSpec
from multi_search_mcp.src.search_web import run_search_web
from multi_search_mcp.src.state.content_store import ContentStore
from multi_search_mcp.src.state.keys import KEY_ENV_NAMES
from multi_search_mcp.src.state.state_store import StateStore
from tests.test_twitter_fetch_flow import XKitFixture, tweet


URL = "https://api.github.com/repos/fixture/project/contents/README.md"
POST = "https://x.com/fixture/status/1"


class BodyIdentityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        config = self.home / "config.json"
        config.write_text("{}", encoding="utf-8")
        env = mock.patch.dict(os.environ, {
            **dict.fromkeys(KEY_ENV_NAMES, ""),
            "HOME": temp.name, "USERPROFILE": temp.name,
            "MULTI_SEARCH_CONFIG": str(config),
            "MULTI_SEARCH_STATE_DB": str(self.home / "state.sqlite"),
            "MULTI_SEARCH_DEBUG_LOG": "0",
        })
        env.start()
        self.addCleanup(env.stop)
        self.store = StateStore()

    def command(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("socket.socket.connect", side_effect=AssertionError("unexpected network")):
            status = cli.main(argv, stdout=out, stderr=err)
        self.assertEqual(status, 0, err.getvalue())
        return json.loads(out.getvalue())

    def test_cli_fetch_url_file_then_read_never_uses_a_search_alias_or_legacy_binding(self):
        legacy = hashlib.sha256(json.dumps({
            "providers": ["direct"], "backends": ["jina_anon"], "keys": {},
        }, sort_keys=True).encode()).hexdigest()
        ContentStore(self.store).put("old", "legacy", canonical_url=URL, cache_scope=legacy)
        path = self.home / "target.txt"
        urls = [
            URL, URL + "?ref=v1", URL + "?ref=v2", URL + "?source=alt",
            URL + "?utm_source=feed", URL + "?x=1&y=2", URL + "?y=2&x=1",
            URL + "/", URL.replace("/contents/", "/contents//"),
            URL + "#/doc", URL + "#/other", URL + "?x=%2F", URL + "?x=/",
        ]
        with mock.patch("multi_search_mcp.src.scrape.scrape.scrape_url_jina",
                        side_effect=lambda url, *_a, **_kw: {"markdown": f"body of {url}"}) as backend:
            for url in urls + [URL + "?ref=v2"]:
                path.write_text(url + "\n", encoding="utf-8")
                result = self.command("fetch", "--url-file", str(path), "--backend", "jina_anon")
                self.assertEqual(result["body"], f"body of {url}")
                self.assertEqual(self.command("read", result["source_id"])["content"], result["body"])
            self.assertTrue(result["cache_hit"])
            self.assertEqual(backend.call_count, len(urls))

    def test_cli_keyed_channels_track_provider_credentials_but_not_search_keys(self):
        for provider, variable in (("jina", "JINA_API_KEY"), ("firecrawl", "FIRECRAWL_API_KEY")):
            with self.subTest(provider=provider), mock.patch(
                f"multi_search_mcp.src.scrape.scrape.scrape_url_{provider}",
                side_effect=[{"markdown": "account A"}, {"markdown": "account B"}],
            ) as backend:
                def fetch():
                    return self.command("fetch", "--url", URL, "--backend", provider + "_key")

                os.environ[variable] = "synthetic-secret-a"
                self.assertEqual(fetch()["body"], "account A")
                os.environ[variable] = "synthetic-secret-b"
                self.assertEqual(fetch()["body"], "account B")
                os.environ["BRAVE_API_KEY"] = "rotated-" + provider
                self.assertTrue(fetch()["cache_hit"])
                self.assertEqual(backend.call_count, 2)
        self.assertNotIn("synthetic-secret", str(self.store.rows("SELECT * FROM content_sources")))

    def test_rotating_key_pool_is_not_a_single_account(self):
        with mock.patch("multi_search_mcp.src.scrape.scrape.scrape_url_jina",
                        side_effect=[{"markdown": "first"}, {"markdown": "second"}]) as backend:
            for expected in ("first", "second"):
                response = run_fetch_source(
                    {"url": URL, "backends": ["jina_key"]},
                    state_store=self.store, config={}, keys={"jina": ["fixture-a", "fixture-b"]},
                )
                self.assertEqual(response["body"], expected)
            self.assertNotEqual(backend.call_args_list[0].args[1], backend.call_args_list[1].args[1])

    def test_direct_platform_uses_current_session_even_when_source_is_not_twitter(self):
        api = XKitFixture()
        file = self.home / "session.json"
        first = {"auth_token": "synthetic-token-a", "ct0": "fixture"}
        second = {**first, "auth_token": "synthetic-token-b"}

        def fetch(**keys):
            return run_fetch_source({"url": POST}, state_store=self.store, config={}, keys=keys)

        with api.patched():
            api.details["1"] = tweet("1", "first account")
            self.assertIn("first account", fetch(twitter=first)["body"])
            self.assertTrue(fetch(twitter=first, jina="unrelated")["cache_hit"])
            api.details["1"] = tweet("1", "second account")
            self.assertIn("second account", fetch(twitter=second)["body"])
            with self.assertRaisesRegex(ValueError, "cookies file not found"):
                fetch()
            for cookies, body in ((first, "file account A"), (second, "file account B")):
                file.write_text(json.dumps(cookies), encoding="utf-8")
                api.details["1"] = tweet("1", body)
                self.assertIn(body, fetch(twitter_cookies_path=str(file), twitter=first)["body"])
            file.unlink()
            with self.assertRaisesRegex(ValueError, "cookies file not found"):
                fetch(twitter_cookies_path=str(file))
        self.assertEqual(api.cookies, [first, second, first, second])
        rows = str(self.store.rows("SELECT * FROM content_sources"))
        self.assertNotIn("synthetic-token", rows)
        self.assertNotIn("session.json", rows)

    def test_prefetch_only_uses_exact_representative_and_preserves_versions(self):
        bodies = {URL + "?ref=v1": "A", URL + "?ref=v2": "B", URL + "?source=mirror": "C"}
        aliases = {URL + "?ref=v1&utm_source=test": "longer but unrelated"}
        rows = [
            {"source": "hackernews", "url": url, "title": "readme",
             "scraped_content": body, "content_kind": "body"}
            for url, body in {**bodies, **aliases}.items()
        ]
        provider = ProviderSpec("hackernews", "hackernews", lambda *_args: rows, key_required=False)
        for use_state in (True, False):
            response = run_search_web(
                {"query": "readme", "sources": ["hackernews"], "use_state": use_state},
                providers={"hackernews": provider}, state_store=self.store, config={}, keys={},
                scraper=mock.Mock(side_effect=AssertionError("unexpected scrape")),
            )
            self.assertEqual({p["url"]: p["markdown"] for p in response["scrapes"]}, bodies)
            if use_state:
                for hit in response["results"]:
                    self.assertEqual(self.command("read", hit["source_id"])["content"], bodies[hit["url"]])

    def test_fusion_skips_invalid_urls_individually(self):
        urls = [URL, "https://[broken", "https://bad:port", "not a URL", "https://host/\ud800"]
        rows = [{"source": "fixture", "url": url} for url in urls]
        hits = fuse_search_results([("q", rows)], response_id="fixture")
        self.assertEqual([hit["url"] for hit in hits], [URL])
