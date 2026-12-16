"""Offline Brave error codes, quota windows and CLI key rotation."""
import gzip
import io
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from multi_search_mcp import cli
from multi_search_mcp.src.search.searchers import brave
from multi_search_mcp.src.state import key_state
from multi_search_mcp.src.state.state_store import StateStore
from tests.test_balance_passive import BRAVE_PAYLOAD, FakeResponse
from tests.test_provider_error_classification import http_error


class BraveFailoverTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        patch = mock.patch.dict(os.environ, {"HOME": temp.name, "USERPROFILE": temp.name}, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        home = Path(temp.name) / ".multi-search"
        home.mkdir()
        self.keys = ["fixture-first", "fixture-second"]
        (home / "keys.json").write_text(json.dumps({"brave": self.keys}), encoding="utf-8")
        self.manager = key_state.SQLiteKeyManager(StateStore(home / "state.sqlite"))

    def search(self, error):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(brave, "urlopen_retry", side_effect=[error, FakeResponse(BRAVE_PAYLOAD)]) as fetch:
            status = cli.main(["search", "--source", "brave", "--no-fetch", "--", "test"], stdout=out, stderr=err)
        self.assertEqual(status, 0, err.getvalue())
        self.assertIn("https://example.com/brave", out.getvalue())
        self.assertEqual([call.args[0].get_header("X-subscription-token") for call in fetch.call_args_list], self.keys)
        return next(row for row in self.manager.status_rows("brave") if row["failure_count"])

    def test_invalid_422_rotates_and_records_an_auth_strike(self):
        raw = gzip.compress(json.dumps({"error": {"code": "SUBSCRIPTION_TOKEN_INVALID"}}).encode())
        failed = self.search(http_error(422, headers={"Content-Encoding": "gzip"}, raw=raw))
        self.assertEqual((failed["status"], failed["invalid_strikes"]), ("transient_invalid", 1))

    def test_missing_grant_rotates_without_marking_a_valid_key_bad(self):
        failed = self.search(http_error(403, {"error": {"code": "API_KEY_NOT_GRANTED"}}))
        self.assertEqual((failed["status"], failed["invalid_strikes"]), ("active", 0))

    def test_validation_and_generic_permission_errors_do_not_rotate(self):
        for status, code, kind, rotate in (
            (422, "VALIDATION", "provider", False),
            (422, "unknown", "provider", False),
            (403, "FORBIDDEN", "provider", False),
            (403, "API_KEY_PLAN_INACTIVE", "provider", True),
            (403, "API_KEY_EXPIRED", "invalid", True),
            (403, "SUBSCRIPTION_TOKEN_INACTIVE", "invalid", True),
            (403, "SUBSCRIPTION_TOKEN_DEACTIVATED", "invalid", True),
            (402, "CREDIT_EXHAUSTED", "quota_exhausted", True),
        ):
            error = http_error(status, {"error": {"code": code, "detail": "invalid api key"}})
            with self.subTest(code=code), mock.patch.object(brave, "urlopen_retry", side_effect=error):
                outcome = self.manager.classify_result("brave", brave.search_brave("test", "fixture"))
                self.assertEqual((outcome.error_type, outcome.retryable), (kind, rotate))

    def test_monthly_header_exhaustion_survives_the_24_hour_state_cap(self):
        error = http_error(429, {}, {
            "X-RateLimit-Limit": "50, 2000", "X-RateLimit-Remaining": "49, 0",
            "X-RateLimit-Reset": "1, 123456",
        })
        now = datetime(2026, 12, 16, tzinfo=timezone.utc)
        with mock.patch.object(key_state, "_now", return_value=now):
            failed = self.search(error)
        until = now + timedelta(seconds=123456)
        self.assertEqual(failed["status"], "quota_exhausted")
        self.assertEqual(datetime.fromisoformat(failed["exhausted_until"]), until)
        with mock.patch.object(key_state, "_now", return_value=until - timedelta(seconds=1)):
            self.assertEqual(self.manager.candidates("brave", self.keys[0]), [])
        with mock.patch.object(key_state, "_now", return_value=until):
            self.assertEqual(len(self.manager.candidates("brave", self.keys[0])), 1)

    def test_window_selection_ignores_an_unlimited_monthly_bucket(self):
        for status, code, limit, remaining, reset, kind, seconds in (
            (429, "", "50, 0", "0, 0", "1, 99999", "rate_limit", 1),
            (429, "", "", "49, 0", "1, 123456", "quota_exhausted", 123456),
            (429, "", "50, 10, 100", "49, 5, 0", "1, 99999, 2", "rate_limit", 2),
            (429, "RATE_LIMITED", "50, 20", "0, 14", "1, 123456", "rate_limit", 1),
            (429, "QUOTA_LIMITED", "", "", "1, 123456", "quota_exhausted", 123456),
            (402, "USAGE_LIMIT_EXCEEDED", "50, 0", "3, 0", "1, 123456", "quota_exhausted", 123456),
        ):
            error = http_error(status, {"error": {"code": code}}, {
                "X-RateLimit-Limit": limit, "X-RateLimit-Remaining": remaining, "X-RateLimit-Reset": reset,
            })
            with self.subTest(code=code, limit=limit), mock.patch.object(brave, "urlopen_retry", side_effect=error):
                row = brave.search_brave("test", "fixture")[0]
                self.assertEqual((row["kind"], row["retry_after"]), (kind, seconds))

    def test_missing_monthly_hint_falls_back_to_leap_year_utc_month_boundary(self):
        now = datetime(2028, 2, 28, 12, tzinfo=timezone.utc)
        error = http_error(429, {"error": {"code": "QUOTA_LIMITED"}}, {"X-RateLimit-Reset": "1, inf"})
        with mock.patch.object(brave, "datetime") as clock, mock.patch.object(brave, "urlopen_retry", side_effect=error):
            clock.now.return_value = now
            self.assertEqual(brave.search_brave("test", "fixture")[0]["retry_after"], 36 * 3600)
