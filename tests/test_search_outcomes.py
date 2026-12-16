"""Regression coverage for stage separation, query scopes and partial provider rows."""
import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from multi_search_mcp import cli
from multi_search_mcp.src.search.result_rows import site_host
from multi_search_mcp.src.search.search_runner import ProviderSpec
from multi_search_mcp.src.search.searchers import exa
from multi_search_mcp.src.search_web import run_search_web
from multi_search_mcp.src.state.state_store import StateStore


class SearchOutcomeTests(unittest.TestCase):
    def test_invalid_chain_rejected_before_any_provider_calls(self):
        provider = mock.Mock(return_value=[])
        for invalid in ([], ["unknown"], {}):
            with self.subTest(chain=invalid), self.assertRaises(ValueError):
                run_search_web(
                    {"query": "probe", "sources": ["hackernews"], "use_state": False},
                    providers={"hackernews": ProviderSpec("hackernews", "hackernews", provider)},
                    config={"scrape_backends": invalid}, keys={},
                )
        provider.assert_not_called()

    def test_site_scope_only_applies_to_standalone_positive_hostname(self):
        self.assertEqual(site_host('site:DOCS.example.org "exact phrase"'), "docs.example.org")
        self.assertEqual(site_host("site:news.or.jp weather"), "news.or.jp")
        for query in (
            "-site:a.example", "NOT site:a.example", '"example site:a.example here"',
            "site:a.example OR site:b.example", "site:a.example OR other",
            "site:*.example", "site:a.example/path", "a site:example.org (OR b)",
        ):
            with self.subTest(query=query):
                self.assertIsNone(site_host(query))

    def test_rejected_rows_do_not_reach_body_fetch_and_each_query_has_its_own_scope(self):
        rows = [None, {"source": "exa", "url": "https://["},
                {"source": "exa", "url": "https://a.test/page"},
                {"source": "exa", "url": "https://b.test/page"},
                {"source": "exa", "url": "https://c.test/page"}]
        with mock.patch("multi_search_mcp.src.search_web.run_fetch_source",
                        return_value={"error": "fetch error"}) as fetch:
            result = run_search_web(
                {"query": "one site:a.test", "expand": ["two site:b.test"],
                 "sources": ["exa"], "use_state": False},
                providers={"exa": ProviderSpec("exa", "exa", lambda *_: rows)},
                keys={}, config={},
            )
        self.assertEqual({call.kwargs["source_record"]["url"] for call in fetch.call_args_list},
                         {"https://a.test/page", "https://b.test/page"})
        self.assertEqual(result["outcome"], "partial")
        self.assertEqual(result["diagnostics"]["provider_failures"], [])
        self.assertEqual(len(result["diagnostics"]["body_failures"]), 2)
        self.assertEqual([err["stage"] for err in result["errors"]], ["fetch", "fetch"])
        for markdown in (False, True):
            rendered = cli._render_search(result, markdown=markdown)
            self.assertIn("fetch " + result["results"][0]["source_id"], rendered)

    def test_exa_notices_redact_secrets_and_do_not_erase_valid_results(self):
        with mock.patch.object(exa, "urlopen_retry") as http:
            http.return_value.__enter__.return_value = io.BytesIO(json.dumps({
                "results": [None, {"url": "https://ok.test", "highlights": 3}],
                "notices": [None, {"code": "NEW_CODE", "message": "note fake-api-secret"}],
            }).encode())
            result = run_search_web(
                {"query": "probe", "sources": ["exa"], "no_fetch": True, "use_state": False},
                keys={"exa": "fake-api-secret"}, config={},
            )
        self.assertEqual(result["results"][0]["url"], "https://ok.test")
        self.assertIn("NEW_CODE", json.dumps(result["notices"]))
        self.assertNotIn("fake-api-secret", json.dumps(result))

    def test_quota_exhaustion_is_not_reported_as_missing_or_a_stale_key(self):
        with TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state.sqlite")
            adapter = mock.Mock(side_effect=[
                [{"source": "exa", "error": "HTTP 429"}],
                [{"source": "exa", "error": "quota exhausted"}],
            ])

            def search(key):
                return run_search_web(
                    {"query": "probe", "sources": ["exa"], "no_fetch": True},
                    providers={"exa": ProviderSpec("exa", "exa", adapter, key_name="exa")},
                    keys={"exa": key}, config={}, state_store=store,
                )

            search("synthetic-old")
            search("synthetic-current")
            result = search("synthetic-current")
            self.assertEqual(adapter.call_count, 2)
            self.assertEqual(result["errors"][0]["error_type"], "quota_exhausted")
            self.assertTrue(result["errors"][0]["retry_at"])
            self.assertNotIn("synthetic-", json.dumps(result))
