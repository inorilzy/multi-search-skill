"""Real CLI processes against controlled HTTP responses, with no MCP or keys."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

from scripts.test_isolation import isolated_test_environment
from multi_search_mcp.src.support.config_db import ConfigDatabase
from tests.desktop_schema import create_config_db


ROOT = Path(__file__).resolve().parents[1]
URL = "https://93.184.216.34/article"
BODY = "# Fixture article\n\n" + "正文 evidence passage. " * 200

# Inject only external HTTP/time boundaries. Core, adapters, RRF, URL validation,
# source registration and SQLite persistence are the real installed implementation.
BOOTSTRAP = r'''
import datetime
import email.message
import importlib.abc
import io
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import urllib.response
import test_isolation

test_isolation.activate_from_environment()

if os.environ.get("CLI_FIXTURE_KEYLESS"):
    import socket
    guarded_getaddrinfo = socket.getaddrinfo
    def fixture_getaddrinfo(host, port, *args, **kwargs):
        if host == "www.v2ex.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port or 443))]
        return guarded_getaddrinfo(host, port, *args, **kwargs)
    socket.getaddrinfo = fixture_getaddrinfo

class NoMCP(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "mcp" or fullname.startswith("mcp."):
            raise ImportError("MCP is unavailable in this acceptance process")
sys.meta_path.insert(0, NoMCP())

if os.environ.get("CLI_FIXTURE_FUTURE"):
    OriginalDateTime = datetime.datetime
    class FutureDateTime(OriginalDateTime):
        @classmethod
        def now(cls, tz=None):
            return OriginalDateTime.now(tz) + datetime.timedelta(days=2)
    datetime.datetime = FutureDateTime

class ProviderHTTP(urllib.request.BaseHandler):
    handler_order = 100
    def https_open(self, request):
        parsed = urllib.parse.urlsplit(request.full_url)
        if parsed.hostname == "hn.algolia.com":
            delay = float(os.environ.get("CLI_FIXTURE_HN_DELAY", "0") or 0)
            if delay:
                import threading
                threading.Event().wait(delay)
            query = urllib.parse.parse_qs(parsed.query)["query"][0]
            if query == "failure":
                raise urllib.error.HTTPError(request.full_url, 503, "fixture provider unavailable", {}, io.BytesIO(b""))
            hits = [] if query == "empty" else [{"objectID": "42", "title": "Fixture article", "url": "https://93.184.216.34/article", "points": 7}]
            payload = {"hits": hits}
        elif parsed.hostname == "api.deepseek.com":
            if request.full_url != "https://api.deepseek.com/v1/tools/search" or request.get_method() != "POST":
                raise AssertionError("expected the direct DeepSeek Search API")
            if request.get_header("Authorization") != "Bearer fixture-deepseek-account":
                raise AssertionError("unexpected DeepSeek authorization")
            data = json.loads(request.data.decode())
            query = data["query"]
            if data != {"query": query, "count": 3, "need_content": False} or not 1 <= len(query) <= 128:
                raise AssertionError("unexpected DeepSeek search payload")
            if query == "slow down":
                raise urllib.error.HTTPError(request.full_url, 429, "rate limited",
                                             {"Retry-After": "240"}, io.BytesIO(b""))
            web = {"url": "https://93.184.216.34/article", "title": "DeepSeek document",
                   "snippet": "short abstract", "summary": "DeepSeek fixture excerpt",
                   "date": "2026-01-01T00:00:00Z", "rerank_score": 2.4,
                   "content": "", "site_name": None, "site_icon": None, "authority": 2}
            payload = {"results": [] if query == "empty" else [web]}
        elif parsed.hostname == "api.exa.ai":
            query = json.loads(request.data.decode())["query"]
            if query == "cooldown":
                raise urllib.error.HTTPError(request.full_url, 429, "Too Many Requests",
                                             {"Retry-After": "240"}, io.BytesIO(b""))
            payload = {
                "results": [
                    {"url": "https://[malformed", "title": "bad"},
                    {"url": "https://docs.example.org:65536", "title": "bad port"},
                    {"url": "https://other.example.org/post", "title": "external"},
                    {"url": "https://docs.example.org/article", "title": "inside"},
                    {"url": "https://en.docs.example.org/a", "title": "subdomain"},
                    {"url": "https://notdocs.example.org/b", "title": "lookalike"},
                ],
                "notices": [{"code": "RESTRICTIONS_RELAXED", "path": "/query",
                             "message": "Restrictions relaxed by upstream."}],
                "warnings": [{"code": "IGNORED_FIELD", "message": "Developer-only warning"}],
            }
        elif parsed.hostname == "qianfan.baidubce.com":
            payload = {"choices": [{"message": {"content": "Answer only, not a citation"}}]}
        elif parsed.hostname == "api.stackexchange.com":
            payload = {"items": [{"title": "Fixture Stack Overflow", "link": "https://93.184.216.34/question", "tags": []}]}
        elif parsed.hostname == "www.sov2ex.com":
            payload = {"hits": [{"_source": {"id": 42, "title": "Fixture V2EX"}}]}
        elif parsed.hostname == "api.tavily.com":
            # The Bearer must equal the expected synthetic key; the query selects the outcome.
            if (request.get_header("Authorization") or "") != "Bearer " + os.environ.get("CLI_FIXTURE_TAVILY_KEY", ""):
                raise urllib.error.HTTPError(request.full_url, 401, "fixture rejects key", {}, io.BytesIO(b'{"detail":{"error":"bad key"}}'))
            query = json.loads(request.data.decode())["query"]
            if query == "quota":
                raise urllib.error.HTTPError(request.full_url, 432, "fixture quota", {}, io.BytesIO(b'{"detail":{"error":"Plan usage limit exceeded"}}'))
            if query == "network":
                raise urllib.error.URLError("fixture network down")
            payload = {"results": [{"title": "Fixture tavily", "url": "https://93.184.216.34/article", "content": "snippet", "score": 0.9}]}
        elif parsed.hostname == "r.jina.ai":
            if os.environ.get("CLI_FIXTURE_NO_HTTP"):
                raise AssertionError("cached fetch/read unexpectedly contacted a provider")
            payload = {"data": {"title": "Fixture article", "content": "# Fixture article\n\n" + "正文 evidence passage. " * 200}}
        else:
            raise AssertionError("unexpected external HTTP endpoint: " + request.full_url)
        response = urllib.response.addinfourl(io.BytesIO(json.dumps(payload).encode()), email.message.Message(), request.full_url, 200)
        response.msg = "OK"
        return response

from multi_search_mcp.src.support import http
if os.environ.get("MULTI_SEARCH_ACCEPTANCE_INSTALLED"):
    assert "site-packages" in str(http.__file__), http.__file__
http._shared_opener.add_handler(ProviderHTTP())
# Authenticated direct searches use a request-specific no-redirect opener.
build_safe_opener = http._build_safe_opener
def fixture_opener(*, extra_handlers=()):
    return build_safe_opener(extra_handlers=(*extra_handlers, ProviderHTTP()))
http._build_safe_opener = fixture_opener
'''


class CliProcessTests(unittest.TestCase):
    def setUp(self):
        self.installed = os.environ.get("MULTI_SEARCH_ACCEPTANCE_INSTALLED") == "1"
        self.context = isolated_test_environment(source_root=None if self.installed else ROOT,
                                                 include_inherited_pythonpath=False)
        self.isolation = self.context.__enter__()
        self.addCleanup(self.context.__exit__, None, None, None)
        self.addCleanup(self.isolation.assert_clean)
        # Extend the disposable runner bootstrap, not any product installation.
        (self.isolation.root / "bootstrap" / "sitecustomize.py").write_text(BOOTSTRAP, encoding="utf-8")
        self.environment = dict(os.environ)
        self.config_db = ConfigDatabase(self.environment["MULTI_SEARCH_CONFIG_DB"])

    def write_settings(self, settings):
        # The desktop owns schema creation; the CLI must never create it.
        create_config_db(self.environment["MULTI_SEARCH_CONFIG_DB"])
        self.config_db.write_settings(settings)


    def run_cli(self, *args, future=False, no_http=False, fixture_env=None):
        if self.installed:
            import sysconfig
            console = Path(sysconfig.get_path("scripts")) / ("multi-search.exe" if os.name == "nt" else "multi-search")
            command = [str(console), *args]
        else:
            command = [sys.executable, "-B", "-m", "multi_search_mcp.cli", *args]
        return subprocess.run(command, cwd=self.isolation.root,
                              env=dict(self.environment, CLI_FIXTURE_FUTURE="1" if future else "",
                                       CLI_FIXTURE_NO_HTTP="1" if no_http else "", **(fixture_env or {})),
                              capture_output=True, text=True, encoding="utf-8", timeout=30)

    def test_keyless_source_controls_reach_real_cli_and_controlled_http_independently(self):
        config = self.isolation.root / "source-test.json"
        config.write_text(json.dumps({"no_scrape": True}), encoding="utf-8")
        self.environment["MULTI_SEARCH_CONFIG"] = str(config)
        self.environment["CLI_FIXTURE_KEYLESS"] = "1"
        for source in ("hackernews", "stackoverflow", "sov2ex"):
            with self.subTest(source=source):
                result = self.run_cli("search", "fixture", "--source", source, "--format", "json")
                self.assertEqual(result.returncode, 0, result.stderr)
                rows = json.loads(result.stdout)["provider_status"]
                self.assertEqual([row["source"] for row in rows], [source])
                self.assertEqual(rows[0]["status"], "ok")

    def test_custom_route_sources_disabled_filter_and_explicit_source_override_reach_real_cli(self):
        self.write_settings({
            "type": "community",
            "routes": {
                "community": {
                    "label": "Community",
                    "sources": ["hackernews", "stackoverflow"],
                    "timeout": 5,
                }
            },
            "disabled_sources": ["stackoverflow"],
        })

        grouped = self.run_cli("search", "fixture", "--no-fetch", "--format", "json")
        self.assertEqual(grouped.returncode, 0, grouped.stderr)
        payload = json.loads(grouped.stdout)
        self.assertEqual(payload["route"], "community")
        self.assertEqual(payload["diagnostics"]["route_sources"], ["hackernews", "stackoverflow"])
        self.assertEqual(payload["diagnostics"]["active_sources"], ["hackernews"])
        self.assertEqual([row["source"] for row in payload["provider_status"]], ["hackernews"])

        overridden = self.run_cli(
            "search", "fixture", "--source", "sov2ex", "--no-fetch", "--format", "json",
            fixture_env={"CLI_FIXTURE_KEYLESS": "1"},
        )
        self.assertEqual(overridden.returncode, 0, overridden.stderr)
        override_payload = json.loads(overridden.stdout)
        self.assertEqual(override_payload["diagnostics"]["route_sources"], ["sov2ex"])
        self.assertEqual([row["source"] for row in override_payload["provider_status"]], ["sov2ex"])


    def test_leading_hyphen_route_works_from_config_and_explicit_equals_argument(self):
        self.write_settings({
            "type": "-focus",
            "routes": {
                "-focus": {
                    "label": "Focus",
                    "sources": ["hackernews"],
                    "timeout": 5,
                }
            },
        })

        for route_arguments in ((), ("--route=-focus",)):
            with self.subTest(route_arguments=route_arguments):
                result = self.run_cli(
                    "search", "fixture", *route_arguments, "--no-fetch", "--format", "json"
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                payload = json.loads(result.stdout)
                self.assertEqual(payload["route"], "-focus")
                self.assertEqual(payload["diagnostics"]["active_sources"], ["hackernews"])
                self.assertEqual(
                    [row["source"] for row in payload["provider_status"]],
                    ["hackernews"],
                )


    def test_route_timeout_precedence_reaches_real_cli_deadline(self):
        route = {"label": "Slow", "sources": ["hackernews"], "timeout": 1}
        self.write_settings({
            "type": "slow",
            "routes": {"slow": route},
            "timeout": 3,
        })
        delayed = {"CLI_FIXTURE_HN_DELAY": "1.25"}

        group_wins = self.run_cli(
            "search", "fixture", "--no-fetch", "--format", "json",
            fixture_env=delayed,
        )
        self.assertEqual(group_wins.returncode, 1, group_wins.stderr)
        self.assertIn("timeout after 1s", group_wins.stdout)

        explicit_wins = self.run_cli(
            "search", "fixture", "--timeout", "3", "--no-fetch",
            "--format", "json", fixture_env=delayed,
        )
        self.assertEqual(explicit_wins.returncode, 0, explicit_wins.stderr)
        self.assertEqual(json.loads(explicit_wins.stdout)["outcome"], "success")

        route["timeout"] = None
        self.write_settings({
            "type": "slow",
            "routes": {"slow": route},
            "timeout": 1,
        })
        config_wins = self.run_cli(
            "search", "fixture", "--no-fetch", "--format", "json",
            fixture_env=delayed,
        )
        self.assertEqual(config_wins.returncode, 1, config_wins.stderr)
        self.assertIn("timeout after 1s", config_wins.stdout)


    def test_real_cli_accepts_edited_builtin_deleted_builtin_and_legacy_config(self):
        self.write_settings({
            "type": "fast",
            "routes": {
                "fast": {"label": "Edited", "sources": ["hackernews"], "timeout": None}
            },
            "timeout": 5,
        })
        edited = self.run_cli("search", "fixture", "--no-fetch", "--format", "json")
        self.assertEqual(edited.returncode, 0, edited.stderr)
        self.assertEqual(json.loads(edited.stdout)["diagnostics"]["active_sources"], ["hackernews"])

        deleted = self.run_cli("search", "fixture", "--route", "default", "--no-fetch", "--format", "json")
        self.assertEqual(deleted.returncode, 1)
        self.assertIn("unknown route: default; valid routes: fast", deleted.stderr)

        self.write_settings({
            "type": "dev",
            "disabled_sources": ["github"],
            "timeout": 5,
        })
        legacy = self.run_cli("search", "fixture", "--no-fetch", "--format", "json")
        self.assertEqual(legacy.returncode, 0, legacy.stderr)
        self.assertEqual(
            json.loads(legacy.stdout)["diagnostics"]["active_sources"],
            ["hackernews", "stackoverflow"],
        )


    def test_bad_routes_are_an_explicit_real_cli_configuration_error(self):
        self.write_settings({
            "type": "bad",
            "routes": {
                "bad": {"label": "Bad", "sources": ["hackernews"], "timeout": True}
            },
        })
        result = self.run_cli("search", "fixture", "--no-fetch", "--format", "json")
        self.assertEqual(result.returncode, 1)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["error_type"], "invalid_request")
        self.assertIn("routes.bad.timeout", payload["error"])


    def test_packaging_has_only_the_cli_entry_and_no_mcp_dependency(self):
        # Python 3.10 has no tomllib; use the stable declared console/dependency
        # lines here and inspect actual wheel metadata in smoke_install.py.
        import configparser
        import re
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        scripts = configparser.ConfigParser()
        scripts.read_string("[scripts]\n" + text.split("[project.scripts]\n")[1].split("\n[", 1)[0])
        metadata = {"scripts": {name: value.strip('\"') for name, value in scripts["scripts"].items()},
                    "dependencies": re.findall(r'\"([^\"]+)\"', text.split("dependencies = [", 1)[1].split("]", 1)[0])}
        self.assertEqual(metadata["scripts"], {"multi-search": "multi_search_mcp.cli:entrypoint"})
        self.assertFalse(any(dep.startswith("mcp") for dep in metadata["dependencies"]))

    def test_search_fetch_read_preserve_reference_and_complete_body_across_processes(self):
        searched = self.run_cli("search", "fixture", "--source", "hackernews")
        self.assertEqual(searched.returncode, 0, searched.stderr)
        payload = json.loads(searched.stdout)
        hit = payload["results"][0]
        self.assertEqual(hit["url"], URL)
        self.assertEqual(hit["providers"], ["hackernews"])
        self.assertTrue(hit["source_id"].startswith("src_"))
        self.assertEqual(payload["scrapes"][0]["markdown"], BODY[:1200])
        fetched = self.run_cli("fetch", hit["source_id"], "--full-content", no_http=True)
        self.assertEqual(fetched.returncode, 0, fetched.stderr)
        self.assertEqual(json.loads(fetched.stdout)["body"], BODY)
        self.assertTrue(json.loads(fetched.stdout)["cache_hit"])
        read = self.run_cli("read", hit["source_id"], "--offset", "1200", "--limit", "200", no_http=True)
        self.assertEqual(read.returncode, 0, read.stderr)
        self.assertEqual(json.loads(read.stdout)["content"], BODY[1200:1400])

    def test_version_probe_reports_installed_distribution_without_configuration(self):
        import importlib.metadata
        result = self.run_cli("--version", no_http=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "multi-search " + importlib.metadata.version("multi-search-mcp"))

    def test_missing_and_expired_references_are_structured_errors(self):
        missing = self.run_cli("fetch", "src_missing")
        self.assertEqual(missing.returncode, 1)
        self.assertEqual(json.loads(missing.stdout)["error_type"], "invalid_request")
        self.assertIn("unknown or expired", json.loads(missing.stdout)["error"])
        searched = self.run_cli("search", "fixture", "--source", "hackernews")
        source_id = json.loads(searched.stdout)["results"][0]["source_id"]
        read = self.run_cli("read", source_id, future=True, no_http=True)
        self.assertEqual(read.returncode, 1)
        self.assertIn("missing or expired", json.loads(read.stdout)["error"])
        fetch = self.run_cli("fetch", source_id, future=True, no_http=True)
        self.assertEqual(fetch.returncode, 1)
        self.assertIn("unknown or expired", json.loads(fetch.stdout)["error"])

    def test_production_url_validation_rejects_loopback_even_with_fixture(self):
        result = self.run_cli("fetch", "--url", "http://127.0.0.1/private")
        self.assertEqual(result.returncode, 1)
        self.assertIn("loopback", json.loads(result.stdout)["error"])

    def test_url_file_input_reaches_validation_without_the_shell(self):
        url_file = self.isolation.root / "observed-url.txt"
        url_file.write_text("http://127.0.0.1/private\n", encoding="utf-8")
        result = self.run_cli("fetch", "--url-file", str(url_file))
        self.assertEqual(result.returncode, 1)
        self.assertIn("loopback", json.loads(result.stdout)["error"])

    def test_zero_partial_and_all_failed_searches_have_distinct_outcomes(self):
        cases = (("empty", ["hackernews"], "empty", 0),
                 ("fixture", ["hackernews", "brave"], "partial", 0),
                 ("failure", ["hackernews", "brave"], "failed", 1))
        for query, sources, outcome, exit_code in cases:
            for output_format in ("json", "human", "markdown"):
                with self.subTest(query=query, output_format=output_format):
                    args = ["search", query, "--format", output_format]
                    for source in sources:
                        args.extend(["--source", source])
                    result = self.run_cli(*args)
                    self.assertEqual(result.returncode, exit_code, result.stderr)
                    if output_format == "json":
                        payload = json.loads(result.stdout)
                        self.assertEqual(payload["outcome"], outcome)
                        if "brave" in sources:
                            self.assertTrue(any(row["source"] == "brave" and "missing" in row["error"] for row in payload["errors"]))
                        if query == "failure":
                            self.assertTrue(any(row["source"] == "hackernews" and "503" in row["error"] for row in payload["errors"]))
                    else:
                        self.assertIn("outcome: " + outcome, result.stdout)
                        if "brave" in sources:
                            self.assertIn("missing BRAVE", result.stdout)
                        if query == "failure":
                            self.assertIn("503", result.stdout)

    def test_partial_exa_payload_keeps_healthy_exa_and_hn_results_and_reports_notices(self):
        self.environment["EXA_API_KEY"] = "synthetic-exa-key"
        args = ("--source", "exa", "--source", "hackernews", "--no-fetch")
        result = self.run_cli("search", '"quoted phrase"', *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        response = json.loads(result.stdout)
        self.assertEqual(response["outcome"], "success")
        self.assertEqual({r["source"]: r["raw_hits"] for r in response["provider_status"]},
                         {"exa": 4, "hackernews": 1})
        self.assertEqual(len(response["results"]), 5)
        self.assertNotIn("Developer-only", result.stdout)
        self.assertNotIn("https://[malformed", result.stdout)
        notices = [n["notice"] for n in response["notices"] if n["source"] == "exa"]
        self.assertTrue(any("RESTRICTIONS_RELAXED" in text for text in notices))
        self.assertTrue(any("Skipped 2 malformed" in text for text in notices))
        for fmt in ("human", "markdown", "json"):
            restricted = self.run_cli("search", "term site:docs.example.org", *args, "--format", fmt)
            self.assertEqual(restricted.returncode, 0, restricted.stderr)
            self.assertIn("RESTRICTIONS_RELAXED", restricted.stdout)
            self.assertIn("https://docs.example.org/article", restricted.stdout)
            self.assertIn("https://en.docs.example.org/a", restricted.stdout)
            self.assertNotIn("https://notdocs.example.org/", restricted.stdout)
            self.assertNotIn("https://other.example.org/", restricted.stdout)
            self.assertNotIn(URL, restricted.stdout)

    def test_deepseek_explicit_search_and_fusion_via_cli(self):
        key = "fixture-deepseek-account"
        self.environment["DEEPSEEK_API_KEY"] = key
        args = ("search", "--source", "deepseek", "--count", "3", "--no-fetch")
        result = self.run_cli(*args, "--", "检索" * 70)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(key, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["diagnostics"]["active_sources"], ["deepseek"])
        self.assertEqual(payload["scrapes"], [])
        self.assertTrue(any("128" in n["notice"] for n in payload["notices"]))
        hit, = payload["results"]
        self.assertEqual(hit["content"], "DeepSeek fixture excerpt")
        self.assertFalse(hit["body_available"])
        self.assertEqual(hit["published_at"], "2026-01-01T00:00:00Z")
        self.assertEqual(hit["provider_ranks"][0]["native_score"], 2.4)
        combined = self.run_cli(*args, "--source", "hackernews", "--", "fixture")
        self.assertEqual(combined.returncode, 0, combined.stderr)
        fused, = json.loads(combined.stdout)["results"]
        self.assertEqual(fused["providers"], ["deepseek", "hackernews"])
        empty = self.run_cli(*args, "--", "empty")
        self.assertEqual(empty.returncode, 0, empty.stderr)
        self.assertEqual(json.loads(empty.stdout)["outcome"], "empty")

    def test_deepseek_missing_key_and_rate_limit_do_not_drop_healthy_sources(self):
        args = ("search", "--source", "deepseek", "--count", "3", "--no-fetch")
        missing = self.run_cli(*args, "--", "missing")
        self.assertEqual(missing.returncode, 1)
        self.assertEqual(json.loads(missing.stdout)["errors"][0]["error_type"], "missing_key")
        self.environment["DEEPSEEK_API_KEY"] = "fixture-deepseek-account"
        limited = self.run_cli(*args, "--source", "hackernews", "--", "slow down")
        self.assertEqual(limited.returncode, 0, limited.stderr)
        payload = json.loads(limited.stdout)
        self.assertEqual(payload["outcome"], "partial")
        self.assertEqual(payload["results"][0]["providers"], ["hackernews"])
        self.assertEqual(payload["errors"][0]["error_type"], "rate_limit")
        retry = self.run_cli(*args, "--", "should be cooling")
        self.assertEqual(retry.returncode, 1)
        self.assertEqual(json.loads(retry.stdout)["errors"][0]["error_type"], "rate_limit")
        self.assertNotIn("fixture-deepseek-account", limited.stdout + limited.stderr + retry.stdout + retry.stderr)

    def test_repeated_exa_search_reports_cooldown_instead_of_missing_key(self):
        self.environment["EXA_API_KEY"] = "synthetic-exa-key"
        first = self.run_cli("search", "cooldown", "--source", "exa", "--no-fetch")
        self.assertEqual(first.returncode, 1)
        until = json.loads(first.stdout)["key_status_summary"][0]["cooldown_until"]
        self.assertTrue(until)
        second = self.run_cli("search", "would otherwise succeed", "--source", "exa", "--no-fetch")
        self.assertEqual(second.returncode, 1)
        response = json.loads(second.stdout)
        self.assertEqual(response["errors"][0]["stage"], "search")
        self.assertEqual(response["errors"][0]["error_type"], "rate_limit")
        self.assertEqual(response["provider_status"][0]["errors"][0]["retry_at"], until)
        self.assertNotIn("missing API key", second.stdout)

    def test_answer_only_is_an_empty_success_alongside_a_failed_provider(self):
        self.environment["BAIDU_QIANFAN_API_KEY"] = "synthetic-baidu-key"
        result = self.run_cli("search", "probe", "--source", "baidu", "--source", "parallel", "--no-fetch")
        self.assertEqual(result.returncode, 0, result.stderr)
        response = json.loads(result.stdout)
        self.assertEqual(response["outcome"], "partial")
        self.assertEqual(response["results"], [])
        self.assertEqual(response["provider_status"][0],
                         {"source": "baidu", "status": "ok", "raw_hits": 0, "errors": []})
        self.assertEqual(response["errors"][0]["error_type"], "missing_key")

    def test_invalid_scrape_chain_fails_before_charging_a_key_but_no_fetch_still_runs(self):
        self.environment["EXA_API_KEY"] = "synthetic-exa-key"
        self.write_settings({"scrape_backends": []})
        doctor = self.run_cli("doctor", "--no-keys")
        self.assertEqual(doctor.returncode, 1, doctor.stdout)
        self.assertIn("scrape_backends", json.loads(doctor.stdout)["config_error"])
        blocked = self.run_cli("search", "cooldown", "--source", "exa")
        self.assertEqual(blocked.returncode, 1)
        self.assertIn("scrape_backends", blocked.stderr)
        # If preflight ran too late the previous request would have cooled this key.
        allowed = self.run_cli("search", "probe", "--source", "exa", "--no-fetch")
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        self.assertTrue(json.loads(allowed.stdout)["results"])

    def test_keys_file_tavily_search_follows_save_replace_and_delete(self):
        from multi_search_mcp.src.state.keys import write_keys_file_atomic
        keys_file = self.isolation.home / ".multi-search" / "keys.json"
        env = dict(self.environment)
        env.pop("TAVILY_API_KEY", None)

        def search(expected_key_value, query="ok"):
            child_env = dict(env, CLI_FIXTURE_TAVILY_KEY=expected_key_value)
            return subprocess.run(
                [sys.executable, "-B", "-m", "multi_search_mcp.cli", "search", query,
                 "--source", "tavily", "--format", "json"],
                cwd=self.isolation.root, env=child_env,
                capture_output=True, text=True, encoding="utf-8", timeout=30,
            )

        write_keys_file_atomic(keys_file, {"tavily": "synthetic-search-key-0013"})
        first = search("synthetic-search-key-0013")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(json.loads(first.stdout)["provider_status"][0]["status"], "ok")
        self.assertNotIn("synthetic-search-key-0013", first.stdout + first.stderr)

        write_keys_file_atomic(keys_file, {"tavily": "synthetic-search-key-0014"})
        replaced = search("synthetic-search-key-0014")
        self.assertEqual(replaced.returncode, 0, replaced.stderr)
        stale = search("synthetic-search-key-0013")
        self.assertEqual(json.loads(stale.stdout)["provider_status"][0]["errors"][0]["error_type"], "invalid")

        write_keys_file_atomic(keys_file, {})
        missing = search("synthetic-search-key-0014")
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("missing TAVILY_API_KEY", missing.stdout + missing.stderr)
        self.assertNotIn("synthetic-search-key-0014", missing.stdout + missing.stderr)

        # Outcome classes through the same file-backed process path, including the key-pool
        # wrapper (search_runner.py), which must preserve the provider's error_type.
        # A fresh key per case: a 432 persists key cooldown in the isolated state DB.
        for index, (query, expected) in enumerate((("quota", "quota_exhausted"), ("network", "network"))):
            key_value = f"synthetic-search-key-001{5 + index}"
            write_keys_file_atomic(keys_file, {"tavily": key_value})
            outcome = search(key_value, query)
            errors = json.loads(outcome.stdout)["provider_status"][0]["errors"]
            self.assertEqual(errors[0]["error_type"], expected, query)
            self.assertNotIn(key_value, outcome.stdout + outcome.stderr)

    def test_legacy_keys_file_is_copied_once_and_used_by_a_search_process(self):
        """A real CLI process copies ~/.search-keys.json to ~/.multi-search/keys.json and
        searches with it. The expected key reaches the child only as CLI_FIXTURE_TAVILY_KEY,
        never as a provider env var, so the keys file is the only key source."""
        legacy_value = "synthetic-legacy-key-0021"
        home = self.isolation.home
        legacy = home / ".search-keys.json"
        target = home / ".multi-search" / "keys.json"
        target.unlink()
        legacy.write_text(json.dumps({"tavily": legacy_value}), encoding="utf-8")
        legacy_bytes = legacy.read_bytes()
        env = dict(self.environment, CLI_FIXTURE_TAVILY_KEY=legacy_value)
        env.pop("TAVILY_API_KEY", None)

        searched = subprocess.run(
            [sys.executable, "-B", "-m", "multi_search_mcp.cli", "search", "ok",
             "--source", "tavily", "--format", "json"],
            cwd=self.isolation.root, env=env,
            capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(searched.returncode, 0, searched.stderr)
        self.assertEqual(json.loads(searched.stdout)["provider_status"][0]["status"], "ok")
        self.assertNotIn(legacy_value, searched.stdout + searched.stderr)
        self.assertEqual(target.read_bytes(), legacy_bytes)
        self.assertEqual(legacy.read_bytes(), legacy_bytes)
        if os.name == "posix":
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)

        doctor = subprocess.run(
            [sys.executable, "-B", "-m", "multi_search_mcp.cli", "doctor", "--format", "json"],
            cwd=self.isolation.root, env=env,
            capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(doctor.returncode, 0, doctor.stderr)
        row = json.loads(doctor.stdout)["key_sources"]["tavily"]
        self.assertEqual(row, {"effective_source": "file", "env_vars_set": [],
                               "file_present": True, "file_key_count": 1})
        self.assertNotIn(legacy_value, doctor.stdout + doctor.stderr)


if __name__ == "__main__":
    unittest.main()
