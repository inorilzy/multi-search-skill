"""X Chrome login: capture only x.com cookies, verify with xkit, persist without plaintext."""
from __future__ import annotations

import io
import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from multi_search_mcp import cli
from multi_search_mcp.src.plugins import chrome_session as chrome
from multi_search_mcp.src.plugins.login import logout
from multi_search_mcp.src.providers import xkit
from multi_search_mcp.src.state.key_state import key_fingerprint
from multi_search_mcp.src.state.keys import write_keys_file_atomic
from tests.test_chrome_session import _FakeChrome, _cdp_handler, _cookie

_X_HOME = "https://x.com/home"
_AUTH = "synthetic-x-auth-token-0001"
_CT0 = "synthetic-x-ct0-0001"
_EXPIRES = int(time.time()) + 86400 * 30


def _x(name, value, **overrides):
    return _cookie(name, value, **{"domain": ".x.com", "expires": _EXPIRES, "session": False, **overrides})


class TwitterCaptureTests(unittest.TestCase):
    def capture(self, cookies):
        return chrome._capture_cookies(cookies, "twitter", ("https://x.com/",))

    def test_only_x_domains_are_kept_with_expiry_for_required_cookies(self):
        record = self.capture([
            _x("auth_token", _AUTH), _x("ct0", _CT0, domain="x.com", expires=-1, session=True),
            _x("twid", "u%3D42"), _x("personalization_id", '"v1_quoted=="'),
            _x("auth_token", "foreign-twitter", domain=".twitter.com"),
            _x("ct0", "foreign-sub", domain="api.x.com"), _x("evil", "suffix", domain="evilx.com"),
        ])
        self.assertEqual(record["cookies"], {"auth_token": _AUTH, "ct0": _CT0, "twid": "u%3D42",
                                             "personalization_id": '"v1_quoted=="'})
        self.assertEqual(record["expires"], {"auth_token": _EXPIRES, "ct0": None})
        self.assertEqual(set(record), {"cookie_header", "login_id", "cookies", "expires"})

    def test_missing_ct0_or_auth_token_is_not_complete(self):
        self.assertIsNone(self.capture([_x("auth_token", _AUTH)]))
        self.assertIsNone(self.capture([_x("ct0", _CT0), _x("auth_token", _AUTH, domain=".twitter.com")]))
        with self.assertRaises(chrome.ChromeSessionError):
            self.capture([_x("auth_token", _AUTH + "\r\nInjected"), _x("ct0", _CT0)])

    def test_unsafe_non_session_cookies_are_skipped_not_fatal(self):
        # Real x.com sessions carry Google One Tap's g_state, a JSON value with quotes/commas,
        # and __cuid on both x.com and .x.com; neither may block an otherwise valid login.
        record = self.capture([
            _x("auth_token", _AUTH), _x("ct0", _CT0),
            _x("g_state", '{"i_l":0,"i_ll":1}', domain="x.com"),
            _x("__cuid", "first", domain="x.com"), _x("__cuid", "second"),
        ])
        self.assertEqual(record["cookies"], {"auth_token": _AUTH, "ct0": _CT0, "__cuid": "first"})
        self.assertNotIn("g_state", record["cookie_header"])
        with self.assertRaises(chrome.ChromeSessionError):
            self.capture([_x("auth_token", _AUTH), _x("auth_token", "other", domain="x.com"), _x("ct0", _CT0)])

    def test_capture_session_opens_x_home_and_waits_for_ct0(self):
        handler = _cdp_handler(urls=["https://x.com/i/flow/login", _X_HOME],
                               cookies=[[_x("auth_token", _AUTH)], [_x("auth_token", _AUTH), _x("ct0", _CT0)]])
        with _FakeChrome(handler) as server:
            record = chrome.capture_session("twitter", port=server.port, timeout=3)
        self.assertEqual(record["cookies"], {"auth_token": _AUTH, "ct0": _CT0})
        self.assertEqual(server.requests[0]["params"], {"url": _X_HOME})
        cookie_requests = [row["params"] for row in server.requests if row["method"] == "Network.getCookies"]
        self.assertEqual(cookie_requests, [{"urls": ["https://x.com/"]}] * 2)


class TwitterChromeLoginTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="x-chrome-login-")
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.config = self.home / "config.json"
        self.config.write_text("{}", encoding="utf-8")
        environment = mock.patch.dict(os.environ, {
            "HOME": temporary.name, "USERPROFILE": temporary.name, "MULTI_SEARCH_CHROME_DEBUG_PORT": "9222",
            "MULTI_SEARCH_CONFIG": str(self.config), "TWITTER_COOKIES_PATH": "",
        })
        environment.start()
        self.addCleanup(environment.stop)
        self.managed = self.home / ".multi-search" / "twitter-cookies.json"
        self.session = self.home / ".multi-search" / "twitter-session.json"
        self.keys = self.home / ".multi-search" / "keys.json"
        self.record = {"cookie_header": f"auth_token={_AUTH}; ct0={_CT0}", "login_id": "id",
                       "cookies": {"auth_token": _AUTH, "ct0": _CT0, "twid": "u%3D42"},
                       "expires": {"auth_token": _EXPIRES, "ct0": None}}

    def run_login(self, user=None, error=None):
        client = SimpleNamespace(set_cookies=mock.Mock(), http=SimpleNamespace(aclose=mock.AsyncMock()),
                                 user=mock.AsyncMock(return_value=user, side_effect=error))
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("multi_search_mcp.src.plugins.chrome_session.capture_session", return_value=self.record), \
                mock.patch.dict(sys.modules, {"xkit": SimpleNamespace(Client=mock.Mock(return_value=client))}):
            code = cli.main(["login", "twitter", "--method", "chrome", "--format", "jsonl"], stdout=out, stderr=err)
        text = out.getvalue() + err.getvalue()
        self.assertNotIn(_AUTH, text)
        self.assertNotIn(_CT0, text)
        return code, [json.loads(line) for line in out.getvalue().splitlines()], client

    def user(self):
        return SimpleNamespace(screen_name="handle", id=42, name="Display Name")

    def test_success_saves_cookies_inline_in_keys_json_and_plaintext_free_metadata(self):
        write_keys_file_atomic(self.keys, {"brave": "unrelated-key", "twitter": "~/old-cookies.json"})
        code, events, client = self.run_login(self.user())
        self.assertEqual(code, 0)
        client.set_cookies.assert_called_once_with(self.record["cookies"])
        self.assertEqual(events[-1]["event"], "complete")
        self.assertEqual(events[-1]["message"], "已从 Chrome 保存 X 登录会话：@handle")
        self.assertFalse(events[-1]["path_conflict"])
        # Cookies live inline in keys.json; no separate cookie file is written.
        self.assertEqual(json.loads(self.keys.read_text()), {"brave": "unrelated-key", "twitter": self.record["cookies"]})
        self.assertFalse(self.managed.exists())
        text = self.session.read_text()
        self.assertNotIn(_AUTH, text)
        self.assertNotIn(_CT0, text)
        metadata = json.loads(text)
        self.assertEqual(set(metadata), set(xkit.TWITTER_SESSION_FIELDS))
        self.assertEqual({k: metadata[k] for k in ("source", "screen_name", "user_id", "name", "status",
                                                   "auth_token_fp", "ct0_fp", "auth_token_expires_at")},
                         {"source": "chrome", "screen_name": "handle", "user_id": "42", "name": "Display Name",
                          "status": "valid", "auth_token_fp": key_fingerprint(_AUTH),
                          "ct0_fp": key_fingerprint(_CT0), "auth_token_expires_at": _EXPIRES})
        self.assertIsInstance(metadata["verified_at"], int)
        self.assertEqual(xkit.read_twitter_session(), metadata)
        if os.name == "posix":
            for path in (self.keys, self.session):
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_verification_failure_keeps_existing_keys_and_never_echoes(self):
        write_keys_file_atomic(self.keys, {"twitter": {"auth_token": "previous", "ct0": "previous"}})
        before = self.keys.read_bytes()
        code, events, _ = self.run_login(error=RuntimeError(f"401 auth_token={_AUTH}"))
        self.assertEqual(code, 1)
        self.assertEqual(events[-1]["error_kind"], "verification")
        self.assertIn("原有 Cookie 未覆盖", events[-1]["message"])
        self.assertNotIn("401", events[-1]["message"])
        self.assertEqual(self.keys.read_bytes(), before)
        self.assertFalse(self.session.exists())
        self.assertFalse(self.managed.exists())

    def test_settings_or_env_cookie_path_still_saves_keys_and_reports_it_shadows_them(self):
        other = str(self.home / "other.json")
        for env, config in (({}, {"twitter_cookies_path": other}), ({"TWITTER_COOKIES_PATH": other}, {})):
            with self.subTest(env=bool(env)), mock.patch.dict(os.environ, env):
                self.config.write_text(json.dumps(config), encoding="utf-8")
                write_keys_file_atomic(self.keys, {"twitter": other})
                code, events, _ = self.run_login(self.user())
                self.assertEqual(code, 0)
                self.assertTrue(events[-1]["path_conflict"])
                self.assertIn("Cookie 文件路径优先", events[-1]["message"])
                self.assertEqual(json.loads(self.keys.read_text()), {"twitter": self.record["cookies"]})
                self.assertFalse(self.managed.exists())
                self.assertTrue(self.session.exists())

    def test_without_cookie_path_there_is_no_conflict(self):
        code, events, _ = self.run_login(self.user())
        self.assertEqual(code, 0)
        self.assertFalse(events[-1]["path_conflict"])
        self.assertEqual(json.loads(self.keys.read_text()), {"twitter": self.record["cookies"]})

    def test_logout_removes_session_metadata_and_keys_entry(self):
        self.run_login(self.user())
        self.assertTrue(self.session.exists())
        result = logout("twitter")
        self.assertTrue(result["removed"])
        self.assertFalse(self.session.exists())
        self.assertNotIn("twitter", json.loads(self.keys.read_text()))
        self.assertFalse(logout("twitter")["removed"])


if __name__ == "__main__":
    unittest.main()
