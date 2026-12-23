"""Offline regression tests for V06: bounded, non-blocking regular-file Twitter cookie reads."""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from multi_search_mcp.src.providers import xkit
from multi_search_mcp.src.providers.xkit import (
    MAX_COOKIES_FILE_BYTES,
    TwitterCookiesMissing,
    load_twitter_cookies,
)
from multi_search_mcp.src.providers.xkit_session import twitter_session_status


class V06CookieFileReadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="v06-cookies-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.work = self.root / "work"
        self.home.mkdir()
        self.work.mkdir()

        self.old_cwd = os.getcwd()
        os.chdir(self.work)
        self.addCleanup(os.chdir, self.old_cwd)

        self.env_patch = mock.patch.dict(
            os.environ,
            {
                "HOME": str(self.home),
                "USERPROFILE": str(self.home),
                "TWITTER_COOKIES_PATH": "",
            },
        )
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)

    def _make_padded_json(self, total_bytes: int, auth: str, ct0: str, bom: bool = False) -> bytes:
        prefix = b"\xef\xbb\xbf" if bom else b""
        body = json.dumps({"auth_token": auth, "ct0": ct0}, separators=(",", ":")).encode("utf-8")
        assert body.endswith(b"}")
        pad = total_bytes - len(prefix) - len(body)
        assert pad >= 0
        return prefix + body[:-1] + (b" " * pad) + b"}"

    def test_exact_64k_boundary_with_bom_succeeds(self) -> None:
        path = self.root / "exact.json"
        payload = self._make_padded_json(
            MAX_COOKIES_FILE_BYTES,
            "synth-v06-exact-auth-01",
            "synth-v06-exact-ct0-02",
            bom=True,
        )
        self.assertEqual(len(payload), 65_536)
        path.write_bytes(payload)

        loaded = load_twitter_cookies(path)
        self.assertEqual(loaded["auth_token"], "synth-v06-exact-auth-01")
        self.assertEqual(loaded["ct0"], "synth-v06-exact-ct0-02")

        status = twitter_session_status({"twitter_cookies_path": str(path)})
        self.assertTrue(status["configured"])
        self.assertEqual(status["status"], "unverified")

    def test_oversized_file_is_rejected_and_actual_bytes_read_are_capped(self) -> None:
        path = self.root / "oversize.json"
        payload = self._make_padded_json(
            200_000,
            "synth-v06-over-auth-03",
            "synth-v06-over-ct0-04",
        )
        path.write_bytes(payload)

        real_read = os.read
        total_read = 0

        def counting_read(fd: int, size: int) -> bytes:
            nonlocal total_read
            chunk = real_read(fd, size)
            total_read += len(chunk)
            return chunk

        with mock.patch("multi_search_mcp.src.providers.xkit.os.read", side_effect=counting_read):
            with self.assertRaises(ValueError) as ctx:
                load_twitter_cookies(path)
        self.assertIn("64 KiB", str(ctx.exception))
        self.assertNotIn("synth-v06-over-auth-03", str(ctx.exception))
        self.assertLessEqual(total_read, MAX_COOKIES_FILE_BYTES + 1)

        # Also test the exact limit + 1 boundary (65_537 bytes).
        edge = self.root / "edge.json"
        edge.write_bytes(
            self._make_padded_json(
                MAX_COOKIES_FILE_BYTES + 1,
                "synth-v06-edge-auth-05",
                "synth-v06-edge-ct0-06",
            )
        )
        with self.assertRaises(ValueError):
            load_twitter_cookies(edge)
        status = twitter_session_status({"twitter_cookies_path": str(edge)})
        self.assertFalse(status["configured"])
        self.assertEqual(status["status"], "error")
        self.assertIn("64 KiB", status.get("error", ""))

    def test_missing_empty_and_incomplete_cookie_files(self) -> None:
        missing = self.root / "missing.json"
        with self.assertRaises(TwitterCookiesMissing):
            load_twitter_cookies(missing)
        self.assertEqual(
            twitter_session_status({"twitter_cookies_path": str(missing)})["status"],
            "missing",
        )

        empty = self.root / "empty.json"
        empty.write_bytes(b"")
        with self.assertRaises(ValueError):
            load_twitter_cookies(empty)
        self.assertEqual(
            twitter_session_status({"twitter_cookies_path": str(empty)})["status"],
            "error",
        )

        incomplete = self.root / "incomplete.json"
        incomplete.write_text(json.dumps({"auth_token": "synth-only-auth"}), encoding="utf-8")
        with self.assertRaises(TwitterCookiesMissing):
            load_twitter_cookies(incomplete)
        self.assertEqual(
            twitter_session_status({"twitter_cookies_path": str(incomplete)})["status"],
            "missing",
        )

        # Inline dict and empty dict bypass remain supported (M04 regression).
        self.assertEqual(load_twitter_cookies({}), {})
        inline = load_twitter_cookies({"auth_token": "synth-in-auth", "ct0": "synth-in-ct0"})
        self.assertEqual(inline["auth_token"], "synth-in-auth")

    def test_tilde_path_follows_shared_home_contract_and_ignores_cwd_trap(self) -> None:
        trap = self.work / "~" / "cookies.json"
        trap.parent.mkdir(parents=True)
        trap.write_text(
            json.dumps({"auth_token": "synth-trap-auth", "ct0": "synth-trap-ct0"}),
            encoding="utf-8",
        )
        real = self.home / "cookies.json"
        real.write_text(
            json.dumps({"auth_token": "synth-home-auth", "ct0": "synth-home-ct0"}),
            encoding="utf-8",
        )
        # Conflict: USERPROFILE wins over HOME.
        other = self.root / "other-home"
        other.mkdir()
        (other / "cookies.json").write_text(
            json.dumps({"auth_token": "synth-other-auth", "ct0": "synth-other-ct0"}),
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"USERPROFILE": str(other), "HOME": str(self.home)}):
            loaded = load_twitter_cookies(" ~/cookies.json ")
            self.assertEqual(loaded["auth_token"], "synth-other-auth")
            status = twitter_session_status({"twitter_cookies_path": " ~/cookies.json "})
            self.assertEqual(status["status"], "unverified")
            self.assertEqual(status["path_display"], str(Path("~") / "cookies.json"))

        # Empty USERPROFILE falls back to HOME.
        with mock.patch.dict(os.environ, {"USERPROFILE": "", "HOME": str(self.home)}):
            loaded = load_twitter_cookies("~/cookies.json")
            self.assertEqual(loaded["auth_token"], "synth-home-auth")

    def test_directory_is_rejected(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            load_twitter_cookies(self.root)
        self.assertIn("regular file", str(ctx.exception))
        status = twitter_session_status({"twitter_cookies_path": str(self.root)})
        self.assertFalse(status["configured"])
        self.assertEqual(status["status"], "error")

    @unittest.skipUnless(hasattr(os, "mkfifo") and hasattr(os, "symlink"), "POSIX symlinks/FIFOs required")
    def test_symlinks_and_fifos_are_rejected_without_blocking(self) -> None:
        real = self.root / "real.json"
        real.write_text(
            json.dumps({"auth_token": "synth-sym-auth-99", "ct0": "synth-sym-ct0-99"}),
            encoding="utf-8",
        )
        link = self.root / "link.json"
        os.symlink(real, link)
        with self.assertRaises(ValueError) as ctx:
            load_twitter_cookies(link)
        self.assertIn("regular file", str(ctx.exception))
        self.assertEqual(
            twitter_session_status({"twitter_cookies_path": str(link)})["status"],
            "error",
        )

        # Dangling symlink must be rejected as non-regular, not silently treated as missing.
        dangling = self.root / "dangling.json"
        os.symlink(self.root / "nope.json", dangling)
        with self.assertRaises(ValueError) as ctx:
            load_twitter_cookies(dangling)
        self.assertIn("regular file", str(ctx.exception))

        # FIFO must fail immediately without blocking.
        fifo = self.root / "cookies.fifo"
        os.mkfifo(fifo)
        started = time.monotonic()
        with self.assertRaises(ValueError) as ctx:
            load_twitter_cookies(fifo)
        self.assertIn("regular file", str(ctx.exception))
        status = twitter_session_status({"twitter_cookies_path": str(fifo)})
        self.assertFalse(status["configured"])
        self.assertEqual(status["status"], "error")
        self.assertLess(time.monotonic() - started, 2.0)

        # Verify default path also enforces the same check via _read_cookie_file_bytes.
        default_dir = self.home / ".mcp-twikit"
        default_dir.mkdir(parents=True)
        default_fifo = default_dir / "cookies.json"
        os.mkfifo(default_fifo)
        started = time.monotonic()
        with self.assertRaises(ValueError):
            load_twitter_cookies("")
        self.assertLess(time.monotonic() - started, 2.0)

    def test_constant_matches_64k_contract(self) -> None:
        self.assertEqual(xkit.MAX_COOKIES_FILE_BYTES, 65_536)


if __name__ == "__main__":
    unittest.main()
