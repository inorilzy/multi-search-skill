"""Offline Brave and Exa logout through the CLI with isolated credentials."""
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
from multi_search_mcp.src.plugins import oauth_store


class DashboardLogoutTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        env = mock.patch.dict(os.environ, {"HOME": home.name, "USERPROFILE": home.name})
        env.start()
        self.addCleanup(env.stop)
        self.keys = Path(home.name) / ".multi-search" / "keys.json"
        self.keys.parent.mkdir()
        self.search = {"brave": "synthetic-search", "exa": "synthetic-exa"}
        self.other = {"parallel_account": {"access_token": "synthetic-other"}}
        self.web = {"cookie": "synthetic-cookie", "login_id": "first"}

    def run_logout(self, *args, code=0):
        stdout, stderr = io.StringIO(), io.StringIO()
        result = cli.main(["logout", *args], stdout=stdout, stderr=stderr)
        self.assertNotIn("synthetic-", stdout.getvalue() + stderr.getvalue())
        self.assertEqual(result, code, stderr.getvalue())
        if not code:
            return json.loads(stdout.getvalue())

    def test_dashboard_logout_is_web_only_even_on_retry(self):
        for provider, entry in (("brave", "brave_dashboard"), ("exa", "exa_admin")):
            for has_web, has_api in ((True, False), (False, True), (True, True)):
                with self.subTest(provider=provider, web=has_web, api=has_api):
                    keys = dict(self.search) if has_api else {}
                    if has_api:
                        keys["exa_admin"] = "synthetic-admin"
                    self.keys.write_text(json.dumps(keys), encoding="utf-8")
                    oauth_store.write_oauth_file_atomic(None, {**self.other, **({entry: self.web} if has_web else {})})
                    for expected in (has_web, False):
                        result = self.run_logout(provider, "--credential", entry)
                        self.assertEqual(result["removed"], expected)
                        self.assertEqual(result["method"], "chrome")
                        self.assertEqual(oauth_store.read_oauth_file(), self.other)
                        self.assertEqual(json.loads(self.keys.read_text()), keys)

    def test_explicit_method_and_default_search_scope(self):
        keys = {**self.search, "exa_admin": "synthetic-admin"}
        self.keys.write_text(json.dumps(keys), encoding="utf-8")
        oauth_store.set_entry("exa_admin", self.web)
        self.run_logout("brave", "--credential", "brave_dashboard", "--method", "api", code=2)
        self.run_logout("exa", "--credential", "exa", "--method", "chrome", code=2)
        result = self.run_logout("exa", "--credential", "exa_admin", "--method", "api")
        self.assertTrue(result["removed"])
        self.assertEqual(result["method"], "api")
        self.assertEqual(json.loads(self.keys.read_text()), self.search)
        for provider in self.search:
            self.assertTrue(self.run_logout(provider)["removed"])
        self.assertEqual(json.loads(self.keys.read_text()), {})
        self.assertEqual(oauth_store.get_entry("exa_admin"), self.web)
        self.assertTrue(self.run_logout("exa", "--method", "chrome")["removed"])
        self.assertIsNone(oauth_store.get_entry("exa_admin"))

    def test_concurrent_logout_preserves_api_and_other_sessions(self):
        keys = {**self.search, "exa_admin": "synthetic-admin"}
        self.keys.write_text(json.dumps(keys), encoding="utf-8")
        oauth_store.write_oauth_file_atomic(None, {**self.other, "exa_admin": self.web, "brave_dashboard": self.web})
        # The suite resets child HOME, so restore this fixture before loading the CLI.
        jobs = [subprocess.Popen(
            [sys.executable, "-c", "import os, runpy, sys; "
             "os.environ['HOME'] = os.environ['USERPROFILE'] = sys.argv.pop(1); "
             "runpy.run_module('multi_search_mcp.cli', run_name='__main__', alter_sys=True)",
             os.environ["HOME"], "logout", provider, "--credential", entry],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ) for provider, entry in (("exa", "exa_admin"), ("brave", "brave_dashboard"), ("exa", "exa_admin"))]
        results = [job.communicate(timeout=15) for job in jobs]
        self.assertNotIn("synthetic-", str(results))
        self.assertEqual([job.returncode for job in jobs], [0, 0, 0], results)
        self.assertEqual(sum(json.loads(out)["removed"] for out, _ in results), 2)
        self.assertEqual(oauth_store.read_oauth_file(), self.other)
        self.assertEqual(json.loads(self.keys.read_text()), keys)

    def test_replacement_between_read_and_delete_survives(self):
        oauth_store.set_entry("exa_admin", self.web)
        replacement = {"cookie": "synthetic-new", "login_id": "second"}
        delete = oauth_store.delete_entry

        def replace_then_delete(entry, **kwargs):
            oauth_store.set_entry(entry, replacement)
            return delete(entry, **kwargs)

        with mock.patch.object(oauth_store, "delete_entry", side_effect=replace_then_delete):
            self.run_logout("exa", "--credential", "exa_admin", code=1)
        self.assertEqual(oauth_store.get_entry("exa_admin"), replacement)
