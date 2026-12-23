"""Release-mode config resolution: no compiled-in or site-packages dev fallback."""
import importlib.util
import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from multi_search_mcp import cli
from multi_search_mcp.src import service
from multi_search_mcp.src.state.state_store import StateStore
from multi_search_mcp.src.support import config


REPO_ROOT = Path(__file__).resolve().parents[1]


def _missing_home_config(root: Path) -> Path:
    return root / "home" / ".multi-search" / "multi-search-config.json"


def _create_config_db(path: Path, raw_data: str | None = None, *, user_version: int = 1) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("CREATE TABLE settings(id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL)")
        conn.execute(f"PRAGMA user_version={int(user_version)}")
        if raw_data is not None:
            conn.execute("INSERT INTO settings(id,data) VALUES(1,?)", (raw_data,))


def _load_standalone_config(root: Path, module_name: str):
    site_packages = root / "site-packages"
    module_path = site_packages / "multi_search_mcp" / "src" / "support" / "config.py"
    module_path.parent.mkdir(parents=True, exist_ok=True)
    module_path.write_text(Path(config.__file__).read_text(encoding="utf-8"), encoding="utf-8")
    (site_packages / "multi-search-config.json").write_text('{"type": "decoy-site-packages"}', encoding="utf-8")
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    installed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installed)
    return installed


