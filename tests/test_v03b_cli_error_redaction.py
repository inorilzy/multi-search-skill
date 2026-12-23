"""Regression tests for V03b: CLI and runtime error secret redaction."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from unittest import mock

from multi_search_mcp import cli
from multi_search_mcp.src import service
from multi_search_mcp.src.plugins import login as login_module
from multi_search_mcp.src.scrape.scrapers import exa as exa_scraper
from multi_search_mcp.src.search import error_redaction
from multi_search_mcp.src.search.search_runner import ProviderSpec
from multi_search_mcp.src.support import debug_log, http_errors
from multi_search_mcp.src.support.secrets import scrub_secrets

ROOT = Path(__file__).resolve().parents[1]


def _make_http_error(code: int, body: str | dict, headers: dict[str, str] | None = None) -> urllib.error.HTTPError:
    msg = Message()
    for name, value in (headers or {}).items():
        msg[name] = value
    raw = body.encode("utf-8") if isinstance(body, str) else json.dumps(body).encode("utf-8")
    return urllib.error.HTTPError("https://api.example/v1", code, "error", msg, io.BytesIO(raw))


class _V03bTestCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="v03b-cli-errors-")
        self.addCleanup(temporary.cleanup)
        self.addCleanup(debug_log.disable)
        self.home = Path(temporary.name)
        env = {
            "HOME": str(self.home),
            "USERPROFILE": str(self.home),
            "EXA_API_KEY": "",
            "EXA_SERVICE_KEY": "",
            "BRAVE_API_KEY": "",
            "BRAVE_SEARCH_API_KEY": "",
            "TAVILY_API_KEY": "",
            "FIRECRAWL_API_KEY": "",
            "JINA_API_KEY": "",
            "JINA_KEY": "",
            "SYSTEMONE_API_KEY": "",
            "BRAVE_DASHBOARD_COOKIE": "",
            "EXA_DASHBOARD_COOKIE": "",
            "TWITTER_COOKIES_PATH": "",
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
        self.app_dir = self.home / ".multi-search"
        self.keys_file = self.app_dir / "keys.json"
        self.oauth_file = self.app_dir / "oauth.json"
        self.trace_file = self.home / "trace.jsonl"

    def write_keys(self, payload: dict | str) -> None:
        self.app_dir.mkdir(parents=True, exist_ok=True)
        text = payload if isinstance(payload, str) else json.dumps(payload)
        self.keys_file.write_text(text, encoding="utf-8")

    def write_oauth(self, payload: dict | str) -> None:
        self.app_dir.mkdir(parents=True, exist_ok=True)
        text = payload if isinstance(payload, str) else json.dumps(payload)
        self.oauth_file.write_text(text, encoding="utf-8")

    def run_cli(self, argv: list[str], *, stdin_text: str = "") -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(stdin_text)):
            code = cli.main(argv, stdout=stdout, stderr=stderr)
        return code, stdout.getvalue(), stderr.getvalue()

    def run_cli_subprocess(self, argv: list[str], *, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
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
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )


class HttpErrorsAndSecretsTests(unittest.TestCase):
    def test_http_error_row_redacts_common_headers_cookies_and_queries_even_without_secret(self):
        body = (
            "Authorization: Bearer BEARER_TOK_1 "
            "Authorization: Basic BASIC_TOK_2 "
            "Authorization: Token SCHEME_TOK_3 "
            '{"x-api-key": "JSON_KEY_4", "authorization": "Basic JSON_BASIC_5"} '
            "Set-Cookie: sid_a=SET_COOKIE_6; Path=/; HttpOnly "
            "Cookie: sid_b=REQ_COOKIE_7; other=REQ_COOKIE_8 "
            "https://example.test/x?api_key=QRY_KEY_9&password=PASS_10"
        )
        row = http_errors.http_error_row(
            "svc",
            _make_http_error(429, body, {"Retry-After": "9"}),
            kinds={429: "rate_limit"},
            prefix="Svc: ",
        )
        for leaked in (
            "BEARER_TOK_1", "BASIC_TOK_2", "SCHEME_TOK_3",
            "JSON_KEY_4", "JSON_BASIC_5",
            "SET_COOKIE_6", "REQ_COOKIE_7", "REQ_COOKIE_8",
            "QRY_KEY_9", "PASS_10",
        ):
            self.assertNotIn(leaked, row["error"], row["error"])
        self.assertEqual(row["source"], "svc")
        self.assertEqual(row["kind"], "rate_limit")
        self.assertEqual(row["error_type"], "rate_limit")
        self.assertEqual(row["origin"], "provider")
        self.assertEqual(row["http_status"], 429)
        self.assertEqual(row["retry_after"], 9)
        self.assertTrue(row["rate_limited"])
        self.assertTrue(row["error"].startswith("Svc: HTTP 429: "))

    def test_http_error_row_scrubs_before_truncating_to_500_chars(self):
        secret = "SYNTH_BOUNDARY_SECRET_500"
        pad = "a" * 470
        row = http_errors.http_error_row("exa", _make_http_error(500, f"{pad} Bearer {secret}"))
        self.assertLessEqual(len(row["error"]), 500)
        self.assertGreater(len(row["error"]), 300)
        self.assertNotIn("SYNTH_BOUNDARY", row["error"])
        self.assertIn("<redacted>", row["error"])

        row_with_secret = http_errors.http_error_row(
            "exa", _make_http_error(500, f"{pad} {secret}"), secret=secret,
        )
        self.assertLessEqual(len(row_with_secret["error"]), 500)
        self.assertGreater(len(row_with_secret["error"]), 300)
        self.assertNotIn("SYNTH_BOUNDARY", row_with_secret["error"])
        self.assertIn("<redacted>", row_with_secret["error"])

    def test_scrub_secrets_patterns_are_idempotent_and_skip_booleans(self):
        raw = (
            "Authorization: Bearer TOK_A "
            "Authorization: Basic BASIC_B "
            "Authorization: Token TOK_C "
            "Set-Cookie: a=SC_D; Path=/ "
            "Cookie: b=CK_E; c=CK_F"
        )
        once = scrub_secrets(raw)
        twice = scrub_secrets(once)
        self.assertEqual(once, twice)
        for token in ("TOK_A", "BASIC_B", "TOK_C", "SC_D", "CK_E", "CK_F"):
            self.assertNotIn(token, once)
        self.assertIn("Path=/", once)

        # Jina key objects include boolean exhausted flags; booleans must not redact prose.
        jina_keys = {"jina": [{"key": "sk-jina-synth-9999", "exhausted": False}]}
        output = scrub_secrets("verify=False ok=True key=sk-jina-synth-9999", jina_keys)
        self.assertIn("False", output)
        self.assertIn("True", output)
        self.assertNotIn("sk-jina-synth-9999", output)


class DirectFetchRedactionTests(_V03bTestCase):
    def test_fetch_exception_redacts_keys_json_and_env_secrets_in_all_outputs_and_logs(self):
        keys_secret = "SYNTH_KEYS_JSON_EXA_7711"
        env_secret = "SYNTH_ENV_SYS1_7722"
        cookie_part = "SYNTH_DASH_COOKIE_7733"
        self.write_keys({"exa": keys_secret})
        env_updates = {
            "SYSTEMONE_API_KEY": env_secret,
            "BRAVE_DASHBOARD_COOKIE": f"sid={cookie_part}; theme=dark",
        }
        exc = ValueError(f"Exa failed: {keys_secret} / {env_secret} / {cookie_part}")
        for output_format in ("json", "human", "markdown"):
            with self.subTest(output_format=output_format):
                if self.trace_file.exists():
                    self.trace_file.unlink()
                with (
                    mock.patch.dict(os.environ, env_updates),
                    mock.patch.object(cli, "run_fetch_source", side_effect=exc),
                ):
                    code, stdout, stderr = self.run_cli([
                        "fetch", "--url", "https://example.com", "--no-state",
                        "--debug-log", str(self.trace_file), "--format", output_format,
                    ])
                self.assertEqual(code, 1)
                trace = self.trace_file.read_text(encoding="utf-8")
                for secret in (keys_secret, env_secret, cookie_part):
                    self.assertNotIn(secret, stdout)
                    self.assertNotIn(secret, stderr)
                    self.assertNotIn(secret, trace)
                if output_format == "json":
                    payload = json.loads(stdout)
                    self.assertEqual(payload["error_type"], "invalid_request")
                    self.assertIn("<redacted>", payload["error"])
                self.assertIn("error:", stderr)
                self.assertIn("<redacted>", stderr)

    def test_fetch_preserves_rate_limit_classification_after_redaction(self):
        raw_key = "SYNTH_RATE_LIMIT_KEY_3311"
        self.write_keys({"exa": raw_key})
        with mock.patch.object(cli, "run_fetch_source", side_effect=ValueError(f"HTTP 429 rate limit {raw_key}")):
            code, stdout, stderr = self.run_cli(["fetch", "--url", "https://example.com", "--no-state", "--format", "json"])
        self.assertEqual(code, 1)
        payload = json.loads(stdout)
        self.assertEqual(payload["error_type"], "rate_limit")
        self.assertNotIn(raw_key, stdout + stderr)

    def test_cli_exception_scrubbing_has_no_config_read_or_legacy_copy_side_effect(self):
        legacy = self.home / ".search-keys.json"
        legacy.write_text(json.dumps({"exa": "SYNTH_LEGACY_KEY_4411"}), encoding="utf-8")
        self.assertFalse(self.keys_file.exists())

        with (
            mock.patch.object(cli, "_handle_keys_status", side_effect=RuntimeError("boom plain")),
            mock.patch("multi_search_mcp.src.state.runtime.load_config_safe", side_effect=AssertionError("must not read config")),
            mock.patch("multi_search_mcp.src.support.config.load_config", side_effect=AssertionError("must not read config")),
        ):
            code, stdout, stderr = self.run_cli(["keys", "status", "--format", "json"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(stdout)["error_type"], "runtime_error")
        self.assertFalse(self.keys_file.exists(), "error redaction must not copy legacy ~/.search-keys.json")

    def test_twitter_path_string_is_not_over_redacted_but_inline_cookie_dict_is(self):
        cookie_path = str(self.home / "my-twitter-cookies.json")
        inline_auth = "SYNTH_INLINE_AUTH_TOKEN_8899"
        inline_ct0 = "SYNTH_INLINE_CT0_8899"
        self.write_keys({"twitter": cookie_path})
        with (
            mock.patch.dict(os.environ, {"TWITTER_COOKIES_PATH": cookie_path}),
            mock.patch.object(cli, "run_fetch_source", side_effect=ValueError(f"missing cookies: {cookie_path}")),
        ):
            code, stdout, stderr = self.run_cli(["fetch", "--url", "https://x.com/i/status/1", "--no-state"])
        self.assertEqual(code, 1)
        self.assertIn(cookie_path, json.loads(stdout)["error"])
        self.assertIn(cookie_path, stderr)

        self.write_keys({"twitter": {"auth_token": inline_auth, "ct0": inline_ct0}})
        with mock.patch.object(cli, "run_fetch_source", side_effect=ValueError(f"bad session {inline_auth} {inline_ct0}")):
            code, stdout, stderr = self.run_cli(["fetch", "--url", "https://x.com/i/status/1", "--no-state"])
        self.assertEqual(code, 1)
        self.assertNotIn(inline_auth, stdout + stderr)
        self.assertNotIn(inline_ct0, stdout + stderr)

    def test_real_fetch_source_to_exa_http_error_redacts_header_and_secret(self):
        secret = "SYNTH_EXA_LIVE_SCRAPE_9922"
        self.write_keys({"exa": secret})
        err = _make_http_error(
            500,
            f"Authorization: Basic BASIC_EXA_9922 Set-Cookie: s=SC_EXA_9922 echoed {secret}",
        )
        with mock.patch.object(exa_scraper, "urlopen_retry", side_effect=err):
            code, stdout, stderr = self.run_cli([
                "fetch", "--url", "https://example.com", "--backend", "exa",
                "--no-state", "--debug-log", str(self.trace_file), "--format", "json",
            ])
        self.assertEqual(code, 1)
        trace = self.trace_file.read_text(encoding="utf-8")
        for tok in (secret, "BASIC_EXA_9922", "SC_EXA_9922"):
            self.assertNotIn(tok, stdout)
            self.assertNotIn(tok, stderr)
            self.assertNotIn(tok, trace)


class SearchRedactionTests(_V03bTestCase):
    def test_search_redacts_cross_provider_unmarked_secret_in_error_rows_and_keeps_structure(self):
        exa_key = "SYNTH_CROSS_EXA_6611"
        brave_key = "SYNTH_CROSS_BRAVE_6622"
        providers = {
            "brave": ProviderSpec(
                name="brave", public_name="brave",
                call=lambda *_: [{"source": "brave", "error": f"upstream leaked {exa_key}", "error_type": "auth"}],
            ),
        }

        def fake_search(request):
            return service.run_search_web(
                request, providers=providers,
                keys={"exa": exa_key, "brave": brave_key},
                config={},
            )

        with mock.patch.object(cli, "run_search_web", side_effect=fake_search):
            code, stdout, stderr = self.run_cli([
                "search", "probe", "--source", "brave", "--no-fetch", "--no-state",
                "--debug-log", str(self.trace_file), "--format", "json",
            ])
        self.assertEqual(code, 1)
        payload = json.loads(stdout)
        trace = self.trace_file.read_text(encoding="utf-8")
        self.assertNotIn(exa_key, stdout)
        self.assertNotIn(exa_key, stderr)
        self.assertNotIn(exa_key, trace)
        self.assertEqual(payload["outcome"], "failed")
        self.assertEqual(payload["errors"][0]["source"], "brave")
        self.assertEqual(payload["errors"][0]["query"], "probe")
        self.assertIn("<redacted>", payload["errors"][0]["error"])
        self.assertEqual(payload["provider_status"][0]["status"], "error")
        self.assertEqual(payload["provider_status"][0]["errors"][0]["error_type"], "auth")
        self.assertIn("<redacted>", payload["diagnostics"]["provider_failures"][0]["error"])
        self.assertIn("<redacted>", payload["diagnostics"]["query_failures"][0]["errors"][0]["error"])

    def test_search_exception_redacts_in_memory_runtime_keys_and_preserves_error_type(self):
        mem_key = "SYNTH_INMEM_SEARCH_6633"

        def fake_search(request):
            with mock.patch(
                "multi_search_mcp.src.search_web.run_search_candidates",
                side_effect=RuntimeError(f"candidate crash {mem_key}"),
            ):
                return service.run_search_web(request, keys={"brave": mem_key}, config={})

        with mock.patch.object(cli, "run_search_web", side_effect=fake_search):
            code, stdout, stderr = self.run_cli([
                "search", "probe", "--no-fetch", "--no-state",
                "--debug-log", str(self.trace_file), "--format", "json",
            ])
        self.assertEqual(code, 1)
        payload = json.loads(stdout)
        trace = self.trace_file.read_text(encoding="utf-8")
        self.assertEqual(payload["error_type"], "runtime_error")
        self.assertIn("candidate crash", payload["error"])
        self.assertIn("<redacted>", payload["error"])
        self.assertNotIn(mem_key, stdout)
        self.assertNotIn(mem_key, stderr)
        self.assertNotIn(mem_key, trace)

    def test_search_fetch_stage_error_dict_redacts_runtime_secret(self):
        mem_key = "SYNTH_FETCH_DICT_6644"
        providers = {
            "brave": ProviderSpec(
                name="brave", public_name="brave",
                call=lambda *_: [{
                    "source": "brave", "title": "Hit", "url": "https://evidence.example/1",
                    "description": "snippet", "content_kind": "excerpt",
                }],
            ),
        }

        def fake_search(request):
            with mock.patch(
                "multi_search_mcp.src.search_web.run_fetch_source",
                return_value={"source_id": "s1", "url": "https://evidence.example/1", "error": f"echo {mem_key}"},
            ):
                return service.run_search_web(request, providers=providers, keys={"exa": mem_key}, config={})

        with mock.patch.object(cli, "run_search_web", side_effect=fake_search):
            code, stdout, stderr = self.run_cli([
                "search", "probe", "--source", "brave", "--no-state",
                "--debug-log", str(self.trace_file), "--format", "json",
            ])
        self.assertEqual(code, 0, stderr)
        payload = json.loads(stdout)
        trace = self.trace_file.read_text(encoding="utf-8")
        self.assertNotIn(mem_key, stdout)
        self.assertNotIn(mem_key, stderr)
        self.assertNotIn(mem_key, trace)
        self.assertIn("<redacted>", payload["scrapes"][0]["error"])
        self.assertIn("<redacted>", payload["results"][0]["body_error"])
        self.assertIn("<redacted>", payload["diagnostics"]["body_failures"][0]["error"])

    def test_error_redaction_helper_preserves_exception_and_response_contracts(self):
        secret = "SYNTH_HELPER_SECRET_8811"

        class _MultiArgError(Exception):
            def __init__(self, message: str, code: int):
                super().__init__(message)
                self.code = code

        with self.assertRaises(ValueError) as value_ctx:
            try:
                raise ValueError(f"boom {secret}")
            except Exception as exc:
                error_redaction.reraise_scrubbed(exc, (secret,))
        self.assertEqual(str(value_ctx.exception), "boom <redacted>")
        self.assertIsNone(value_ctx.exception.__cause__)

        with self.assertRaises(RuntimeError) as fallback_ctx:
            try:
                raise _MultiArgError(f"boom {secret}", 42)
            except Exception as exc:
                error_redaction.reraise_scrubbed(exc, (secret,))
        self.assertEqual(str(fallback_ctx.exception), "boom <redacted>")
        self.assertIsNone(fallback_ctx.exception.__cause__)

        original = _MultiArgError("clean message", 7)
        with self.assertRaises(_MultiArgError) as clean_ctx:
            try:
                raise original
            except Exception as exc:
                error_redaction.reraise_scrubbed(exc, (secret,))
        self.assertIs(clean_ctx.exception, original)

        long_prefix = "x" * 2100
        shared_errors = [{"error": f"{long_prefix} {secret}"}]
        response = {
            "errors": shared_errors,
            "provider_status": [{"errors": [{"error": f"status {secret}"}]}],
            "diagnostics": {
                "provider_failures": shared_errors,
                "query_failures": [{"errors": [{"error": f"query {secret}"}]}],
            },
        }
        error_redaction.scrub_search_response_errors(response, (secret,))
        self.assertEqual(response["errors"][0]["error"], f"{long_prefix} <redacted>")
        self.assertEqual(response["diagnostics"]["provider_failures"], response["errors"])
        self.assertEqual(response["provider_status"][0]["errors"][0]["error"], "status <redacted>")
        self.assertEqual(
            response["diagnostics"]["query_failures"][0]["errors"][0]["error"],
            "query <redacted>",
        )
        self.assertEqual(
            error_redaction.scrub_error_text(f"ok {secret}", (secret,)),
            "ok <redacted>",
        )


class LoginRedactionTests(_V03bTestCase):
    def test_streaming_oauth_and_chrome_login_errors_redact_oauth_store_and_cookie_parts(self):
        access_tok = "SYNTH_OAUTH_ACCESS_5511"
        cookie_val = "SYNTH_CHROME_COOKIE_5522"
        self.write_oauth({
            "parallel_account": {"access_token": access_tok},
            "brave_dashboard": {"cookie_header": f"brave_sess={cookie_val}; pref=1"},
        })
        cases = (
            ("parallel", "oauth", "jsonl", f"store crash {access_tok}", access_tok),
            ("parallel", "oauth", "text", f"store crash {access_tok}", access_tok),
            ("brave", "chrome", "jsonl", f"verify echo {cookie_val}", cookie_val),
        )
        for provider, method, output_format, msg, secret in cases:
            with self.subTest(provider=provider, method=method, output_format=output_format):
                with mock.patch.object(login_module, "login", side_effect=OSError(msg)):
                    code, stdout, stderr = self.run_cli([
                        "login", provider, "--method", method, "--format", output_format,
                    ])
                self.assertEqual(code, 1)
                self.assertNotIn(secret, stdout)
                self.assertNotIn(secret, stderr)
                self.assertIn("<redacted>", stdout)
                self.assertIn("<redacted>", stderr)
                if output_format == "jsonl":
                    event = json.loads(stdout.strip())
                    self.assertEqual(event["event"], "error")
                    self.assertEqual(event["error_kind"], "internal")

    def test_api_login_exception_redacts_existing_keys_json_secret(self):
        existing_key = "SYNTH_EXISTING_TAVILY_5533"
        self.write_keys({"tavily": existing_key})
        with mock.patch.object(login_module, "login", side_effect=RuntimeError(f"boom {existing_key}")):
            code, stdout, stderr = self.run_cli(["login", "tavily", "--method", "api", "--format", "json"])
        self.assertEqual(code, 1)
        payload = json.loads(stdout)
        self.assertEqual(payload["error_type"], "runtime_error")
        self.assertNotIn(existing_key, stdout + stderr)
        self.assertIn("<redacted>", payload["error"])

    def test_corrupt_stores_do_not_break_exception_scrubbing_for_env_secrets(self):
        self.write_keys('{"exa": "CORRUPT_SECRET_111"')
        self.write_oauth('{"parallel_account": "CORRUPT_SECRET_222"')
        env_secret = "SYNTH_ENV_KEY_SURVIVES_CORRUPT_333"
        with (
            mock.patch.dict(os.environ, {"EXA_API_KEY": env_secret}),
            mock.patch.object(cli, "run_fetch_source", side_effect=RuntimeError(f"boom {env_secret}")),
        ):
            code, stdout, stderr = self.run_cli(["fetch", "--url", "https://example.com", "--no-state", "--format", "json"])
        self.assertEqual(code, 1)
        self.assertNotIn(env_secret, stdout + stderr)
        self.assertNotIn("CORRUPT_SECRET_111", stdout + stderr)
        self.assertNotIn("CORRUPT_SECRET_222", stdout + stderr)
        self.assertIn("<redacted>", stdout)

    def test_real_cli_subprocess_preserves_m11b_corrupt_oauth_jsonl_behavior(self):
        self.write_oauth('{"parallel_account": "SYNTH_SUBPROC_CORRUPT_OAUTH"')
        result = self.run_cli_subprocess(
            ["login", "parallel", "--method", "oauth", "--format", "jsonl", "--no-browser"]
        )
        self.assertEqual(result.returncode, 1)
        events = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
        self.assertEqual(events[-1]["event"], "error")
        self.assertIn("not valid JSON", events[-1]["message"])
        self.assertNotIn("SYNTH_SUBPROC_CORRUPT_OAUTH", result.stdout + result.stderr)

    def test_real_cli_subprocess_fetch_redacts_keys_json_secret_in_stdout_stderr_and_log(self):
        secret = "SYNTH_SUBPROC_FETCH_KEY_4488"
        self.write_keys({"exa": secret})
        overrides = {"HOME": str(self.home), "USERPROFILE": str(self.home)}
        runner = (
            "import io, json, os, runpy, sys, urllib.error\n"
            "from email.message import Message\n"
            "from unittest import mock\n"
            "overrides = json.loads(sys.argv.pop(1))\n"
            "secret = sys.argv.pop(1)\n"
            "os.environ.update(overrides)\n"
            "err = urllib.error.HTTPError('https://api.exa.ai/contents', 500, 'err', Message(), "
            "io.BytesIO(f'Authorization: Basic SUB_BASIC_4488 echoed {secret}'.encode('utf-8')))\n"
            "with mock.patch('socket.socket.connect', side_effect=AssertionError('unexpected network')), "
            "mock.patch('multi_search_mcp.src.scrape.scrapers.exa.urlopen_retry', side_effect=err):\n"
            "    runpy.run_module('multi_search_mcp.cli', run_name='__main__', alter_sys=True)\n"
        )
        result = subprocess.run(
            [
                sys.executable, "-B", "-c", runner, json.dumps(overrides), secret,
                "fetch", "--url", "https://example.com", "--backend", "exa",
                "--no-state", "--debug-log", str(self.trace_file), "--format", "json",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        trace = self.trace_file.read_text(encoding="utf-8")
        for token in (secret, "SUB_BASIC_4488"):
            self.assertNotIn(token, result.stdout)
            self.assertNotIn(token, result.stderr)
            self.assertNotIn(token, trace)
        self.assertIn("<redacted>", json.loads(result.stdout)["error"])
        self.assertIn("<redacted>", result.stderr)


if __name__ == "__main__":
    unittest.main()
