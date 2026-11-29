"""Twitter/X session status resolution, verification, CLI formatting, and secret redaction."""
from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from multi_search_mcp import cli
from multi_search_mcp.src.providers import xkit
from multi_search_mcp.src.providers.xkit_session import twitter_session_status
from multi_search_mcp.src.state.key_state import key_fingerprint
from multi_search_mcp.src.state.keys import write_keys_file_atomic
from multi_search_mcp.src.support.config_db import ConfigDatabase
from tests.desktop_schema import create_config_db


_AUTH = "synthetic-session-auth-token-ab12"
_CT0 = "synthetic-session-ct0-value-cd34"
_OTHER_AUTH = "synthetic-other-auth-token-ef56"
_OTHER_CT0 = "synthetic-other-ct0-value-gh78"


def _fake_xkit(user=None, error=None, *, delay: float = 0.0):
    async def _user():
        if delay:
            await asyncio.sleep(delay)
        if error is not None:
            raise error
        return user

    client = SimpleNamespace(
        set_cookies=mock.Mock(),
        http=SimpleNamespace(aclose=mock.AsyncMock()),
        user=mock.AsyncMock(side_effect=_user),
    )
    return client, SimpleNamespace(Client=mock.Mock(return_value=client))


class TwitterSessionStatusTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="x-session-status-")
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.config_path = self.home / "config.json"
        self.config_path.write_text("{}", encoding="utf-8")
        self.config_db_path = self.home / ".multi-search" / "config.sqlite"
        environment = mock.patch.dict(os.environ, {
            "HOME": temporary.name,
            "USERPROFILE": temporary.name,
            "MULTI_SEARCH_CONFIG": str(self.config_path),
            "MULTI_SEARCH_CONFIG_DB": str(self.config_db_path),
            "TWITTER_COOKIES_PATH": "",
        })
        environment.start()
        self.addCleanup(environment.stop)

        self.env_cookies = self.home / "env-cookies.json"
        self.settings_cookies = self.home / "settings-cookies.json"
        self.keys_cookies = self.home / "keys-cookies.json"
        self.keys_path = self.home / ".multi-search" / "keys.json"
        self.session_path = self.home / ".multi-search" / "twitter-session.json"

    def write_cookies(self, path: Path, auth: str = _AUTH, ct0: str = _CT0) -> None:
        write_keys_file_atomic(path, {"auth_token": auth, "ct0": ct0})

    def assert_no_secrets_or_full_home(self, text: str) -> None:
        for secret in (_AUTH, _CT0, _OTHER_AUTH, _OTHER_CT0, str(self.home)):
            self.assertNotIn(secret, text)

    def test_none_source_returns_missing_status(self):
        result = twitter_session_status({})
        self.assertEqual(result, {
            "configured": False,
            "source": "none",
            "path_display": None,
            "auth_token_fp": None,
            "ct0_fp": None,
            "screen_name": None,
            "user_id": None,
            "name": None,
            "auth_token_expires_at": None,
            "verified_at": None,
            "status": "missing",
        })

    def test_env_source_beats_settings_and_keys_file(self):
        self.write_cookies(self.env_cookies, _AUTH, _CT0)
        self.write_cookies(self.settings_cookies, _OTHER_AUTH, _OTHER_CT0)
        self.write_cookies(self.keys_cookies, _OTHER_AUTH, _OTHER_CT0)
        write_keys_file_atomic(self.keys_path, {"twitter": str(self.keys_cookies)})

        with mock.patch.dict(os.environ, {"TWITTER_COOKIES_PATH": str(self.env_cookies)}):
            result = twitter_session_status({"twitter_cookies_path": str(self.settings_cookies)})

        self.assertTrue(result["configured"])
        self.assertEqual(result["source"], "env")
        self.assertEqual(result["path_display"], os.path.join("~", "env-cookies.json"))
        self.assertEqual(result["auth_token_fp"], key_fingerprint(_AUTH))
        self.assertEqual(result["ct0_fp"], key_fingerprint(_CT0))
        self.assertEqual(result["status"], "unverified")
        self.assert_no_secrets_or_full_home(json.dumps(result))

    def test_settings_source_beats_keys_file_and_expands_tilde(self):
        self.write_cookies(self.settings_cookies)
        self.write_cookies(self.keys_cookies, _OTHER_AUTH, _OTHER_CT0)
        write_keys_file_atomic(self.keys_path, {"twitter": str(self.keys_cookies)})

        result = twitter_session_status({"twitter_cookies_path": "~/settings-cookies.json"})

        self.assertTrue(result["configured"])
        self.assertEqual(result["source"], "settings")
        self.assertEqual(result["path_display"], os.path.join("~", "settings-cookies.json"))
        self.assertEqual(result["auth_token_fp"], key_fingerprint(_AUTH))
        self.assertEqual(result["status"], "unverified")
        self.assert_no_secrets_or_full_home(json.dumps(result))

    def test_keys_file_source_used_when_env_and_settings_absent(self):
        self.write_cookies(self.keys_cookies)
        write_keys_file_atomic(self.keys_path, {"twitter": str(self.keys_cookies)})

        result = twitter_session_status({})

        self.assertTrue(result["configured"])
        self.assertEqual(result["source"], "keys_file")
        self.assertEqual(result["path_display"], os.path.join("~", "keys-cookies.json"))
        self.assertEqual(result["auth_token_fp"], key_fingerprint(_AUTH))
        self.assertEqual(result["ct0_fp"], key_fingerprint(_CT0))
        self.assertEqual(result["status"], "unverified")
        self.assert_no_secrets_or_full_home(json.dumps(result))

    def test_keys_file_inline_cookie_object_is_a_configured_source(self):
        # Search accepts an inline {auth_token, ct0} object in keys.json; status must agree.
        write_keys_file_atomic(self.keys_path, {"twitter": {"auth_token": _AUTH, "ct0": _CT0}})

        result = twitter_session_status({})

        self.assertTrue(result["configured"])
        self.assertEqual(result["source"], "keys_file")
        self.assertIsNone(result["path_display"])
        self.assertEqual(result["auth_token_fp"], key_fingerprint(_AUTH))
        self.assertEqual(result["ct0_fp"], key_fingerprint(_CT0))
        self.assertEqual(result["status"], "unverified")
        self.assert_no_secrets_or_full_home(json.dumps(result))

    def test_missing_cookie_file_returns_missing_with_redacted_path(self):
        with mock.patch.dict(os.environ, {"TWITTER_COOKIES_PATH": str(self.home / "absent.json")}):
            result = twitter_session_status({})

        self.assertFalse(result["configured"])
        self.assertEqual(result["source"], "env")
        self.assertEqual(result["path_display"], os.path.join("~", "absent.json"))
        self.assertEqual(result["status"], "missing")
        self.assert_no_secrets_or_full_home(json.dumps(result))

    def test_corrupt_cookie_file_returns_error_without_full_path(self):
        self.env_cookies.write_text("{not-json", encoding="utf-8")
        with mock.patch.dict(os.environ, {"TWITTER_COOKIES_PATH": str(self.env_cookies)}):
            result = twitter_session_status({})

        self.assertFalse(result["configured"])
        self.assertEqual(result["source"], "env")
        self.assertEqual(result["path_display"], os.path.join("~", "env-cookies.json"))
        self.assertEqual(result["status"], "error")
        self.assertTrue(result.get("error"))
        self.assert_no_secrets_or_full_home(json.dumps(result))

    def test_matching_metadata_fingerprints_preserve_identity_and_status(self):
        self.write_cookies(self.keys_cookies)
        write_keys_file_atomic(self.keys_path, {"twitter": str(self.keys_cookies)})
        xkit.write_twitter_session({
            "source": "chrome",
            "screen_name": "alice",
            "user_id": "42",
            "name": "Alice",
            "verified_at": 1700000000,
            "status": "valid",
            "auth_token_fp": key_fingerprint(_AUTH),
            "ct0_fp": key_fingerprint(_CT0),
            "auth_token_expires_at": 1702592000,
        })

        result = twitter_session_status({})

        self.assertEqual(result["status"], "valid")
        self.assertEqual(result["screen_name"], "alice")
        self.assertEqual(result["user_id"], "42")
        self.assertEqual(result["name"], "Alice")
        self.assertEqual(result["verified_at"], 1700000000)
        self.assertEqual(result["auth_token_expires_at"], 1702592000)

    def test_mismatched_metadata_fingerprints_return_unverified_and_clear_identity(self):
        self.write_cookies(self.keys_cookies, _AUTH, _CT0)
        write_keys_file_atomic(self.keys_path, {"twitter": str(self.keys_cookies)})
        xkit.write_twitter_session({
            "source": "chrome",
            "screen_name": "stale_user",
            "user_id": "99",
            "name": "Stale",
            "verified_at": 1700000000,
            "status": "valid",
            "auth_token_fp": key_fingerprint(_OTHER_AUTH),
            "ct0_fp": key_fingerprint(_OTHER_CT0),
            "auth_token_expires_at": 1702592000,
        })

        result = twitter_session_status({})

        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["auth_token_fp"], key_fingerprint(_AUTH))
        self.assertEqual(result["ct0_fp"], key_fingerprint(_CT0))
        self.assertIsNone(result["screen_name"])
        self.assertIsNone(result["user_id"])
        self.assertIsNone(result["name"])
        self.assertIsNone(result["auth_token_expires_at"])
        self.assertIsNone(result["verified_at"])

    def test_verify_valid_writes_metadata_with_actual_source(self):
        self.write_cookies(self.env_cookies)
        user = SimpleNamespace(screen_name="verified_handle", id=777, name="Verified Name")
        client, fake_module = _fake_xkit(user=user)

        with mock.patch.dict(os.environ, {"TWITTER_COOKIES_PATH": str(self.env_cookies)}), \
             mock.patch.dict(sys.modules, {"xkit": fake_module}):
            result = twitter_session_status({}, verify=True)

        client.set_cookies.assert_called_once_with({"auth_token": _AUTH, "ct0": _CT0})
        client.http.aclose.assert_awaited_once()
        self.assertEqual(result["status"], "valid")
        self.assertEqual(result["source"], "env")
        self.assertEqual(result["screen_name"], "verified_handle")
        self.assertEqual(result["user_id"], "777")
        self.assertEqual(result["name"], "Verified Name")
        self.assertIsNone(result["auth_token_expires_at"])
        self.assertIsInstance(result["verified_at"], int)

        stored = xkit.read_twitter_session()
        self.assertIsNotNone(stored)
        self.assertEqual(stored["source"], "env")
        self.assertEqual(stored["status"], "valid")
        self.assertEqual(stored["screen_name"], "verified_handle")
        self.assertEqual(stored["auth_token_fp"], key_fingerprint(_AUTH))
        self.assert_no_secrets_or_full_home(self.session_path.read_text(encoding="utf-8"))
        self.assert_no_secrets_or_full_home(json.dumps(result))

    def test_verify_auth_failure_updates_metadata_to_invalid_and_scrubs_error(self):
        self.write_cookies(self.settings_cookies)
        xkit.write_twitter_session({
            "source": "settings",
            "screen_name": "old_handle",
            "user_id": "42",
            "name": "Old Name",
            "verified_at": 1700000000,
            "status": "valid",
            "auth_token_fp": key_fingerprint(_AUTH),
            "ct0_fp": key_fingerprint(_CT0),
            "auth_token_expires_at": None,
        })
        _, fake_module = _fake_xkit(
            error=RuntimeError(f"HTTP 401 auth_token={_AUTH} token={_CT0} file={self.settings_cookies}"),
        )

        with mock.patch.dict(sys.modules, {"xkit": fake_module}):
            result = twitter_session_status({"twitter_cookies_path": str(self.settings_cookies)}, verify=True)

        self.assertEqual(result["status"], "invalid")
        self.assertEqual(result["screen_name"], "old_handle")
        self.assertIsInstance(result["verified_at"], int)
        self.assertGreaterEqual(result["verified_at"], 1700000000)
        stored = xkit.read_twitter_session()
        self.assertEqual(stored["status"], "invalid")
        self.assertEqual(stored["source"], "settings")
        self.assert_no_secrets_or_full_home(json.dumps(result))
        self.assert_no_secrets_or_full_home(self.session_path.read_text(encoding="utf-8"))

    def test_verify_rate_limit_or_network_error_keeps_stored_metadata_status(self):
        self.write_cookies(self.keys_cookies)
        write_keys_file_atomic(self.keys_path, {"twitter": str(self.keys_cookies)})
        xkit.write_twitter_session({
            "source": "chrome",
            "screen_name": "alice",
            "user_id": "42",
            "name": "Alice",
            "verified_at": 1700000000,
            "status": "valid",
            "auth_token_fp": key_fingerprint(_AUTH),
            "ct0_fp": key_fingerprint(_CT0),
            "auth_token_expires_at": 1702592000,
        })
        for exc in (
            RuntimeError(f"429 TooManyRequests {_AUTH}"),
            ConnectionError(f"connection reset {_CT0} at {self.keys_cookies}"),
        ):
            with self.subTest(exc=type(exc).__name__):
                _, fake_module = _fake_xkit(error=exc)
                with mock.patch.dict(sys.modules, {"xkit": fake_module}):
                    result = twitter_session_status({}, verify=True)

                self.assertEqual(result["status"], "error")
                self.assertEqual(result["screen_name"], "alice")
                self.assertEqual(result["verified_at"], 1700000000)
                self.assertTrue(result.get("error"))
                self.assert_no_secrets_or_full_home(json.dumps(result))
                stored = xkit.read_twitter_session()
                self.assertEqual(stored["status"], "valid")
                self.assertEqual(stored["verified_at"], 1700000000)

    def test_verify_timeout_returns_error_without_updating_metadata(self):
        self.write_cookies(self.keys_cookies)
        write_keys_file_atomic(self.keys_path, {"twitter": str(self.keys_cookies)})
        _, fake_module = _fake_xkit(
            user=SimpleNamespace(screen_name="alice", id=42, name="Alice"),
            delay=0.2,
        )

        with mock.patch.dict(sys.modules, {"xkit": fake_module}):
            result = twitter_session_status({}, verify=True, timeout=0.01)

        self.assertEqual(result["status"], "error")
        self.assertFalse(self.session_path.exists())
        self.assert_no_secrets_or_full_home(json.dumps(result))


class TwitterSessionCliTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="x-session-cli-")
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.config_path = self.home / "config.json"
        self.config_path.write_text("{}", encoding="utf-8")
        self.config_db_path = self.home / ".multi-search" / "config.sqlite"
        environment = mock.patch.dict(os.environ, {
            "HOME": temporary.name,
            "USERPROFILE": temporary.name,
            "MULTI_SEARCH_CONFIG": str(self.config_path),
            "MULTI_SEARCH_CONFIG_DB": str(self.config_db_path),
            "TWITTER_COOKIES_PATH": "",
        })
        environment.start()
        self.addCleanup(environment.stop)

        self.cookies_path = self.home / ".multi-search" / "twitter-cookies.json"
        write_keys_file_atomic(self.cookies_path, {"auth_token": _AUTH, "ct0": _CT0})
        write_keys_file_atomic(self.home / ".multi-search" / "keys.json", {"twitter": str(self.cookies_path)})

    def run_cli(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        code = cli.main(argv, stdout=stdout, stderr=stderr)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_cli_defaults_to_json_contract_and_redacts_secrets(self):
        xkit.write_twitter_session({
            "source": "chrome",
            "screen_name": "handle",
            "user_id": "42",
            "name": "Display Name",
            "verified_at": 1700000000,
            "status": "valid",
            "auth_token_fp": key_fingerprint(_AUTH),
            "ct0_fp": key_fingerprint(_CT0),
            "auth_token_expires_at": 1702592000,
        })

        code, stdout, stderr = self.run_cli(["session", "status", "twitter"])

        self.assertEqual(code, 0, stderr)
        payload = json.loads(stdout)
        self.assertEqual(payload, {
            "configured": True,
            "source": "keys_file",
            "path_display": os.path.join("~", ".multi-search", "twitter-cookies.json"),
            "auth_token_fp": key_fingerprint(_AUTH),
            "ct0_fp": key_fingerprint(_CT0),
            "screen_name": "handle",
            "user_id": "42",
            "name": "Display Name",
            "auth_token_expires_at": 1702592000,
            "verified_at": 1700000000,
            "status": "valid",
        })
        self.assertNotIn(_AUTH, stdout)
        self.assertNotIn(_CT0, stdout)
        self.assertNotIn(str(self.home), stdout)

    def test_cli_verify_flag_verifies_via_xkit_and_reads_settings_from_config(self):
        other = self.home / "custom-cookies.json"
        write_keys_file_atomic(other, {"auth_token": _OTHER_AUTH, "ct0": _OTHER_CT0})
        create_config_db(str(self.config_db_path))
        ConfigDatabase(str(self.config_db_path)).write_settings({"twitter_cookies_path": str(other)})
        # Remove MULTI_SEARCH_CONFIG so config.sqlite settings apply.
        env_patch = mock.patch.dict(os.environ, {"MULTI_SEARCH_CONFIG": ""})
        env_patch.start()
        self.addCleanup(env_patch.stop)

        _, fake_module = _fake_xkit(user=SimpleNamespace(screen_name="cli_user", id=101, name="CLI User"))
        with mock.patch.dict(sys.modules, {"xkit": fake_module}):
            code, stdout, stderr = self.run_cli(["session", "status", "twitter", "--verify"])

        self.assertEqual(code, 0, stderr)
        payload = json.loads(stdout)
        self.assertEqual(payload["source"], "settings")
        self.assertEqual(payload["path_display"], os.path.join("~", "custom-cookies.json"))
        self.assertEqual(payload["status"], "valid")
        self.assertEqual(payload["screen_name"], "cli_user")
        self.assertNotIn(_OTHER_AUTH, stdout)
        self.assertNotIn(_OTHER_CT0, stdout)
        self.assertNotIn(str(self.home), stdout)

    def test_cli_text_format_outputs_single_line_summary_without_secrets_or_full_path(self):
        fp = key_fingerprint(_AUTH)
        xkit.write_twitter_session({
            "source": "keys_file",
            "screen_name": "handle",
            "user_id": "42",
            "name": "Display Name",
            "verified_at": 1700000000,
            "status": "valid",
            "auth_token_fp": fp,
            "ct0_fp": key_fingerprint(_CT0),
            "auth_token_expires_at": None,
        })

        code, stdout, stderr = self.run_cli(["session", "status", "twitter", "--format", "text"])

        self.assertEqual(code, 0, stderr)
        lines = stdout.splitlines()
        self.assertEqual(len(lines), 1)
        line = lines[0]
        self.assertIn("X 会话：", line)
        self.assertIn("@handle", line)
        self.assertIn("有效", line)
        self.assertIn(f"auth_token …{fp.split(':')[-1][-4:]}", line)
        self.assertIn("上次验证", line)
        self.assertNotIn(_AUTH, line)
        self.assertNotIn(_CT0, line)
        self.assertNotIn(str(self.home), line)

    def test_cli_text_format_handles_missing_and_error_without_leaking_secrets(self):
        self.cookies_path.unlink()
        code, stdout, stderr = self.run_cli(["session", "status", "twitter", "--format", "text"])
        self.assertEqual(code, 0, stderr)
        self.assertEqual(stdout.strip(), "X 会话：未配置")

        write_keys_file_atomic(self.cookies_path, {"auth_token": _AUTH, "ct0": _CT0})
        _, fake_module = _fake_xkit(error=ConnectionError(f"down {_AUTH} {self.cookies_path}"))
        with mock.patch.dict(sys.modules, {"xkit": fake_module}):
            code, stdout, stderr = self.run_cli(["session", "status", "twitter", "--verify", "--format", "text"])
        self.assertEqual(code, 0, stderr)
        lines = stdout.splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("查询失败", lines[0])
        self.assertNotIn(_AUTH, lines[0])
        self.assertNotIn(_CT0, lines[0])
        self.assertNotIn(str(self.home), lines[0])

    def test_cli_rejects_unknown_provider_or_unsupported_format(self):
        for argv in (
            ["session", "status", "brave"],
            ["session", "status", "twitter", "--format", "markdown"],
        ):
            with self.subTest(argv=argv):
                code, stdout, stderr = self.run_cli(argv)
                self.assertEqual(code, 2)
                self.assertEqual(stdout, "")
                self.assertIn("usage error:", stderr)


if __name__ == "__main__":
    unittest.main()
