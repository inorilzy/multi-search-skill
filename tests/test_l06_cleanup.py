"""Regression checks for L06g (duplicate assignment) and L06h (type hints)."""
from collections.abc import Callable
import inspect
import unittest
from typing import get_type_hints
from unittest import mock

from multi_search_mcp.src import search_web
from multi_search_mcp.src.search import resolve
from multi_search_mcp.src.search.resolve import SearchPlanRequest, resolve_search_plan


class TypeHintResolutionTests(unittest.TestCase):
    def test_run_search_web_type_hints_resolve_callable(self):
        hints = get_type_hints(search_web.run_search_web)
        self.assertEqual(
            hints["query_runs_observer"],
            Callable[[list[tuple[str, list[dict]]]], None] | None,
        )
        self.assertIs(hints["return"], dict)

    def test_public_functions_in_search_web_and_resolve_have_resolvable_hints(self):
        checked = []
        for module in (search_web, resolve):
            for name, obj in inspect.getmembers(module, inspect.isfunction):
                if obj.__module__ == module.__name__ and not name.startswith("_"):
                    with self.subTest(function=f"{module.__name__}.{name}"):
                        hints = get_type_hints(obj)
                        self.assertIsInstance(hints, dict)
                        checked.append(f"{module.__name__}.{name}")
        self.assertIn("multi_search_mcp.src.search_web.run_search_web", checked)
        self.assertIn("multi_search_mcp.src.search.resolve.resolve_search_plan", checked)


class ResolveScrapeTimeoutTests(unittest.TestCase):
    def test_resolve_search_plan_computes_scrape_timeout_once(self):
        real = resolve.resolve_nonnegative
        calls = []

        def spy(value, cfg, key, default):
            calls.append((key, value, default))
            return real(value, cfg, key, default)

        with mock.patch.object(resolve, "resolve_nonnegative", side_effect=spy):
            plan = resolve_search_plan(
                SearchPlanRequest(query="q", scrape_timeout=45),
                {"scrape_url_timeout": 30},
            )

        self.assertEqual(plan.scrape_timeout, 45)
        self.assertEqual(plan.scrape_url_timeout, 30)
        scrape_timeout_calls = [call for call in calls if call[0] == "scrape_timeout"]
        self.assertEqual(scrape_timeout_calls, [("scrape_timeout", 45, 60)])

    def test_resolve_search_plan_preserves_scrape_timeout_defaults_and_inheritance(self):
        default_plan = resolve_search_plan(SearchPlanRequest(query="q"), {})
        self.assertEqual(default_plan.scrape_timeout, 60)
        self.assertEqual(default_plan.scrape_url_timeout, 60)

        config_plan = resolve_search_plan(
            SearchPlanRequest(query="q"),
            {"scrape_timeout": 25},
        )
        self.assertEqual(config_plan.scrape_timeout, 25)
        self.assertEqual(config_plan.scrape_url_timeout, 25)


if __name__ == "__main__":
    unittest.main()
