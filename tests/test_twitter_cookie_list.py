"""Tests for normalizing Twitter/X cookie lists and wrapped cookie formats."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from multi_search_mcp.src.providers.xkit import TwitterCookiesMissing, load_twitter_cookies
from multi_search_mcp.src.scrape.scrapers.twitter import scrape_url_twitter
from multi_search_mcp.src.search.searchers.twitter import search_twitter

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "twitter-cookies"


class TwitterCookieListNormalizationTests(unittest.TestCase):
    def write_temp_json(self, content: str, *, encoding: str = "utf-8") -> Path:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "cookies.json"
        path.write_text(content, encoding=encoding)
        return path

    def test_map_shape_preserves_existing_behavior(self):
        loaded = load_twitter_cookies(str(FIXTURES / "map.json"))
        self.assertEqual(
            loaded,
            {
                "auth_token": "fixture-map-auth-token-0001",
                "ct0": "fixture-map-ct0-token-0001",
                "guest_id": "v1%3A0000000001",
            },
        )
        self.assertEqual(load_twitter_cookies(dict(loaded)), loaded)

    def test_list_shape_filters_domains_and_prefers_x_over_twitter(self):
        loaded = load_twitter_cookies(str(FIXTURES / "browser-export-list.json"))
        self.assertEqual(
            loaded,
            {
                "ct0": "fixture-x-ct0-winner-0002",
                "auth_token": "fixture-list-auth-token-0002",
                "guest_id": "fixture-guest-new-0002",
                "lang": "en",
                "kdt": "fixture-kdt-empty-dom-0002",
                "twid": "fixture-twid-no-dom-0002",
            },
        )

    def test_wrapped_list_and_wrapped_map_shapes_unwrap_when_top_level_lacks_auth_token(self):
        self.assertEqual(
            load_twitter_cookies(str(FIXTURES / "wrapped-list.json")),
            {
                "auth_token": "fixture-wrapped-list-auth-0003",
                "ct0": "fixture-wrapped-x-ct0-0003",
            },
        )
        self.assertEqual(
            load_twitter_cookies(str(FIXTURES / "wrapped-map.json")),
            {
                "auth_token": "fixture-wrapped-map-auth-0004",
                "ct0": "fixture-wrapped-map-ct0-0004",
                "guest_id": "v1%3A0000000004",
            },
        )

    def test_dict_input_follows_same_wrapper_normalization(self):
        wrapped = json.loads((FIXTURES / "wrapped-list.json").read_text(encoding="utf-8"))
        self.assertEqual(
            load_twitter_cookies(wrapped),
            {
                "auth_token": "fixture-wrapped-list-auth-0003",
                "ct0": "fixture-wrapped-x-ct0-0003",
            },
        )

    def test_top_level_auth_token_prevents_unwrapping_cookies_field(self):
        loaded = load_twitter_cookies(str(FIXTURES / "wrapped-with-top-level-auth.json"))
        self.assertEqual(
            loaded,
            {
                "auth_token": "fixture-top-auth-0005",
                "ct0": "fixture-top-ct0-0005",
                "cookies": "fixture-top-cookies-field-0005",
            },
        )

    def test_bom_utf8_list_file_is_tolerated(self):
        raw = (FIXTURES / "browser-export-list.json").read_text(encoding="utf-8")
        path = self.write_temp_json(raw, encoding="utf-8-sig")
        loaded = load_twitter_cookies(str(path))
        self.assertEqual(loaded["auth_token"], "fixture-list-auth-token-0002")
        self.assertEqual(loaded["ct0"], "fixture-x-ct0-winner-0002")

    def test_x_domain_wins_regardless_of_entry_order_and_later_same_tier_wins(self):
        x_first = [
            {"name": "auth_token", "value": "fixture-auth-x", "domain": ".x.com"},
            {"name": "auth_token", "value": "fixture-auth-tw", "domain": ".twitter.com"},
            {"name": "ct0", "value": "fixture-ct0-x-old", "domain": "x.com"},
            {"name": "ct0", "value": "fixture-ct0-x-new", "domain": ".api.x.com"},
            {"name": "lang", "value": "fr", "domain": "twitter.com"},
            {"name": "lang", "value": "ja", "domain": ".mobile.twitter.com"},
            {"name": "twid", "value": "fixture-twid-x", "domain": "x.com"},
            {"name": "twid", "value": "fixture-twid-empty", "domain": ""},
        ]
        path = self.write_temp_json(json.dumps(x_first))
        self.assertEqual(
            load_twitter_cookies(str(path)),
            {
                "auth_token": "fixture-auth-x",
                "ct0": "fixture-ct0-x-new",
                "lang": "ja",
                "twid": "fixture-twid-x",
            },
        )

    def test_unrelated_and_spoofed_domains_are_dropped(self):
        entries = [
            {"name": "auth_token", "value": "fixture-valid-auth", "domain": "x.com"},
            {"name": "ct0", "value": "fixture-valid-ct0", "domain": "twitter.com"},
            {"name": "extra_1", "value": "bad-1", "domain": "notx.com"},
            {"name": "extra_2", "value": "bad-2", "domain": "x.com.evil.example"},
            {"name": "extra_3", "value": "bad-3", "domain": "evil-twitter.com"},
            {"name": "extra_4", "value": "bad-4", "domain": "."},
        ]
        path = self.write_temp_json(json.dumps(entries))
        self.assertEqual(
            load_twitter_cookies(str(path)),
            {"auth_token": "fixture-valid-auth", "ct0": "fixture-valid-ct0"},
        )

    def test_invalid_list_entries_raise_without_echoing_cookie_names_or_values(self):
        cases = [
            ("fixture-missing-value", str(FIXTURES / "invalid-entry-missing-value.json"), ("fixture-secret-auth-0007", "ct0", "auth_token")),
            ("missing-name", json.dumps([{"value": "secret-val-missing-name", "domain": ".x.com"}]), ("secret-val-missing-name",)),
            ("non-object-entry", json.dumps(["secret-string-entry"]), ("secret-string-entry",)),
            ("non-string-domain-int", json.dumps([{"name": "secret_cookie_name", "value": "secret-cookie-val", "domain": 123}]), ("secret_cookie_name", "secret-cookie-val")),
            ("non-string-domain-null", json.dumps([{"name": "secret_cookie_name", "value": "secret-cookie-val", "domain": None}]), ("secret_cookie_name", "secret-cookie-val")),
            ("non-string-value", json.dumps([{"name": "secret_cookie_name", "value": 99999, "domain": ".x.com"}]), ("secret_cookie_name", "99999")),
            ("empty-name", json.dumps([{"name": "   ", "value": "secret-cookie-val", "domain": ".x.com"}]), ("secret-cookie-val",)),
            ("wrapped-non-container", json.dumps({"cookies": "secret-raw-string"}), ("secret-raw-string",)),
        ]
        for label, target, forbidden_substrings in cases:
            with self.subTest(case=label):
                cookie_arg = target if target.endswith(".json") else str(self.write_temp_json(target))
                with self.assertRaises(ValueError) as ctx:
                    load_twitter_cookies(cookie_arg)
                message = str(ctx.exception)
                for secret in forbidden_substrings:
                    self.assertNotIn(secret, message)

    def test_missing_credentials_after_normalization_raises_missing_and_never_echoes(self):
        cases = [
            ("missing-ct0-fixture", str(FIXTURES / "missing-ct0-list.json"), ("fixture-secret-auth-only-0006", "fixture-secret-foreign-ct0-0006", "auth_token", "ct0")),
            ("missing-auth-token", json.dumps([{"name": "ct0", "value": "secret-ct0-only", "domain": ".x.com"}]), ("secret-ct0-only", "auth_token", "ct0")),
            ("empty-ct0-value", json.dumps([{"name": "auth_token", "value": "secret-auth", "domain": ".x.com"}, {"name": "ct0", "value": "   ", "domain": ".x.com"}]), ("secret-auth", "auth_token", "ct0")),
            ("empty-list", "[]", ("auth_token", "ct0")),
            ("empty-object-file", "{}", ("auth_token", "ct0")),
            ("empty-wrapped-list", json.dumps({"cookies": []}), ("auth_token", "ct0")),
        ]
        for label, target, forbidden_substrings in cases:
            with self.subTest(case=label):
                cookie_arg = target if target.endswith(".json") else str(self.write_temp_json(target))
                with self.assertRaises(TwitterCookiesMissing) as ctx:
                    load_twitter_cookies(cookie_arg)
                message = str(ctx.exception)
                for secret in forbidden_substrings:
                    self.assertNotIn(secret, message)

    def test_missing_ct0_dict_input_raises_missing_and_never_echoes(self):
        with self.assertRaises(TwitterCookiesMissing) as ctx:
            load_twitter_cookies({"auth_token": "secret-dict-auth-only"})
        message = str(ctx.exception)
        self.assertNotIn("secret-dict-auth-only", message)
        self.assertNotIn("auth_token", message)
        self.assertNotIn("ct0", message)

    def test_missing_file_still_raises_twitter_cookies_missing_with_short_home_path(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"HOME": home, "USERPROFILE": home}):
            missing = Path(home) / ".mcp-twikit" / "cookies.json"
            with self.assertRaises(TwitterCookiesMissing) as ctx:
                load_twitter_cookies(str(missing))
        message = str(ctx.exception)
        self.assertIn(os.path.join("~", ".mcp-twikit", "cookies.json"), message)
        self.assertNotIn(home, message)

    def test_search_twitter_marks_missing_credentials_after_normalization_as_missing_key(self):
        rows = search_twitter("query", cookies=str(FIXTURES / "missing-ct0-list.json"), timeout=1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].get("error_type"), "missing_key")
        self.assertNotIn("fixture-secret-auth-only-0006", rows[0]["error"])
        self.assertNotIn("fixture-secret-foreign-ct0-0006", rows[0]["error"])

    def test_search_twitter_does_not_mark_malformed_list_entry_as_missing_key(self):
        rows = search_twitter("query", cookies=str(FIXTURES / "invalid-entry-missing-value.json"), timeout=1)
        self.assertEqual(len(rows), 1)
        self.assertNotIn("error_type", rows[0])
        self.assertNotIn("fixture-secret-auth-0007", rows[0]["error"])

    def test_search_and_scrape_pass_normalized_dict_to_xkit_client(self):
        expected = {
            "ct0": "fixture-x-ct0-winner-0002",
            "auth_token": "fixture-list-auth-token-0002",
            "guest_id": "fixture-guest-new-0002",
            "lang": "en",
            "kdt": "fixture-kdt-empty-dom-0002",
            "twid": "fixture-twid-no-dom-0002",
        }
        tweet = SimpleNamespace(
            id="1",
            text="post",
            full_text="Normalized cookie post",
            user=SimpleNamespace(screen_name="fixture"),
            reply_count=0,
            favorite_count=1,
            retweet_count=0,
            replies=None,
        )
        client = SimpleNamespace(
            set_cookies=mock.Mock(),
            search_tweet=mock.AsyncMock(return_value=[tweet]),
            get_tweet_by_id=mock.AsyncMock(return_value=tweet),
            http=SimpleNamespace(aclose=mock.AsyncMock()),
        )
        with mock.patch.dict(sys.modules, {"xkit": SimpleNamespace(Client=mock.Mock(return_value=client)), "twikit": None}):
            search_rows = search_twitter("query", cookies=str(FIXTURES / "browser-export-list.json"), timeout=1)
            scrape_result = scrape_url_twitter(
                "https://x.com/fixture/status/1",
                cookies=str(FIXTURES / "browser-export-list.json"),
                timeout=1,
            )
        self.assertEqual(len(search_rows), 1)
        self.assertNotIn("error", search_rows[0])
        self.assertNotIn("error", scrape_result)
        self.assertEqual(client.set_cookies.call_args_list, [mock.call(expected), mock.call(expected)])


if __name__ == "__main__":
    unittest.main()
