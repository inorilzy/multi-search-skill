"""L05 regression tests: unified Python home and ``~/.multi-search`` resolution."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from multi_search_mcp.src.plugins import cache, oauth_store, quota_record, usage_store
from multi_search_mcp.src.providers import xkit
from multi_search_mcp.src.state import backoff, keys, state_store
from multi_search_mcp.src.support import config, debug_log, home

_HOME_KEYS = (
    "USERPROFILE",
    "HOME",
    "HOMEDRIVE",
    "HOMEPATH",
    "MULTI_SEARCH_CONFIG",
    "MULTI_SEARCH_CONFIG_DB",
    "MULTI_SEARCH_STATE_DB",
    "MULTI_SEARCH_DEBUG_LOG",
)


def _clean_env(**overrides: str) -> dict[str, str]:
    base = {k: v for k, v in os.environ.items() if k not in _HOME_KEYS}
    base.update(overrides)
    return base


class HomeContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="l05-home-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.profile = self.root / "profile"
        self.posix_home = self.root / "posix-home"
        self.missing = self.root / "does-not-exist"
        self.profile.mkdir()
        self.posix_home.mkdir()

    def test_environment_priority_matrix(self):
        cases = [
            ("conflict_userprofile_wins", {"USERPROFILE": str(self.profile), "HOME": str(self.posix_home)}, self.profile),
            ("only_userprofile", {"USERPROFILE": str(self.profile)}, self.profile),
            ("only_home", {"HOME": str(self.posix_home)}, self.posix_home),
            ("empty_userprofile_falls_back_to_home", {"USERPROFILE": "", "HOME": str(self.posix_home)}, self.posix_home),
            ("empty_home_keeps_userprofile", {"USERPROFILE": str(self.profile), "HOME": ""}, self.profile),
            ("homedrive_homepath", {"HOMEDRIVE": "C:", "HOMEPATH": "\\Users\\synthetic"}, Path("C:\\Users\\synthetic")),
            ("partial_homedrive_only", {"HOMEDRIVE": "C:"}, None),
            ("partial_homepath_only", {"HOMEPATH": "\\Users\\synthetic"}, None),
            ("empty_homedrive_or_homepath", {"HOMEDRIVE": "", "HOMEPATH": "\\Users\\synthetic"}, None),
            ("all_empty", {"USERPROFILE": "", "HOME": "", "HOMEDRIVE": "", "HOMEPATH": ""}, None),
            ("all_missing", {}, None),
            ("nonexistent_userprofile_still_wins", {"USERPROFILE": str(self.missing), "HOME": str(self.posix_home)}, self.missing),
        ]
        for label, env, expected in cases:
            with self.subTest(case=label):
                self.assertEqual(home.home_from_environment(env), expected)
                if expected is not None:
                    self.assertEqual(home.resolve_home(env), expected)
                    self.assertEqual(home.app_data_dir(env), expected / ".multi-search")
        self.assertFalse(self.missing.exists())

    def test_all_missing_falls_back_to_path_home(self):
        fallback = self.root / "fallback-home"
        with mock.patch.dict(os.environ, _clean_env(), clear=True), mock.patch(
            "pathlib.Path.home", return_value=fallback
        ):
            self.assertIsNone(home.home_from_environment())
            self.assertEqual(home.resolve_home(), fallback)
            self.assertEqual(home.app_data_dir(), fallback / ".multi-search")

    def test_expand_user_path_follows_shared_contract_and_preserves_explicit_paths(self):
        env = {"USERPROFILE": str(self.profile), "HOME": str(self.posix_home)}
        self.assertEqual(home.expand_user_path("~", env), self.profile)
        self.assertEqual(home.expand_user_path("~/a/b.json", env), self.profile / "a/b.json")
        self.assertEqual(home.expand_user_path("~//nested/c.json", env), self.profile / "nested/c.json")
        self.assertEqual(home.expand_user_path("~\\win\\c.json", env), self.profile / "win\\c.json")
        self.assertEqual(home.expand_user_path("/abs/path.json", env), Path("/abs/path.json"))
        self.assertEqual(home.expand_user_path("rel/path.json", env), Path("rel/path.json"))
        with mock.patch("os.path.expanduser", return_value="/other/x") as mocked:
            self.assertEqual(home.expand_user_path("~otheruser/x", env), Path("/other/x"))
            mocked.assert_called_once_with("~otheruser/x")

    def test_all_modules_agree_when_userprofile_conflicts_with_home(self):
        env = _clean_env(USERPROFILE=str(self.profile), HOME=str(self.posix_home))
        expected_dir = self.profile / ".multi-search"
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(config.home_from_environment(), self.profile)
            self.assertEqual(config.user_config_path(), expected_dir / "multi-search-config.json")
            self.assertEqual(config.config_db_path(), expected_dir / "config.sqlite")
            self.assertEqual(keys.default_keys_file(), expected_dir / "keys.json")
            self.assertEqual(oauth_store.default_oauth_file(), expected_dir / "oauth.json")
            self.assertEqual(xkit.twitter_session_path(), expected_dir / "twitter-session.json")
            self.assertEqual(
                Path(xkit.resolve_twitter_cookies_path("")),
                self.profile / ".mcp-twikit" / "cookies.json",
            )
            self.assertEqual(
                Path(xkit.resolve_twitter_cookies_path("~/custom/cookies.json")),
                self.profile / "custom" / "cookies.json",
            )
            self.assertEqual(debug_log.runs_dir(), expected_dir / "logs" / "runs")
            self.assertEqual(backoff.backoff_path(), expected_dir / "provider-backoff.json")
            self.assertEqual(state_store.default_state_path(), expected_dir / "state.sqlite")
            self.assertEqual(usage_store.default_usage_path(), expected_dir / "usage.sqlite")
            self.assertEqual(cache.default_cache_path(), expected_dir / "balance-cache.json")
            self.assertEqual(quota_record.default_quota_path(), expected_dir / "quota-records.json")
            self.assertEqual(
                xkit._display_path(self.profile / "cookies.json"),
                f"~{os.sep}cookies.json",
            )
            self.assertEqual(
                xkit.scrub_twitter_error(f"failed at {self.profile}/cookies.json"),
                "failed at ~/cookies.json",
            )

    def test_nonexistent_userprofile_does_not_fall_back_or_migrate_from_home(self):
        posix_dir = self.posix_home / ".multi-search"
        posix_dir.mkdir()
        (posix_dir / "keys.json").write_text(json.dumps({"tavily": "from-posix-home"}), encoding="utf-8")
        (self.posix_home / ".search-keys.json").write_text(json.dumps({"brave": "legacy-posix"}), encoding="utf-8")
        (posix_dir / "oauth.json").write_text(json.dumps({"parallel_account": {"access_token": "tok"}}), encoding="utf-8")
        (posix_dir / "multi-search-config.json").write_text(json.dumps({"timeout": 12}), encoding="utf-8")
        (posix_dir / "twitter-session.json").write_text(json.dumps({"screen_name": "old"}), encoding="utf-8")

        env = _clean_env(USERPROFILE=str(self.missing), HOME=str(self.posix_home))
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(keys.default_keys_file(), self.missing / ".multi-search" / "keys.json")
            self.assertEqual(keys.load_keys(), {})
            self.assertEqual(oauth_store.read_oauth_file(), {})
            self.assertIsNone(xkit.read_twitter_session())
            self.assertEqual(config.user_config_path(), self.missing / ".multi-search" / "multi-search-config.json")
            self.assertFalse(self.missing.exists())

    def test_legacy_keys_copy_happens_only_inside_resolved_userprofile(self):
        legacy_profile = self.profile / ".search-keys.json"
        legacy_profile.write_text(json.dumps({"tavily": "profile-legacy"}), encoding="utf-8")
        posix_dir = self.posix_home / ".multi-search"
        posix_dir.mkdir()
        (posix_dir / "keys.json").write_text(json.dumps({"brave": "posix-only"}), encoding="utf-8")

        env = _clean_env(USERPROFILE=str(self.profile), HOME=str(self.posix_home))
        with mock.patch.dict(os.environ, env, clear=True):
            target = keys.default_keys_file()
            self.assertEqual(target, self.profile / ".multi-search" / "keys.json")
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"tavily": "profile-legacy"})
            self.assertEqual(keys.load_keys(environ={}), {"tavily": "profile-legacy"})
            self.assertTrue(legacy_profile.exists())

    def test_load_keys_partial_environ_does_not_leak_away_from_process_home(self):
        profile_dir = self.profile / ".multi-search"
        profile_dir.mkdir()
        (profile_dir / "keys.json").write_text(json.dumps({"brave": "profile-brave"}), encoding="utf-8")

        env = _clean_env(USERPROFILE=str(self.profile), HOME=str(self.posix_home))
        with mock.patch.dict(os.environ, env, clear=True):
            loaded = keys.load_keys(environ={"TAVILY_API_KEY": "env-tavily"})
            self.assertEqual(loaded["brave"], "profile-brave")
            self.assertEqual(loaded["tavily"], "env-tavily")

    def test_explicit_path_overrides_stay_authoritative(self):
        explicit_cfg = self.posix_home / "explicit-config.json"
        explicit_cfg.write_text(json.dumps({"timeout": 22}), encoding="utf-8")
        explicit_log = self.posix_home / "custom.jsonl"
        env = _clean_env(
            USERPROFILE=str(self.profile),
            HOME=str(self.posix_home),
            MULTI_SEARCH_CONFIG="~/explicit-config.json",
            MULTI_SEARCH_CONFIG_DB="~/literal-config.sqlite",
            MULTI_SEARCH_STATE_DB="~/literal-state.sqlite",
        )
        with mock.patch.dict(os.environ, env, clear=True):
            # MULTI_SEARCH_CONFIG expands ~ using USERPROFILE > HOME.
            self.assertEqual(config.resolve_config_path_source(), (self.profile / "explicit-config.json", "env"))
            # DB selectors remain literal paths (matching Rust PathBuf).
            self.assertEqual(config.config_db_path(), Path("~/literal-config.sqlite"))
            self.assertEqual(state_store.default_state_path(), Path("~/literal-state.sqlite"))
            # Explicit direct file paths win verbatim.
            self.assertEqual(config.load_config(str(explicit_cfg)), {"timeout": 22})
            # Explicit debug log path with ~ expands via shared contract.
            try:
                self.assertEqual(debug_log.configure("~/run.jsonl"), self.profile / "run.jsonl")
                self.assertEqual(debug_log.configure(str(explicit_log)), explicit_log)
            finally:
                debug_log.disable()


if __name__ == "__main__":
    unittest.main()