class SourceCheckoutDetectionTests(unittest.TestCase):
    def test_the_repository_is_detected_as_a_source_checkout(self):
        self.assertTrue(config.IS_SOURCE_CHECKOUT)
        self.assertEqual(config.dev_config_path(), REPO_ROOT / "multi-search-config.json")

    def test_a_site_packages_layout_is_not_a_source_checkout(self):
        with tempfile.TemporaryDirectory() as temp:
            site_packages = Path(temp) / "site-packages"
            # What a wheel installs: the package, but no project manifest next to it.
            (site_packages / "multi_search_mcp" / "src" / "support").mkdir(parents=True)
            (site_packages / "multi_search_mcp" / "cli.py").write_text("", encoding="utf-8")
            self.assertFalse(config._is_source_checkout(site_packages))

    def test_an_installed_module_never_resolves_next_to_site_packages(self):
        with tempfile.TemporaryDirectory() as temp:
            site_packages = Path(temp) / "site-packages"
            module_path = site_packages / "multi_search_mcp" / "src" / "support" / "config.py"
            module_path.parent.mkdir(parents=True)
            module_path.write_text(Path(config.__file__).read_text(encoding="utf-8"), encoding="utf-8")
            # A local attacker can place a config file here; an installed CLI must ignore it.
            (site_packages / "multi-search-config.json").write_text('{"type": "dev"}', encoding="utf-8")

            spec = importlib.util.spec_from_file_location("multi_search_installed_config", module_path)
            installed = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(installed)

            home_config = _missing_home_config(Path(temp))
            with mock.patch.object(installed, "USER_CONFIG_PATH", home_config), \
                 mock.patch.dict(os.environ, {
                     installed.CONFIG_ENV_VAR: "",
                     installed.CONFIG_DB_ENV: str(Path(temp) / "absent-config.sqlite"),
                 }):
                self.assertIsNone(installed.DEV_CONFIG_PATH, "an installed package must not even name a dev path")
                self.assertIsNone(installed.dev_config_path())
                path, source = installed.resolve_config_path_source()
                self.assertEqual((path, source), (home_config, "defaults"))
                self.assertNotIn("site-packages", str(path))
                self.assertEqual(installed.load_config(), {}, "the site-packages config must never be read")

    def test_standalone_loaded_module_keeps_shared_home_priority(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            site_packages = root / "site-packages"
            module_path = site_packages / "multi_search_mcp" / "src" / "support" / "config.py"
            module_path.parent.mkdir(parents=True)
            module_path.write_text(Path(config.__file__).read_text(encoding="utf-8"), encoding="utf-8")
            (site_packages / "multi-search-config.json").write_text('{"type": "dev"}', encoding="utf-8")

            spec = importlib.util.spec_from_file_location("multi_search_installed_config_home", module_path)
            installed = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(installed)

            profile = root / "profile"
            posix_home = root / "posix-home"
            expected = profile / ".multi-search" / "multi-search-config.json"
            with mock.patch.dict(os.environ, {
                "USERPROFILE": str(profile),
                "HOME": str(posix_home),
                installed.CONFIG_ENV_VAR: "",
                installed.CONFIG_DB_ENV: str(root / "absent-config.sqlite"),
            }):
                self.assertEqual(installed.home_from_environment(), profile)
                self.assertEqual(installed.user_config_path(), expected)
                self.assertEqual(installed.resolve_config_path_source(), (expected, "defaults"))
                self.assertNotIn("site-packages", str(installed.resolve_config_path()))

    def test_standalone_loaded_module_reads_sqlite_and_keeps_precedence(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            installed = _load_standalone_config(root, "multi_search_installed_config_sqlite")

            profile = root / "profile"
            posix_home = root / "posix-home"
            profile_db = profile / ".multi-search" / "config.sqlite"
            posix_db = posix_home / ".multi-search" / "config.sqlite"
            empty_db = root / "empty-config.sqlite"
            user_json = profile / ".multi-search" / "multi-search-config.json"
            explicit_json = root / "explicit.json"

            _create_config_db(profile_db, '{"timeout": 7}')
            _create_config_db(posix_db, '{"timeout": 99}')
            _create_config_db(empty_db, None)
            user_json.parent.mkdir(parents=True, exist_ok=True)
            user_json.write_text('{"timeout": 55}', encoding="utf-8")
            explicit_json.write_text('{"timeout": 9}', encoding="utf-8")

            with mock.patch.dict(os.environ, {
                "USERPROFILE": str(profile),
                "HOME": str(posix_home),
                installed.CONFIG_ENV_VAR: "",
                installed.CONFIG_DB_ENV: "",
            }):
                self.assertEqual(installed.resolve_config_path_source(), (profile_db, "sqlite"))
                self.assertEqual(installed.load_config(), {"timeout": 7})

            with mock.patch.dict(os.environ, {
                "USERPROFILE": str(profile),
                "HOME": str(posix_home),
                installed.CONFIG_ENV_VAR: str(explicit_json),
                installed.CONFIG_DB_ENV: "",
            }):
                self.assertEqual(installed.resolve_config_path_source(), (explicit_json, "env"))
                self.assertEqual(installed.load_config(), {"timeout": 9})

            with mock.patch.dict(os.environ, {
                "USERPROFILE": str(profile),
                "HOME": str(posix_home),
                installed.CONFIG_ENV_VAR: "",
                installed.CONFIG_DB_ENV: str(empty_db),
            }):
                self.assertEqual(installed.resolve_config_path_source(), (user_json, "user"))
                self.assertEqual(installed.load_config(), {"timeout": 55})

            missing_user = _missing_home_config(root)
            with mock.patch.object(installed, "USER_CONFIG_PATH", missing_user), \
                 mock.patch.dict(os.environ, {
                     "USERPROFILE": str(profile),
                     "HOME": str(posix_home),
                     installed.CONFIG_ENV_VAR: "",
                     installed.CONFIG_DB_ENV: str(empty_db),
                 }):
                self.assertEqual(installed.resolve_config_path_source(), (missing_user, "defaults"))
                self.assertEqual(installed.load_config(), {})

    def test_standalone_loaded_module_fails_closed_on_corrupt_sqlite(self):
        cases = (
            ("unsupported-version", '{"timeout": 7}', 2),
            ("corrupt-json", "{broken", 1),
        )
        for name, raw_data, version in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                installed = _load_standalone_config(root, f"multi_search_installed_config_corrupt_{version}")
                db = root / "config.sqlite"
                _create_config_db(db, raw_data, user_version=version)
                user_json = root / "profile" / ".multi-search" / "multi-search-config.json"
                user_json.parent.mkdir(parents=True, exist_ok=True)
                user_json.write_text('{"timeout": 55}', encoding="utf-8")

                with mock.patch.dict(os.environ, {
                    "USERPROFILE": str(root / "profile"),
                    "HOME": str(root / "posix-home"),
                    installed.CONFIG_ENV_VAR: "",
                    installed.CONFIG_DB_ENV: str(db),
                }):
                    self.assertEqual(installed.resolve_config_path_source(), (db, "sqlite"))
                    with self.assertRaises(installed.ConfigError):
                        installed.load_config()


class SourceTreeFallbackTests(unittest.TestCase):
    def test_source_checkout_reads_the_dev_file_only_when_the_user_file_is_absent(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            dev = root / "multi-search-config.json"
            dev.write_text('{"type": "dev"}', encoding="utf-8")
            user = _missing_home_config(root)
            with mock.patch.object(config, "IS_SOURCE_CHECKOUT", True), \
                 mock.patch.object(config, "DEV_CONFIG_PATH", dev), \
                 mock.patch.object(config, "USER_CONFIG_PATH", user), \
                 mock.patch.dict(os.environ, {config.CONFIG_ENV_VAR: ""}):
                self.assertEqual(config.resolve_config_path_source(), (dev, "dev_fallback"))
                self.assertEqual(config.load_config(), {"type": "dev"})

                user.parent.mkdir(parents=True)
                user.write_text("{}", encoding="utf-8")
                self.assertEqual(config.resolve_config_path_source(), (user, "user"))

    def test_installed_layout_ignores_a_dev_file_even_when_it_exists(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            dev = root / "multi-search-config.json"
            dev.write_text('{"type": "dev"}', encoding="utf-8")
            user = _missing_home_config(root)
            with mock.patch.object(config, "IS_SOURCE_CHECKOUT", False), \
                 mock.patch.object(config, "DEV_CONFIG_PATH", dev), \
                 mock.patch.object(config, "USER_CONFIG_PATH", user), \
                 mock.patch.dict(os.environ, {config.CONFIG_ENV_VAR: ""}):
                self.assertIsNone(config.dev_config_path())
                self.assertEqual(config.resolve_config_path_source(), (user, "defaults"))
                self.assertEqual(config.load_config(), {})

    def test_environment_variable_still_wins_in_every_mode(self):
        with tempfile.TemporaryDirectory() as temp:
            explicit = Path(temp) / "explicit.json"
            explicit.write_text("{}", encoding="utf-8")
            with mock.patch.object(config, "IS_SOURCE_CHECKOUT", False), \
                 mock.patch.dict(os.environ, {config.CONFIG_ENV_VAR: str(explicit)}):
                self.assertEqual(config.resolve_config_path_source(), (explicit, "env"))


class DoctorConfigPathTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for patcher in (
            mock.patch("multi_search_mcp.src.diagnostics.StateStore", return_value=StateStore(self.root / "state.sqlite")),
            mock.patch("multi_search_mcp.src.state.runtime.load_keys", return_value={}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_doctor_json_reports_the_path_and_source_the_cli_uses(self):
        explicit = self.root / "explicit.json"
        explicit.write_text("{}", encoding="utf-8")
        with mock.patch.dict(os.environ, {config.CONFIG_ENV_VAR: str(explicit)}):
            data = service.doctor_data(include_keys=False)
            self.assertEqual(data["config_path"], str(explicit))
            self.assertEqual(data["config_path_source"], "env")

            stdout, stderr = io.StringIO(), io.StringIO()
            code = cli.main(["doctor", "--no-keys", "--format", "json"], stdout=stdout, stderr=stderr)
            payload = json.loads(stdout.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(payload["config_path"], str(explicit))
        self.assertEqual(payload["config_path_source"], "env")

    def test_doctor_reports_the_user_path_never_site_packages_in_an_installed_layout(self):
        user = _missing_home_config(self.root)
        with mock.patch.object(config, "IS_SOURCE_CHECKOUT", False), \
             mock.patch.object(config, "DEV_CONFIG_PATH", self.root / "site-packages" / "multi-search-config.json"), \
             mock.patch.object(config, "USER_CONFIG_PATH", user), \
             mock.patch.dict(os.environ, {config.CONFIG_ENV_VAR: ""}):
            data = service.doctor_data(include_keys=False)
        self.assertEqual(data["config_path"], str(user))
        self.assertEqual(data["config_path_source"], "defaults")
        self.assertNotIn("site-packages", data["config_path"])


if __name__ == "__main__":
    unittest.main()
