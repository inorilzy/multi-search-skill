"""DeepSeek remains opt-in across CLI, settings, and credential discovery."""
import io
import json
import os
import unittest
from pathlib import Path
from unittest import mock

from multi_search_mcp import cli
from multi_search_mcp.src.plugins import login as login_module
from multi_search_mcp.src.search import registry
from multi_search_mcp.src.search.resolve import build_counts
from scripts.test_isolation import isolated_test_environment


ROOT = Path(__file__).resolve().parents[1]
SYNTHETIC_KEY = "synthetic-deepseek-search-key"


def run_cli(*args, stdin=""):
    out, err = io.StringIO(), io.StringIO()
    with mock.patch("sys.stdin", io.StringIO(stdin)):
        code = cli.main(args, stdout=out, stderr=err)
    return code, json.loads(out.getvalue()), out.getvalue() + err.getvalue()


class DeepSeekRegistrationTests(unittest.TestCase):
    def test_config_counts_follow_existing_source_precedence(self):
        self.assertEqual(build_counts({})["deepseek"], 10)
        self.assertEqual(build_counts({"counts": {"deepseek": 20}})["deepseek"], 20)
        self.assertEqual(build_counts({"deepseek_count": 24})["deepseek"], 24)
        self.assertEqual(build_counts({"deepseek_count": 24}, global_count=500)["deepseek"], 50)
        self.assertEqual(build_counts({}, global_count=0)["deepseek"], 1)

    def test_preexisting_key_does_not_enable_any_builtin_route(self):
        with isolated_test_environment(source_root=ROOT), mock.patch.dict(
            os.environ, {"DEEPSEEK_API_KEY": SYNTHETIC_KEY},
        ):
            specs = registry.build_provider_registry()
            called = []
            for name, spec in specs.items():
                def fake(*_args, name=name):
                    called.append(name)
                    return []
                spec.call = fake
            with mock.patch.object(registry, "build_provider_registry", return_value=specs):
                for route in ("default", "fast", "all", "social", "dev"):
                    with self.subTest(route=route):
                        _, payload, streams = run_cli("search", "--route", route, "--no-fetch", "--no-state", "probe")
                        self.assertNotIn("deepseek", payload["diagnostics"]["active_sources"])
                        self.assertNotIn("deepseek", {row["source"] for row in payload["provider_status"]})
                        self.assertNotIn(SYNTHETIC_KEY, streams)
            self.assertNotIn("deepseek", called)

    def test_explicit_cli_source_and_custom_route_resolve_with_deepseek(self):
        calls = []
        def fake(query, key, count, *, timeout, deadline):
            calls.append((query, key, count, timeout, deadline))
            return [{"source": "deepseek", "title": "Opt-in evidence", "url": "https://example.test/evidence"}]

        with isolated_test_environment(source_root=ROOT) as test_env, mock.patch.object(
            registry, "search_deepseek", fake,
        ), mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": SYNTHETIC_KEY}):
            self.assertEqual(run_cli("search", "--source", "deepseek", "--no-fetch", "--no-state", "probe")[0], 0)
            options = {
                "type": "curated", "counts": {"deepseek": 21},
                "routes": {"curated": {"label": "Curated", "sources": ["deepseek"], "timeout": 5}},
            }
            path = test_env.root / "curated.json"
            path.write_text(json.dumps(options), encoding="utf-8")
            with mock.patch.dict(os.environ, {"MULTI_SEARCH_CONFIG": str(path)}):
                code, payload, streams = run_cli("search", "--no-fetch", "--no-state", "试试")
                self.assertEqual(code, 0, streams)
                self.assertEqual(payload["route"], "curated")
                self.assertEqual(payload["results"][0]["source"], "deepseek")
                self.assertNotIn(SYNTHETIC_KEY, streams)
        self.assertEqual([(query, key, count) for query, key, count, _, _ in calls], [
            ("probe", SYNTHETIC_KEY, 10), ("试试", SYNTHETIC_KEY, 21),
        ])
        self.assertGreater(calls[1][3], 0)
        self.assertLessEqual(calls[1][3], 5)
        self.assertIsNotNone(calls[1][4])

    def test_save_doctor_and_catalog_are_local_without_balance_requests(self):
        with isolated_test_environment(source_root=ROOT), mock.patch.object(
            login_module, "collect_balances", side_effect=AssertionError("unexpected balance request"),
        ) as balance:
            absent, payload, streams = run_cli("search", "--source", "deepseek", "--no-fetch", "probe")
            self.assertEqual(absent, 1)
            self.assertIn("missing DEEPSEEK_API_KEY", streams)
            self.assertEqual(payload["provider_status"][0]["errors"][0]["error_type"], "missing_key")
            code, payload, streams = run_cli("login", "deepseek", "--method", "api", "--format", "json", stdin=SYNTHETIC_KEY)
            self.assertEqual(code, 0, streams)
            self.assertTrue(payload["saved"])
            self.assertEqual(payload["credential"], "deepseek")
            self.assertNotIn(SYNTHETIC_KEY, streams)
            self.assertNotIn("balance", payload)
            code, payload, streams = run_cli("doctor")
            self.assertEqual(code, 0, streams)
            self.assertTrue(payload["configured_keys"]["deepseek"])
            self.assertNotIn(SYNTHETIC_KEY, streams)
            code, payload, streams = run_cli("sources")
            self.assertEqual(code, 0, streams)
            source = next(source for source in payload["sources"] if source["name"] == "deepseek")
            plugin = next(plugin for plugin in payload["plugins"] if plugin["id"] == "deepseek")
            self.assertEqual(source["routes"], [])
            self.assertFalse(plugin["balance_supported"])
            self.assertEqual(source["env"], ["DEEPSEEK_API_KEY"])
        balance.assert_not_called()
