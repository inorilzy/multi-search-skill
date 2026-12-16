"""Synthetic requests and shared search-path checks for direct DeepSeek Search."""
from __future__ import annotations

import io
import json
import time
import unittest
import urllib.error
import urllib.response
from datetime import datetime
from email.message import Message
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from multi_search_mcp.src.search.candidate import fuse_search_results
from multi_search_mcp.src.search.search_runner import run_keyed_source
from multi_search_mcp.src.search.searchers import deepseek
from multi_search_mcp.src.state.key_state import SQLiteKeyManager
from multi_search_mcp.src.state.state_store import StateStore
from multi_search_mcp.src.support import http
from multi_search_mcp.src.support.models import is_empty_result


KEY = "fixture-deepseek-private"
URL = "https://example.net/result"
PUBLISHED = "2026-12-01T12:45:00+00:00"


def http_error(status, detail, headers=None):
    payload = {"error": {"message": detail, "param": None, "type": "fixture_error"}}
    return urllib.error.HTTPError(
        deepseek.DEEPSEEK_SEARCH_URL, status, "fixture", headers, io.BytesIO(json.dumps(payload).encode()),
    )


def response(data):
    return io.BytesIO(json.dumps(data).encode())


class DeepSeekSearchTests(unittest.TestCase):
    def setUp(self):
        guard = mock.patch("socket.socket.connect", side_effect=AssertionError("unexpected socket connect"))
        guard.start()
        self.addCleanup(guard.stop)

    def test_exact_endpoint_method_headers_and_request_contract(self):
        query = '海島🏝️ "exact  phrase" -site:example.org'
        with mock.patch.object(deepseek, "urlopen_retry", return_value=response({"results": []})) as opened:
            deepseek.search_deepseek(query, KEY, timeout=2.5, deadline=1234.0)
        request = opened.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.deepseek.com/v1/tools/search")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Authorization"), f"Bearer {KEY}")
        self.assertEqual(request.get_header("Content-type"), "application/json")
        self.assertEqual(json.loads(request.data), {"query": query, "count": 10, "need_content": False})
        self.assertEqual(opened.call_args.kwargs["timeout"], 2.5)
        self.assertEqual(opened.call_args.kwargs["deadline"], 1234.0)

    def test_limits_count_and_unicode_query_when_needed(self):
        for count, expected in ((99, 50), (-1, 1), (42, 42)):
            with self.subTest(count=count), mock.patch.object(
                deepseek, "urlopen_retry", return_value=response({"results": [{"url": URL}]}),
            ) as opened:
                rows = deepseek.search_deepseek("雲" * 127 + "😶🌇", KEY, count)
            payload = json.loads(opened.call_args.args[0].data)
            self.assertEqual(payload, {"query": "雲" * 127 + "😶", "count": expected, "need_content": False})
            self.assertIn("truncated", rows[-1]["notice"])

    def test_invalid_input_never_attempts_a_paid_call(self):
        for query, key, count in (("　 \t", KEY, 10), ("hybrid", "", 10), ("hybrid", KEY, "ten")):
            with self.subTest(query=query, count=count), mock.patch.object(deepseek, "urlopen_retry") as opened:
                self.assertTrue(deepseek.search_deepseek(query, key, count)[0]["error"])
            opened.assert_not_called()

    def test_metadata_and_excerpt_with_source_survive_the_shared_ranking_path(self):
        upstream = {"results": [
            {"url": URL, "title": "Example", "snippet": "Short!", "summary": "Longer summary",
             "content": "unexpected body", "date": PUBLISHED, "rerank_score": 1.2},
            {"url": "https://example.org/snippet", "title": "Second", "snippet": "Short only",
             "summary": "", "rerank_score": 3.0},
            {"url": "https://example.com/metadata", "date": None},
        ]}
        with mock.patch.object(deepseek, "urlopen_retry", return_value=response(upstream)):
            rows = run_keyed_source("deepseek", [KEY], partial(deepseek.search_deepseek, "example"))
        self.assertEqual(rows[0]["snippet"], "Short!")
        self.assertEqual(rows[0]["summary"], "Longer summary")
        self.assertEqual(rows[1]["description"], "Short only")
        self.assertEqual([r["content_kind"] for r in rows], ["excerpt", "excerpt", "metadata"])
        hits = fuse_search_results([("example", rows)], response_id="deepseek-test")
        self.assertEqual(hits[0]["content"], "Longer summary")
        self.assertEqual(hits[0]["source"], "deepseek")
        self.assertEqual(hits[0]["published_at"], PUBLISHED)
        self.assertFalse(hits[0]["body_available"])
        self.assertIsNone(hits[0]["relevance_score"])
        self.assertEqual(hits[0]["provider_ranks"], [
            {"provider": "deepseek", "query": "example", "rank": 1, "native_score": 1.2},
        ])
        self.assertEqual([hit["url"] for hit in hits][:2], [URL, "https://example.org/snippet"])

    def test_native_score_accepts_only_number_in_documented_range(self):
        scores = [0, 3, 1.1, -0.1, 3.01, float("inf"), float("-inf"), float("nan"), True, "1.1", None]
        payload = {"results": [{"url": f"{URL}/{i}", "rerank_score": v} for i, v in enumerate(scores)]}
        with mock.patch.object(deepseek, "urlopen_retry", return_value=response(payload)):
            rows = deepseek.search_deepseek("x", KEY)
        self.assertEqual([r["score"] for r in rows if "score" in r], [0, 3, 1.1])

    def test_partial_success_keeps_good_rows_and_does_not_echo_secrets(self):
        damaged = {"results": [
            "garbage", {}, {"url": "javascript:alert(0)"}, {"url": "http://private:password@example.com"},
            {"url": "http://localhost/"}, {"url": "http://example.net/\udfff"},
            {"url": "https://example.com/%66ixture-deepseek-private"},
            {"url": URL, "title": KEY, "summary": [KEY], "snippet": f"partial {KEY}", "date": "bogus"},
            {"url": "https://example.org/another"},
        ]}
        with mock.patch.object(deepseek, "urlopen_retry", return_value=response(damaged)):
            rows = deepseek.search_deepseek("x", KEY)
        self.assertEqual([row["url"] for row in rows if row.get("url")], [URL, "https://example.org/another"])
        self.assertIn("Skipped 7 malformed result(s)", rows[-1]["notice"])
        self.assertNotIn(KEY, repr(rows))
        self.assertNotIn("published_at", rows[0])

    def test_empty_is_a_clean_search_but_malformed_envelopes_are_not(self):
        with mock.patch.object(deepseek, "urlopen_retry", return_value=response({"results": []})):
            self.assertTrue(is_empty_result(deepseek.search_deepseek("x", KEY)[0]))
        for payload in ({}, [], {"results": None}, {"results": [1, {"url": "bad"}]}, {"results": [], "error": {"message": KEY}}):
            with self.subTest(payload=payload), mock.patch.object(
                deepseek, "urlopen_retry", return_value=response(payload),
            ):
                self.assertEqual(deepseek.search_deepseek("x", KEY)[0]["kind"], "provider")
        with mock.patch.object(deepseek, "urlopen_retry", return_value=io.BytesIO(b"not JSON")):
            self.assertEqual(deepseek.search_deepseek("x", KEY)[0]["kind"], "error")

    def test_402_and_429_record_key_state_without_immediate_rotation(self):
        for status, reason, expected, wait in (
            (402, "Insufficient balance", "quota_exhausted", None),
            (429, "Rate Limit Reached", "rate_limit", 42),
            (429, "Rate Limit Reached", "rate_limit", None),
        ):
            with self.subTest(status=status, wait=wait), TemporaryDirectory() as directory:
                manager = SQLiteKeyManager(StateStore(Path(directory) / "state.sqlite"))
                err = http_error(status, f"{reason}: Bearer {KEY}", {"retry-after": str(wait)} if wait else {})
                with mock.patch.object(deepseek, "urlopen_retry", side_effect=err) as opened:
                    rows = run_keyed_source(
                        "deepseek", [KEY, "fixture-another-key"], partial(deepseek.search_deepseek, "query"),
                        key_manager=manager,
                    )
                opened.assert_called_once()
                self.assertNotIn(KEY, repr(rows))
                self.assertEqual(rows[0]["error_type"], expected)
                self.assertIs(rows[0]["retryable"], False)
                states = [row for row in manager.status_rows("deepseek") if row["failure_count"]]
                self.assertEqual(len(states), 1)
                if status == 429:
                    self.assertEqual(rows[0]["retry_after"], wait or 1)
                    self.assertEqual(states[0]["status"], "cooldown")
                    cooldown = datetime.fromisoformat(states[0]["cooldown_until"])
                    duration = cooldown - datetime.fromisoformat(states[0]["last_failure_at"])
                    self.assertAlmostEqual(duration.total_seconds(), wait or 1, delta=0.5)
                else:
                    self.assertEqual(states[0]["status"], "quota_exhausted")

    def test_invalid_key_401_can_rotate_to_a_working_key(self):
        sid = partial(deepseek.search_deepseek, "query")
        with mock.patch.object(
            deepseek, "urlopen_retry",
            side_effect=[http_error(401, "Invalid key"), response({"results": [{"url": URL}]})],
        ) as opened:
            rows = run_keyed_source("deepseek", [KEY, "fixture-second-key"], sid)
        self.assertEqual(opened.call_count, 2)
        self.assertEqual(rows[0]["url"], URL)

    def test_expired_shared_deadline_never_enters_the_https_handler(self):
        with mock.patch.object(http._DeadlineHTTPSHandler, "https_open") as handler:
            rows = deepseek.search_deepseek("x", KEY, deadline=time.monotonic() - 1)
        handler.assert_not_called()
        self.assertEqual(rows[0]["kind"], "timeout")

    def test_known_http_failures_and_network_errors_have_specific_kinds(self):
        for status, kind in [(400, "provider"), (401, "invalid"), (403, "provider"), (408, "timeout"),
                             (413, "provider"), (500, "error"), (504, "timeout")]:
            with self.subTest(status=status), mock.patch.object(deepseek, "urlopen_retry", side_effect=http_error(status, KEY)):
                row = deepseek.search_deepseek("x", KEY)[0]
            self.assertEqual(row["error_type"], kind)
            self.assertNotIn(KEY, row["error"])
        for exc, kind in ((TimeoutError(KEY), "timeout"), (urllib.error.URLError(KEY), "network")):
            with self.subTest(exc=type(exc).__name__), mock.patch.object(deepseek, "urlopen_retry", side_effect=exc):
                row = deepseek.search_deepseek("x", KEY)[0]
            self.assertEqual(row["kind"], kind)
            self.assertNotIn(KEY, row["error"])

    def test_real_shared_opener_does_not_follow_redirect_or_leak_bearer(self):
        for status, location in ((301, "/new-path"), (302, "/new-path"), (303, "https://other.example/"),
                                 (307, "https://other.example/"), (308, "https://other.example/")):
            headers = Message()
            headers["Location"] = location
            redirect = urllib.response.addinfourl(io.BytesIO(), headers, deepseek.DEEPSEEK_SEARCH_URL, status)
            redirect.msg = "Redirect"
            with self.subTest(status=status), mock.patch.object(
                http._DeadlineHTTPSHandler, "https_open", return_value=redirect,
            ) as opened:
                rows = deepseek.search_deepseek("x", KEY)
            opened.assert_called_once()
            self.assertTrue(redirect.fp.closed)
            self.assertIn("unexpected redirect", rows[0]["error"])
            self.assertNotIn(KEY, rows[0]["error"])
