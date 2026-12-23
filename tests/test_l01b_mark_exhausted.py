"""Tests for L01b: mark_exhausted must not accept plaintext keys in argv."""
from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from multi_search_mcp.src.state import credential_lock, mark_exhausted
from multi_search_mcp.src.state.key_state import key_fingerprint, key_id_for
from multi_search_mcp.src.state.keys import KeysError

SECRET_A = "synthetic-jina-secret-alpha-l01b"
SECRET_B = "synthetic-jina-secret-beta-l01b"
SECRET_UNKNOWN = "synthetic-jina-unknown-l01b"


class MarkExhaustedCLITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mark-exhausted-l01b-")
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.keys_file = self.home / ".multi-search" / "keys.json"
        self.keys_file.parent.mkdir(parents=True, exist_ok=True)
        self.env = {**os.environ, "HOME": str(self.home), "USERPROFILE": str(self.home)}
        for patcher in (
            mock.patch.dict(os.environ, {"HOME": str(self.home), "USERPROFILE": str(self.home)}),
            mock.patch("pathlib.Path.home", return_value=self.home),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def write_keys(self, data: dict) -> str:
        text = json.dumps(data, indent=2)
        self.keys_file.write_text(text, encoding="utf-8")
        return text

    def _module_cmd(self, args: list[str]) -> list[str]:
        # The suite resets child HOME/USERPROFILE before spawn, so restore this
        # fixture's isolated directory before loading the real module entrypoint.
        runner = (
            "import os, runpy, sys; "
            "os.environ['HOME'] = os.environ['USERPROFILE'] = sys.argv.pop(1); "
            "runpy.run_module('multi_search_mcp.src.state.mark_exhausted', "
            "run_name='__main__', alter_sys=True)"
        )
        return [sys.executable, "-c", runner, str(self.home), *args]

    def run_cli_subprocess(self, args: list[str], *, stdin_text: str | None = None) -> subprocess.CompletedProcess:
        cmd = self._module_cmd(args)
        for secret in (SECRET_A, SECRET_B, SECRET_UNKNOWN):
            self.assertNotIn(secret, cmd, "synthetic secret must never be passed in subprocess argv")
        return subprocess.run(
            cmd,
            input=stdin_text,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=15,
        )

    def run_main(self, argv: list[str], *, stdin_text: str = "") -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
            code = mark_exhausted.main(argv, stdin=io.StringIO(stdin_text))
        return code, stdout.getvalue(), stderr.getvalue()

    def assert_no_secrets(self, *texts: str) -> None:
        combined = "\n".join(texts)
        for secret in (SECRET_A, SECRET_B, SECRET_UNKNOWN):
            self.assertNotIn(secret, combined)

    def test_help_prints_usage_and_exits_zero(self):
        for flag in ("-h", "--help"):
            with self.subTest(flag=flag):
                code, out, err = self.run_main([flag])
                self.assertEqual(code, 0)
                self.assertIn("--stdin", out)
                self.assertIn("--fingerprint", out)
                self.assertIn("--key-id", out)
                self.assertEqual(err, "")

    def test_legacy_plaintext_argv_and_bad_flags_rejected_without_echo(self):
        original = self.write_keys({"jina": [SECRET_A, SECRET_B], "other": "keep"})
        fp_a = key_fingerprint(SECRET_A)
        cases = [
            [SECRET_A],
            [f"-{SECRET_A}"],
            ["--stdin", SECRET_A],
            ["--unknown", SECRET_A],
            [f"--unknown={SECRET_A}"],
            ["--fingerprint", SECRET_A],
            [f"--fingerprint={SECRET_A}"],
            ["--fingerprint", fp_a, SECRET_B],
            ["--key-id", SECRET_A],
            [f"--key-id={SECRET_A}"],
            ["--fingerprint"],
            ["--key-id"],
            [SECRET_A, SECRET_B],
        ]
        for argv in cases:
            with self.subTest(argv=argv):
                code, out, err = self.run_main(argv, stdin_text="")
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertTrue(err.strip())
                self.assert_no_secrets(out, err)
                self.assertEqual(self.keys_file.read_text(encoding="utf-8"), original)

    def test_legacy_positional_migration_hint_via_subprocess(self):
        original = self.write_keys({"jina": [SECRET_A]})
        # Deliberately pass a synthetic secret to verify the CLI rejects the old form without echoing.
        proc = subprocess.run(
            self._module_cmd([SECRET_A]),
            env=self.env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stdout, "")
        self.assertIn("--stdin", proc.stderr)
        self.assertIn("--fingerprint", proc.stderr)
        self.assertIn("--key-id", proc.stderr)
        self.assert_no_secrets(proc.stdout, proc.stderr)
        self.assertEqual(self.keys_file.read_text(encoding="utf-8"), original)

    def test_empty_stdin_rejected_without_touching_file(self):
        original = self.write_keys({"jina": [SECRET_A]})
        for argv in ([], ["--stdin"]):
            for payload in ("", "   \n\t\n"):
                with self.subTest(argv=argv, payload=payload):
                    code, out, err = self.run_main(argv, stdin_text=payload)
                    self.assertEqual(code, 2)
                    self.assertEqual(out, "")
                    self.assertIn("No Jina key provided", err)
                    self.assert_no_secrets(out, err)
                    self.assertEqual(self.keys_file.read_text(encoding="utf-8"), original)

    def test_tty_stdin_uses_getpass_and_handles_eof(self):
        self.write_keys({"jina": [SECRET_A, SECRET_B]})

        class FakeTTY(io.StringIO):
            def isatty(self) -> bool:
                return True

        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            mock.patch("sys.stdout", stdout),
            mock.patch("sys.stderr", stderr),
            mock.patch.object(mark_exhausted.getpass, "getpass", return_value=SECRET_A) as prompt,
        ):
            code = mark_exhausted.main(["--stdin"], stdin=FakeTTY())
        self.assertEqual(code, 0)
        prompt.assert_called_once()
        self.assert_no_secrets(stdout.getvalue(), stderr.getvalue())
        saved = json.loads(self.keys_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["jina"], [{"key": SECRET_A, "exhausted": True}, SECRET_B])

        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            mock.patch("sys.stdout", stdout),
            mock.patch("sys.stderr", stderr),
            mock.patch.object(mark_exhausted.getpass, "getpass", side_effect=EOFError),
        ):
            code = mark_exhausted.main([], stdin=FakeTTY())
        self.assertEqual(code, 2)
        self.assert_no_secrets(stdout.getvalue(), stderr.getvalue())

    def test_stdin_subprocess_marks_key_without_secret_in_argv_or_output(self):
        self.write_keys({
            "jina": [SECRET_A, {"key": SECRET_B, "note": "keep"}],
            "tavily": "keep-tavily",
            "unknown_field": {"nested": [1, 2]},
        })
        proc = self.run_cli_subprocess(["--stdin"], stdin_text=f"{SECRET_B}\n")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Marked Jina key as exhausted.", proc.stdout)
        self.assertEqual(proc.stderr, "")
        self.assert_no_secrets(proc.stdout, proc.stderr)
        saved = json.loads(self.keys_file.read_text(encoding="utf-8"))
        self.assertEqual(
            saved["jina"],
            [SECRET_A, {"key": SECRET_B, "note": "keep", "exhausted": True}],
        )
        self.assertEqual(saved["tavily"], "keep-tavily")
        self.assertEqual(saved["unknown_field"], {"nested": [1, 2]})
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(self.keys_file.stat().st_mode), 0o600)

    def test_bare_invocation_reads_stdin_and_process_list_has_no_secret(self):
        self.write_keys({"jina": SECRET_A, "other": "preserved"})
        # The suite resets child HOME/USERPROFILE before spawn, so restore this
        # fixture's isolated directory before importing mark_exhausted.
        probe_code = (
            "import os, subprocess, sys; "
            "os.environ['HOME'] = os.environ['USERPROFILE'] = sys.argv.pop(1); "
            "from multi_search_mcp.src.state import mark_exhausted; "
            "rc = mark_exhausted.main([]); "
            "ps = subprocess.run(['ps', '-o', 'args=', '-p', str(os.getpid())], "
            "capture_output=True, text=True).stdout if os.name == 'posix' else ' '.join(sys.argv); "
            "print('PS_ARGS:' + ps, file=sys.stderr); "
            "raise SystemExit(rc)"
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe_code, str(self.home)],
            input=f"{SECRET_A}\n",
            env=self.env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assert_no_secrets(proc.stdout, proc.stderr)
        saved = json.loads(self.keys_file.read_text(encoding="utf-8"))
        self.assertEqual(saved, {"jina": {"key": SECRET_A, "exhausted": True}, "other": "preserved"})

    def test_fingerprint_and_key_id_subprocess_mark_matching_key(self):
        fp_a = key_fingerprint(SECRET_A)
        kid_b = key_id_for("jina", SECRET_B)
        self.write_keys({"jina": [SECRET_A, {"key": SECRET_B, "note": "keep"}], "extra": 42})

        proc_fp = self.run_cli_subprocess(["--fingerprint", fp_a])
        self.assertEqual(proc_fp.returncode, 0, proc_fp.stderr)
        self.assert_no_secrets(proc_fp.stdout, proc_fp.stderr)

        proc_kid = self.run_cli_subprocess([f"--key-id={kid_b}"])
        self.assertEqual(proc_kid.returncode, 0, proc_kid.stderr)
        self.assert_no_secrets(proc_kid.stdout, proc_kid.stderr)

        saved = json.loads(self.keys_file.read_text(encoding="utf-8"))
        self.assertEqual(
            saved,
            {
                "jina": [
                    {"key": SECRET_A, "exhausted": True},
                    {"key": SECRET_B, "note": "keep", "exhausted": True},
                ],
                "extra": 42,
            },
        )

    def test_unknown_missing_already_exhausted_and_corrupt_fail_without_echo(self):
        original = self.write_keys({"jina": [{"key": SECRET_A, "exhausted": True}]})
        for argv, stdin_text in (
            (["--stdin"], f"{SECRET_UNKNOWN}\n"),
            (["--stdin"], f"{SECRET_A}\n"),
            (["--fingerprint", "sha256:00000000"], ""),
            (["--key-id", "jina:0000000000000000"], ""),
        ):
            with self.subTest(argv=argv, has_stdin=bool(stdin_text)):
                code, out, err = self.run_main(argv, stdin_text=stdin_text)
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertIn("not found", err)
                self.assert_no_secrets(out, err)
                self.assertEqual(self.keys_file.read_text(encoding="utf-8"), original)

        # Corrupt JSON must not echo file contents or stdin secret.
        corrupt = f'{{"jina": "{SECRET_A}"'
        self.keys_file.write_text(corrupt, encoding="utf-8")
        code, out, err = self.run_main(["--stdin"], stdin_text=f"{SECRET_UNKNOWN}\n")
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn(str(self.keys_file), err)
        self.assert_no_secrets(out, err)
        self.assertEqual(self.keys_file.read_text(encoding="utf-8"), corrupt)

        # Missing keys.json fails cleanly without echo.
        self.keys_file.unlink()
        code, out, err = self.run_main(["--stdin"], stdin_text=f"{SECRET_UNKNOWN}\n")
        self.assertEqual(code, 1)
        self.assert_no_secrets(out, err)

    def test_lock_contention_and_write_failure_preserve_file_without_echo(self):
        original = self.write_keys({"jina": [SECRET_A], "keep": "value"})
        with (
            credential_lock.credential_lock(self.keys_file, KeysError),
            mock.patch.object(credential_lock.time, "monotonic", side_effect=[0, 6]),
        ):
            code, out, err = self.run_main(["--stdin"], stdin_text=f"{SECRET_A}\n")
        self.assertEqual(code, 1)
        self.assertIn("busy", err)
        self.assert_no_secrets(out, err)
        self.assertEqual(self.keys_file.read_text(encoding="utf-8"), original)

        with mock.patch("multi_search_mcp.src.state.keys.os.replace", side_effect=OSError("read-only")):
            code, out, err = self.run_main(["--stdin"], stdin_text=f"{SECRET_A}\n")
        self.assertEqual(code, 1)
        self.assert_no_secrets(out, err)
        self.assertEqual(self.keys_file.read_text(encoding="utf-8"), original)

    def test_ambiguous_fingerprint_refuses_to_mark_multiple_keys(self):
        original = self.write_keys({"jina": [SECRET_A, SECRET_B]})
        forced = "sha256:deadbeef"
        with mock.patch.object(mark_exhausted, "key_fingerprint", return_value=forced):
            code, out, err = self.run_main(["--fingerprint", forced])
        self.assertEqual(code, 1)
        self.assertIn("ambiguous", err)
        self.assert_no_secrets(out, err)
        self.assertEqual(self.keys_file.read_text(encoding="utf-8"), original)


if __name__ == "__main__":
    unittest.main()
