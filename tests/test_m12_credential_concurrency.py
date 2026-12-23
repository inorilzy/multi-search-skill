"""Offline credential races. The child signals only after a failed lock attempt."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from multi_search_mcp.src.plugins import accounts, login, oauth, oauth_store
from multi_search_mcp.src.state import credential_lock, mark_exhausted
from multi_search_mcp.src.state.keys import KeysError


def competing_writer(operation):
    # Also run by the Rust test while keys_file::update owns the lock.
    attempt = credential_lock._try_lock

    def signal_contention(parent):
        result = attempt(parent)
        if result is None:
            credential_lock._try_lock = attempt
            print("waiting", flush=True)
        return result

    credential_lock._try_lock = signal_contention
    if operation == "oauth":
        oauth_store.set_entry("other", {"client_id": "synthetic"})
    else:
        login._save_key("exa", "synthetic-new")


class CredentialConcurrency(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        home = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.stack.enter_context(patch.dict(os.environ, HOME=home, USERPROFILE=home))
        self.path = login.default_keys_file()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def compete_before_replace(self, operation):
        replace = os.replace
        children = []

        def delayed_replace(src, dst):
            tests = Path(__file__).resolve().parent
            # Restore the fixture HOME after suite isolation so both writers use the same lock.
            child = subprocess.Popen(
                [sys.executable, "-B", "-c", "import os, sys; "
                 "os.environ['HOME'] = os.environ['USERPROFILE'] = sys.argv[1]; "
                 "from test_m12_credential_concurrency import competing_writer; "
                 "competing_writer(sys.argv[2])", os.environ["HOME"], operation],
                cwd=tests.parent, env={**os.environ, "PYTHONPATH": str(tests)},
                stdout=subprocess.PIPE, text=True,
            )
            children.append(self.stack.enter_context(child))
            self.assertEqual(child.stdout.readline().strip(), "waiting")
            replace(src, dst)

        self.stack.enter_context(patch.object(os, "replace", delayed_replace))
        return children

    def test_account_and_key_writes_both_survive(self):
        children = self.compete_before_replace("keys")
        row = accounts.create_account("exa", "fixture")
        self.assertEqual(children[0].wait(timeout=10), 0)
        data = json.loads(self.path.read_text())
        self.assertEqual(data["accounts"]["exa"][0]["id"], row["id"])
        self.assertEqual(data["exa"], "synthetic-new")

    def test_oauth_deletion_is_not_reverted_by_another_writer(self):
        oauth_store.set_entry("obsolete", {"access_token": "synthetic"})
        children = self.compete_before_replace("oauth")
        self.assertTrue(oauth_store.delete_entry("obsolete"))
        self.assertEqual(children[0].wait(timeout=10), 0)
        self.assertEqual(oauth_store.read_oauth_file(), {"other": {"client_id": "synthetic"}})

    def test_stale_refresh_cannot_undo_logout(self):
        entry = oauth_store.PARALLEL_ACCOUNT_ENTRY
        record = {"refresh_token": "synthetic-old"}
        oauth_store.set_entry(entry, record)

        def refresh(*args, **kwargs):
            self.assertTrue(oauth_store.delete_entry(entry))
            return {"access_token": "synthetic-new"}

        with patch.object(oauth, "_post_form", refresh), self.assertRaises(oauth.OAuthFlowError):
            oauth.parallel_access_token(record)
        self.assertIsNone(oauth_store.get_entry(entry))

    def test_logout_does_not_delete_a_login_saved_during_revoke(self):
        entry = oauth_store.PARALLEL_ACCOUNT_ENTRY
        oauth_store.set_entry(entry, {"refresh_token": "synthetic-old"})
        replacement = {"access_token": "synthetic-replacement"}

        def revoke(*args, **kwargs):
            oauth_store.set_entry(entry, replacement)

        with patch.object(oauth, "_post_form", revoke), self.assertRaises(oauth_store.OAuthStoreError):
            oauth.parallel_logout()
        self.assertEqual(oauth_store.get_entry(entry), replacement)

    def test_corrupt_oauth_bytes_are_neither_echoed_nor_replaced(self):
        path = oauth_store.default_oauth_file()
        original = b'{"access_token":"synthetic-invalid-\xff"}'
        path.write_bytes(original)
        with self.assertRaises(oauth_store.OAuthStoreError) as raised:
            oauth_store.set_entry("other", {})
        self.assertNotIn("synthetic", str(raised.exception))
        self.assertEqual(path.read_bytes(), original)

    def test_timeout_and_failed_replace_preserve_bytes_and_release_lock(self):
        original = b'{"jina":"synthetic", "unknown":42}'
        self.path.write_bytes(original)
        with credential_lock.credential_lock(self.path, KeysError), patch.object(
            credential_lock.time, "monotonic", side_effect=[0, 6]
        ), self.assertRaisesRegex(KeysError, "busy"):
            mark_exhausted._mark_config_exhausted("synthetic")
        with patch.object(os, "replace", side_effect=OSError), self.assertRaises(OSError):
            login.logout("jina")
        self.assertEqual(self.path.read_bytes(), original)
        self.assertTrue(mark_exhausted._mark_config_exhausted("synthetic"))
        self.assertEqual(json.loads(self.path.read_text())["unknown"], 42)
