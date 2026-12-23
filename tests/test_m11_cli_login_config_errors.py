"""Regression tests for M11a/b/c: login format validation, streaming errors, and safe config errors."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from multi_search_mcp import cli
from multi_search_mcp.src.plugins import accounts, login as login_module, oauth as oauth_module, oauth_store
from multi_search_mcp.src.state.keys import KeysError
from multi_search_mcp.src.support.config import ConfigError, config_bool, config_list

ROOT = Path(__file__).resolve().parents[1]


class _FakeResponse:
    def __init__(self, body):
        self.body = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self.headers = {"Content-Length": str(len(self.body))}

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def read(self, amount=None):
        return self.body if amount is None or amount < 0 else self.body[:amount]


class _M11TestCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="m11-cli-")
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        env = {
            "HOME": str(self.home),
            "USERPROFILE": str(self.home),
            "TAVILY_API_KEY": "",
            "EXA_API_KEY": "",
            "EXA_SERVICE_KEY": "",
            "FIRECRAWL_API_KEY": "",
            "MULTI_SEARCH_CONFIG": "",
            "MULTI_SEARCH_CONFIG_DB": "",
            "MULTI_SEARCH_DEBUG_LOG": "",
        }
        env_patcher = mock.patch.dict(os.environ, env)
        env_patcher.start()
        self.addCleanup(env_patcher.stop)
        home_patcher = mock.patch("pathlib.Path.home", return_value=self.home)
        home_patcher.start()
        self.addCleanup(home_patcher.stop)
        self.keys_file = self.home / ".multi-search" / "keys.json"
        self.oauth_file = self.home / ".multi-search" / "oauth.json"

    def run_cli_inprocess(self, argv, *, stdin=None, stdin_text=""):
        stdout, stderr = io.StringIO(), io.StringIO()
        stream = io.StringIO(stdin_text) if stdin is None else stdin
        with mock.patch("sys.stdin", stream):
            code = cli.main(argv, stdout=stdout, stderr=stderr)
        return code, stdout.getvalue(), stderr.getvalue()

    def run_cli_subprocess(self, argv, *, stdin_text="", extra_env=None):
        # Suite isolation resets child HOME/config env vars in sitecustomize.py,
        # so restore the fixture environment right before running the real CLI module.
        overrides = {
            "HOME": str(self.home),
            "USERPROFILE": str(self.home),
            **(extra_env or {}),
        }
        runner = (
            "import json, os, runpy, sys; "
            "overrides = json.loads(sys.argv.pop(1)); "
            "os.environ.update(overrides); "
            "runpy.run_module('multi_search_mcp.cli', run_name='__main__', alter_sys=True)"
        )
        return subprocess.run(
            [sys.executable, "-B", "-c", runner, json.dumps(overrides), *argv],
            cwd=ROOT,
            input=stdin_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )


class M11aApiLoginFormatTests(_M11TestCase):
    def test_api_login_rejects_jsonl_before_stdin_write_or_balance_probe(self):
        secret = "synthetic-m11a-api-key-001"
        for argv in (
            ["login", "tavily", "--method", "api", "--format", "jsonl"],
            ["login", "tavily", "--format", "jsonl"],
            ["login", "exa", "--credential", "exa_admin", "--method", "api", "--format", "jsonl"],
            ["login", "tavily", "--method", "api", "--account", "acct-1", "--format", "jsonl"],
        ):
            with self.subTest(argv=argv):
                stdin = mock.Mock()
                stdin.isatty.return_value = False
                stdin.readline.side_effect = AssertionError("stdin.readline must not be called")
                stdin.read.side_effect = AssertionError("stdin.read must not be called")
                with (
                    mock.patch.object(login_module.getpass, "getpass", side_effect=AssertionError("getpass must not run")),
                    mock.patch.object(accounts, "list_accounts", side_effect=AssertionError("accounts must not be read")),
                    mock.patch.object(login_module, "collect_balances", side_effect=AssertionError("balance must not probe")),
                ):
                    code, stdout, stderr = self.run_cli_inprocess(argv, stdin=stdin)
                self.assertEqual(code, 2)
                self.assertEqual(stdout, "")
                self.assertIn("usage error:", stderr)
                self.assertIn("jsonl", stderr)
                self.assertFalse(self.keys_file.exists())
                self.assertNotIn(secret, stdout + stderr)

    def test_api_login_jsonl_real_cli_process_leaves_existing_and_corrupt_keys_untouched(self):
        secret = "synthetic-m11a-subproc-key-002"
        # Case 1: no keys.json exists yet -> must not be created.
        first = self.run_cli_subprocess(
            ["login", "tavily", "--method", "api", "--format", "jsonl"],
            stdin_text=f"{secret}\n",
        )
        self.assertEqual(first.returncode, 2)
        self.assertEqual(first.stdout, "")
        self.assertIn("jsonl", first.stderr)
        self.assertFalse(self.keys_file.exists())
        self.assertNotIn(secret, first.stdout + first.stderr)

        # Case 2: pre-existing keys.json -> exact bytes preserved.
        self.keys_file.parent.mkdir(parents=True, exist_ok=True)
        existing = '{"brave": "synthetic-existing-brave"}\n'
        self.keys_file.write_text(existing, encoding="utf-8")
        second = self.run_cli_subprocess(
            ["login", "tavily", "--method", "api", "--format", "jsonl"],
            stdin_text=f"{secret}\n",
        )
        self.assertEqual(second.returncode, 2)
        self.assertEqual(second.stdout, "")
        self.assertEqual(self.keys_file.read_text(encoding="utf-8"), existing)
        self.assertNotIn(secret, second.stdout + second.stderr)

        # Case 3: corrupt keys.json -> rejected as usage error (exit 2) without touching disk.
        corrupt = '{"tavily": "EXISTING-SECRET"'
        self.keys_file.write_text(corrupt, encoding="utf-8")
        third = self.run_cli_subprocess(
            ["login", "tavily", "--method", "api", "--format", "jsonl"],
            stdin_text=f"{secret}\n",
        )
        self.assertEqual(third.returncode, 2)
        self.assertEqual(third.stdout, "")
        self.assertEqual(self.keys_file.read_text(encoding="utf-8"), corrupt)
        self.assertNotIn("EXISTING-SECRET", third.stdout + third.stderr)
        self.assertNotIn(secret, third.stdout + third.stderr)

    def test_api_login_preserves_ordinary_cli_formats(self):
        for output_format in ("json", "human", "markdown", "text"):
            with self.subTest(output_format=output_format):
                if self.keys_file.exists():
                    self.keys_file.unlink()
                key = f"synthetic-m11a-ok-{output_format}"
                with mock.patch.object(login_module, "collect_balances", return_value={"providers": []}):
                    code, stdout, stderr = self.run_cli_inprocess(
                        ["login", "tavily", "--method", "api", "--format", output_format],
                        stdin_text=f"{key}\n",
                    )
                self.assertEqual(code, 0, stderr)
                self.assertEqual(stderr, "")
                if output_format == "json":
                    payload = json.loads(stdout)
                    self.assertTrue(payload["saved"])
                    self.assertEqual(payload["provider"], "tavily")
                else:
                    self.assertIn("tavily", stdout)
                self.assertEqual(json.loads(self.keys_file.read_text(encoding="utf-8")), {"tavily": key})
                self.assertNotIn(key, stdout + stderr)


class M11bStreamingLoginErrorTests(_M11TestCase):
    def test_unconverted_exception_at_cli_boundary_emits_structured_jsonl_error_without_second_raise(self):
        cases = (
            ("oauth", "firecrawl", KeysError(f"keys file is not valid JSON: {self.keys_file}"), "error", "not valid JSON"),
            ("oauth", "firecrawl", OSError("disk full while writing Bearer synthetic-tok-123"), "internal", "disk full"),
            ("chrome", "brave", RuntimeError(""), "internal", "RuntimeError"),
        )
        for method, provider, exc, expected_kind, expected_text in cases:
            with self.subTest(method=method, provider=provider, exc=type(exc).__name__):
                with mock.patch.object(login_module, "login", side_effect=exc):
                    code, stdout, stderr = self.run_cli_inprocess(
                        ["login", provider, "--method", method, "--format", "jsonl"]
                    )
                self.assertEqual(code, 1)
                lines = [line for line in stdout.splitlines() if line.strip()]
                self.assertEqual(len(lines), 1, stdout)
                event = json.loads(lines[0])
                self.assertEqual(event["event"], "error")
                self.assertEqual(event["error_kind"], expected_kind)
                self.assertIn(expected_text, event["message"])
                self.assertNotIn("synthetic-tok-123", stdout + stderr)
                self.assertNotIn("Traceback", stdout + stderr)

    def test_unconverted_exception_in_streaming_text_mode_renders_login_error(self):
        with mock.patch.object(login_module, "login", side_effect=OSError("disk full")):
            code, stdout, stderr = self.run_cli_inprocess(
                ["login", "firecrawl", "--method", "oauth", "--format", "text"]
            )
        self.assertEqual(code, 1)
        self.assertIn("登录失败", stdout)
        self.assertIn("disk full", stdout)
        self.assertIn("error: disk full", stderr)

    def test_chrome_login_unexpected_exception_emits_jsonl_error_event(self):
        with mock.patch(
            "multi_search_mcp.src.plugins.chrome_login.login",
            side_effect=KeysError("keys file is not valid JSON: /tmp/keys.json"),
        ):
            code, stdout, stderr = self.run_cli_inprocess(
                ["login", "brave", "--method", "chrome", "--format", "jsonl"]
            )
        self.assertEqual(code, 1)
        event = json.loads(stdout.strip())
        self.assertEqual(event["event"], "error")
        self.assertEqual(event["error_kind"], "error")
        self.assertIn("not valid JSON", event["message"])
        self.assertNotIn("Traceback", stdout + stderr)

    def test_firecrawl_oauth_jsonl_handles_corrupt_keys_and_write_failure_and_valid_complete(self):
        def fake_http(request, *, timeout, retries, deadline):
            if "auth/cli/status" in request.full_url:
                return _FakeResponse({"status": "complete", "apiKey": "fc-synthetic-oauth-key"})
            return _FakeResponse({"data": {"remainingCredits": 100}})

        # 1. Corrupt keys.json -> structured JSONL error event, file preserved.
        self.keys_file.parent.mkdir(parents=True, exist_ok=True)
        corrupt = '{"tavily": "CORRUPT-EXISTING-SECRET"'
        self.keys_file.write_text(corrupt, encoding="utf-8")
        with (
            mock.patch("multi_search_mcp.src.support.http.urlopen_retry", fake_http),
            mock.patch.object(oauth_module, "_sleep", lambda _s: None),
        ):
            code, stdout, stderr = self.run_cli_inprocess(
                ["login", "firecrawl", "--method", "oauth", "--format", "jsonl", "--no-browser"]
            )
        self.assertEqual(code, 1)
        events = [json.loads(line) for line in stdout.splitlines() if line.strip()]
        self.assertEqual(events[-1]["event"], "error")
        self.assertIn("not valid JSON", events[-1]["message"])
        self.assertEqual(self.keys_file.read_text(encoding="utf-8"), corrupt)
        self.assertNotIn("CORRUPT-EXISTING-SECRET", stdout + stderr)
        self.assertNotIn("fc-synthetic-oauth-key", stdout + stderr)

        # 2. Controlled atomic write failure -> structured JSONL error event, previous keys preserved.
        valid_before = json.dumps({"brave": "synthetic-keep-brave"})
        self.keys_file.write_text(valid_before, encoding="utf-8")
        with (
            mock.patch("multi_search_mcp.src.support.http.urlopen_retry", fake_http),
            mock.patch.object(oauth_module, "_sleep", lambda _s: None),
            mock.patch("multi_search_mcp.src.state.keys.os.replace", side_effect=OSError("controlled disk full")),
        ):
            code, stdout, stderr = self.run_cli_inprocess(
                ["login", "firecrawl", "--method", "oauth", "--format", "jsonl", "--no-browser"]
            )
        self.assertEqual(code, 1)
        events = [json.loads(line) for line in stdout.splitlines() if line.strip()]
        self.assertEqual(events[-1]["event"], "error")
        self.assertIn("controlled disk full", events[-1]["message"])
        self.assertEqual(self.keys_file.read_text(encoding="utf-8"), valid_before)
        self.assertNotIn("fc-synthetic-oauth-key", stdout + stderr)

        # 3. Valid JSONL complete event is preserved when storage succeeds.
        with (
            mock.patch("multi_search_mcp.src.support.http.urlopen_retry", fake_http),
            mock.patch.object(oauth_module, "_sleep", lambda _s: None),
            mock.patch.object(login_module, "collect_balances", return_value={"providers": []}),
        ):
            code, stdout, stderr = self.run_cli_inprocess(
                ["login", "firecrawl", "--method", "oauth", "--format", "jsonl", "--no-browser"]
            )
        self.assertEqual(code, 0, stderr)
        events = [json.loads(line) for line in stdout.splitlines() if line.strip()]
        self.assertEqual(events[-1]["event"], "complete")
        self.assertEqual(events[-1]["credential"], "firecrawl")
        saved = json.loads(self.keys_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["firecrawl"], "fc-synthetic-oauth-key")
        self.assertEqual(saved["brave"], "synthetic-keep-brave")
        self.assertNotIn("fc-synthetic-oauth-key", stdout + stderr)

    def test_real_cli_subprocess_corrupt_oauth_store_emits_parseable_jsonl_error(self):
        self.oauth_file.parent.mkdir(parents=True, exist_ok=True)
        corrupt = '{"parallel_account": "SYNTHETIC-CORRUPT-OAUTH-TOKEN"'
        self.oauth_file.write_text(corrupt, encoding="utf-8")

        result = self.run_cli_subprocess(
            ["login", "parallel", "--method", "oauth", "--format", "jsonl", "--no-browser"]
        )
        self.assertEqual(result.returncode, 1)
        events = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
        self.assertTrue(events, result.stderr)
        self.assertEqual(events[-1]["event"], "error")
        self.assertIn("not valid JSON", events[-1]["message"])
        self.assertEqual(self.oauth_file.read_text(encoding="utf-8"), corrupt)
        self.assertNotIn("SYNTHETIC-CORRUPT-OAUTH-TOKEN", result.stdout + result.stderr)

    def test_ordinary_api_login_error_formats_on_corrupt_store_and_write_failure(self):
        self.keys_file.parent.mkdir(parents=True, exist_ok=True)
        corrupt = '{"tavily": "CORRUPT-API-SECRET"'
        self.keys_file.write_text(corrupt, encoding="utf-8")

        for output_format in ("json", "human", "markdown", "text"):
            with self.subTest(case="corrupt", output_format=output_format):
                code, stdout, stderr = self.run_cli_inprocess(
                    ["login", "baidu", "--method", "api", "--format", output_format],
                    stdin_text="synthetic-baidu-key\n",
                )
                self.assertEqual(code, 1)
                if output_format == "json":
                    payload = json.loads(stdout)
                    self.assertEqual(payload["error_type"], "invalid_request")
                    self.assertIn("not valid JSON", payload["error"])
                else:
                    self.assertIn("not valid JSON", stdout)
                self.assertIn("error:", stderr)
                self.assertEqual(self.keys_file.read_text(encoding="utf-8"), corrupt)
                self.assertNotIn("CORRUPT-API-SECRET", stdout + stderr)
                self.assertNotIn("synthetic-baidu-key", stdout + stderr)

        self.keys_file.write_text('{"brave": "keep-me"}', encoding="utf-8")
        with mock.patch("multi_search_mcp.src.state.keys.os.replace", side_effect=OSError("write failed")):
            code, stdout, stderr = self.run_cli_inprocess(
                ["login", "baidu", "--method", "api", "--format", "json"],
                stdin_text="synthetic-baidu-key\n",
            )
        self.assertEqual(code, 1)
        payload = json.loads(stdout)
        self.assertEqual(payload["error_type"], "runtime_error")
        self.assertIn("write failed", payload["error"])
        self.assertEqual(json.loads(self.keys_file.read_text(encoding="utf-8")), {"brave": "keep-me"})
        self.assertNotIn("synthetic-baidu-key", stdout + stderr)


class M11cConfigListAndBoolSafeErrorTests(_M11TestCase):
    MARKER = "SYNTHETIC_UNMARKED_VALUE_M11C_7391"

    def test_config_list_and_bool_errors_report_field_type_and_reason_without_echoing_value(self):
        list_cases = (
            ({"disabled_sources": self.MARKER}, "disabled_sources", "got str"),
            ({"disabled_sources": {"k": self.MARKER}}, "disabled_sources", "got dict"),
            ({"disabled_sources": [self.MARKER, 123]}, "disabled_sources", "non-string item"),
            ({"disabled_sources": [{"secret": self.MARKER}]}, "disabled_sources", "non-string item"),
            ({"scrape_backends": self.MARKER}, "scrape_backends", "got str"),
            ({"expand": [self.MARKER, False]}, "expand", "non-string item"),
        )
        for cfg, field, reason in list_cases:
            with self.subTest(field=field, cfg_type=type(cfg[field]).__name__):
                with self.assertRaises(ConfigError) as ctx:
                    config_list(cfg, field)
                message = str(ctx.exception)
                self.assertIn(field, message)
                self.assertIn("requires a list of strings", message)
                self.assertIn(reason, message)
                self.assertNotIn(self.MARKER, message)

        with self.assertRaises(ConfigError) as ctx:
            config_bool({"debug_log": self.MARKER}, "debug_log")
        bool_msg = str(ctx.exception)
        self.assertIn("debug_log", bool_msg)
        self.assertIn("requires a boolean value", bool_msg)
        self.assertIn("got str", bool_msg)
        self.assertNotIn(self.MARKER, bool_msg)

    def test_disabled_sources_marker_absent_from_stdout_stderr_and_debug_logs_in_real_cli(self):
        bad_configs = (
            ("scalar", {"disabled_sources": self.MARKER}),
            ("mixed_list", {"disabled_sources": [self.MARKER, 42]}),
        )
        for label, payload in bad_configs:
            cfg_path = self.home / f"config-{label}.json"
            cfg_path.write_text(json.dumps(payload), encoding="utf-8")
            trace_path = self.home / f"trace-{label}.jsonl"

            for argv in (
                ["routes", "--format", "json"],
                ["routes", "--format", "human"],
                ["routes", "--format", "markdown"],
                ["doctor", "--no-keys", "--format", "json"],
                ["search", "probe", "--no-fetch", "--debug-log", str(trace_path), "--format", "json"],
                ["search", "probe", "--no-fetch", "--format", "json"],
            ):
                with self.subTest(label=label, argv=argv):
                    result = self.run_cli_subprocess(
                        argv,
                        extra_env={
                            "MULTI_SEARCH_CONFIG": str(cfg_path),
                            "MULTI_SEARCH_DEBUG_LOG": "1",
                        },
                    )
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertIn("disabled_sources", result.stdout + result.stderr)
                    self.assertIn("requires a list of strings", result.stdout + result.stderr)
                    self.assertNotIn(self.MARKER, result.stdout)
                    self.assertNotIn(self.MARKER, result.stderr)

            # Check both explicit --debug-log trace and ~/.multi-search/logs/runs/*.jsonl logs.
            self.assertTrue(trace_path.exists(), "search --debug-log should write a trace file")
            trace_text = trace_path.read_text(encoding="utf-8")
            self.assertIn("disabled_sources", trace_text)
            self.assertNotIn(self.MARKER, trace_text)
            runs_dir = self.home / ".multi-search" / "logs" / "runs"
            run_logs = list(runs_dir.glob("*.jsonl")) if runs_dir.exists() else []
            self.assertTrue(run_logs, "MULTI_SEARCH_DEBUG_LOG=1 should write a run log")
            for log_file in run_logs:
                log_text = log_file.read_text(encoding="utf-8")
                self.assertNotIn(self.MARKER, log_text)


if __name__ == "__main__":
    unittest.main()
