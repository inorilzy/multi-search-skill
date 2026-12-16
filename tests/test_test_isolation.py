import http.server
import io
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
import urllib.response
from contextlib import nullcontext
from pathlib import Path
from unittest import mock

from scripts.test_isolation import (
    KEY_ENV_NAMES,
    NetworkGuard,
    NetworkIsolationError,
    active_guard,
    isolated_test_environment,
    set_current_test,
)


ROOT = Path(__file__).resolve().parents[1]


class TestIsolationTests(unittest.TestCase):
    def test_default_environment_uses_disposable_home_and_synthetic_sources(self):
        context = (
            isolated_test_environment(source_root=ROOT)
            if active_guard() is None else nullcontext()
        )
        with context:
            home = Path.home()
            self.assertEqual(Path(os.environ["USERPROFILE"]), home)
            self.assertEqual(Path(os.environ["HOME"]), home)
            self.assertEqual(os.environ.get("MULTI_SEARCH_CONFIG", ""), "")

            completed = subprocess.run(
                [sys.executable, "-B", "-c", r'''
import json
import os
from pathlib import Path

home = Path.home()
assert home == Path(os.environ["USERPROFILE"])
from multi_search_mcp.src.support import config as config_module
from multi_search_mcp.src.state import state_store
from multi_search_mcp.src.state.keys import load_keys

assert config_module.USER_CONFIG_PATH == home / ".multi-search" / "multi-search-config.json"
assert config_module.USER_CONFIG_PATH.is_file()
assert json.loads(config_module.USER_CONFIG_PATH.read_text(encoding="utf-8")) == {}
from multi_search_mcp.src.state.keys import default_keys_file
keys_path = home / ".multi-search" / "keys.json"
assert default_keys_file() == keys_path
assert keys_path.is_file()
assert json.loads(keys_path.read_text(encoding="utf-8")) == {}
legacy_path = home / ".search-keys.json"
assert legacy_path.is_file()
assert json.loads(legacy_path.read_text(encoding="utf-8")) == {}
assert state_store.DEFAULT_STATE_PATH == home / ".multi-search" / "state.sqlite"
assert set(load_keys()) == set()
print("isolated defaults ok")
'''],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(completed.returncode, 0)
            self.assertIn("isolated defaults ok", completed.stdout or "")

    def test_all_provider_environment_credentials_are_stripped(self):
        from multi_search_mcp.src.state.keys import KEY_ENV_NAMES as PRODUCT_KEY_ENV_NAMES

        self.assertEqual(set(PRODUCT_KEY_ENV_NAMES), set(KEY_ENV_NAMES))
        with mock.patch.dict(os.environ, dict.fromkeys(PRODUCT_KEY_ENV_NAMES, "synthetic-key")):
            with isolated_test_environment(source_root=ROOT):
                self.assertFalse({key for key in PRODUCT_KEY_ENV_NAMES if os.environ.get(key)})

    def test_existing_tests_can_inject_synthetic_credentials(self):
        with isolated_test_environment(source_root=ROOT):
            from multi_search_mcp.src.state.keys import load_keys

            with mock.patch.dict(os.environ, {"EXA_API_KEY": "synthetic-exa"}, clear=False):
                loaded_keys = load_keys()
                self.assertEqual(set(loaded_keys), {"exa"})
                self.assertTrue(loaded_keys["exa"])

    def test_external_opener_is_blocked_before_dns_and_recorded(self):
        with isolated_test_environment(source_root=ROOT) as isolation:
            guard = active_guard()
            self.assertIsNotNone(guard)
            before = guard.violation_count

            with mock.patch("socket.getaddrinfo", side_effect=AssertionError("DNS must not run")) as dns:
                with self.assertRaises(NetworkIsolationError) as error:
                    urllib.request.build_opener().open(
                        "https://outside.invalid/search?api_key=synthetic-secret",
                    )

            self.assertEqual(dns.call_count, 0)
            self.assertEqual(guard.violation_count, before + 1)
            self.assertNotIn("synthetic-secret", str(error.exception))
            with self.assertRaises(NetworkIsolationError):
                isolation.assert_clean()

    def test_external_url_cannot_use_a_loopback_system_proxy(self):
        if not hasattr(urllib.request, "getproxies_registry"):
            self.skipTest("Windows registry proxy handling is unavailable")

        with isolated_test_environment(source_root=ROOT) as isolation:
            with mock.patch.object(
                urllib.request,
                "getproxies_registry",
                return_value={"https": "http://127.0.0.1:3128"},
            ):
                with self.assertRaises(NetworkIsolationError) as error:
                    urllib.request.build_opener().open(
                        "https://outside.invalid/proxy?token=proxy-secret",
                    )

            self.assertNotIn("proxy-secret", str(error.exception))
            with self.assertRaises(NetworkIsolationError):
                isolation.assert_clean()

    def test_direct_external_ip_is_blocked_before_socket_connect(self):
        with isolated_test_environment(source_root=ROOT) as isolation:
            guard = active_guard()
            before = guard.violation_count
            sock = socket.socket()
            try:
                with self.assertRaises(NetworkIsolationError) as error:
                    sock.connect(("203.0.113.10", 443))
            finally:
                sock.close()

            self.assertEqual(guard.violation_count, before + 1)
            self.assertNotIn("203.0.113.10", str(error.exception))
            with self.assertRaises(NetworkIsolationError):
                isolation.assert_clean()

    def test_controlled_loopback_http_remains_allowed(self):
        with isolated_test_environment(source_root=ROOT):
            class Handler(http.server.BaseHTTPRequestHandler):
                def do_GET(self):
                    body = b"controlled-local-response"
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def log_message(self, *_args):
                    pass

            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{server.server_port}/fixture",
                    timeout=3,
                ) as response:
                    self.assertEqual(response.read(), b"controlled-local-response")
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)

    def test_custom_memory_opener_remains_allowed(self):
        with isolated_test_environment(source_root=ROOT):
            class Handler(urllib.request.BaseHandler):
                def memory_open(self, request):
                    headers = {}
                    return urllib.response.addinfourl(
                        io.BytesIO(b"memory-response"), headers, request.full_url, 200,
                    )

            with urllib.request.build_opener(Handler()).open("memory://fixture") as response:
                self.assertEqual(response.read(), b"memory-response")

    def test_curl_cffi_is_blocked_before_native_transport(self):
        try:
            from curl_cffi import requests
        except ImportError:
            self.skipTest("curl_cffi is not installed")

        calls = []

        def fake_request(session, method, url, *args, **kwargs):
            calls.append((method, url))
            return object()

        with mock.patch.object(requests.Session, "request", fake_request):
            with tempfile.TemporaryDirectory() as temp:
                with NetworkGuard(Path(temp) / "violations.log") as guard:
                    with requests.Session(trust_env=False) as session:
                        with self.assertRaises(NetworkIsolationError) as error:
                            session.get("https://203.0.113.1/fixture?token=curl-secret")
                    self.assertEqual(calls, [])
                    with self.assertRaises(NetworkIsolationError):
                        guard.assert_clean()
            self.assertNotIn("curl-secret", str(error.exception))

    def test_child_process_inherits_home_credentials_and_network_guard(self):
        script = r'''
import json
import os
import socket
import urllib.request
from pathlib import Path

from scripts.test_isolation import NetworkIsolationError, active_guard

assert active_guard() is not None, "child test isolation was not activated"
home = Path.home()
assert home == Path(os.environ["USERPROFILE"])
assert os.environ.get("MULTI_SEARCH_CONFIG", "") == ""
from multi_search_mcp.src.support.config import USER_CONFIG_PATH
assert USER_CONFIG_PATH == home / ".multi-search" / "multi-search-config.json"
assert USER_CONFIG_PATH.is_file()
assert json.loads((home / ".multi-search" / "keys.json").read_text(encoding="utf-8")) == {}
assert json.loads((home / ".search-keys.json").read_text(encoding="utf-8")) == {}
from multi_search_mcp.src.state.keys import load_keys
loaded_keys = load_keys()
assert not loaded_keys, "child key names: " + ",".join(sorted(loaded_keys))
try:
    urllib.request.build_opener().open(
        "https://outside.invalid/child?token=child-secret",
    )
except NetworkIsolationError:
    pass
else:
    raise AssertionError("child external HTTP was not blocked")
print("child isolation ok")
'''
        with isolated_test_environment(source_root=ROOT) as isolation:
            completed = subprocess.run(
                [sys.executable, "-B", "-c", script],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(completed.returncode, 0)
            self.assertNotIn("child-secret", (completed.stdout or "") + (completed.stderr or ""))
            with self.assertRaises(NetworkIsolationError):
                isolation.assert_clean()

    def test_caught_child_violation_still_fails_isolated_run(self):
        script = r'''
import urllib.request
from scripts.test_isolation import NetworkIsolationError
try:
    urllib.request.build_opener().open("https://outside.invalid/child?token=child-secret")
except NetworkIsolationError:
    pass
'''
        with isolated_test_environment(source_root=ROOT) as isolation:
            completed = subprocess.run(
                [sys.executable, "-B", "-c", script],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(completed.returncode, 0)
            with self.assertRaises(NetworkIsolationError) as error:
                isolation.assert_clean()
            self.assertNotIn("child-secret", str(error.exception))

    def test_explicit_child_environment_cannot_drop_the_guard_bootstrap(self):
        script = r'''
import urllib.request
from scripts.test_isolation import NetworkIsolationError, active_guard
assert active_guard() is not None, "explicit child environment dropped isolation"
try:
    urllib.request.build_opener().open("https://outside.invalid/child?token=filtered-secret")
except NetworkIsolationError:
    pass
else:
    raise AssertionError("external HTTP was not blocked")
'''
        minimal_env = {
            name: os.environ[name]
            for name in ("PATH", "SYSTEMROOT", "WINDIR")
            if name in os.environ
        }
        minimal_env["PYTHONPATH"] = str(ROOT)
        with isolated_test_environment(source_root=ROOT) as isolation:
            completed = subprocess.run(
                [sys.executable, "-B", "-c", script],
                cwd=ROOT,
                env=minimal_env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(completed.returncode, 0)
            with self.assertRaises(NetworkIsolationError):
                isolation.assert_clean()

    @unittest.skipUnless(
        hasattr(urllib.request, "getproxies_macosx_sysconf"),
        "macOS system proxy API is unavailable",
    )
    def test_macos_system_proxy_is_ignored_by_the_guard(self):
        """Regression: a host proxy must not re-route "external" test traffic."""

        host_proxy = {"https": "http://127.0.0.1:7890", "http": "http://127.0.0.1:7890"}
        with mock.patch.object(
            urllib.request, "getproxies_macosx_sysconf", return_value=host_proxy,
        ):
            with isolated_test_environment(source_root=ROOT) as isolation:
                self.assertEqual(urllib.request.getproxies(), {})
                with self.assertRaises(NetworkIsolationError) as error:
                    urllib.request.build_opener().open(
                        "https://outside.invalid/proxy?token=host-proxy-secret",
                    )
                self.assertNotIn("urllib.proxy", str(error.exception))
                self.assertNotIn("host-proxy-secret", str(error.exception))

                script = r'''
import urllib.request
from scripts.test_isolation import NetworkIsolationError

proxies = urllib.request.getproxies()
assert proxies == {}, proxies
try:
    urllib.request.build_opener().open("https://outside.invalid/child?token=child-proxy-secret")
except NetworkIsolationError as exc:
    assert "urllib.proxy" not in str(exc), str(exc)
else:
    raise AssertionError("child external HTTP was not blocked")
print("macos proxy isolation ok")
'''
                completed = subprocess.run(
                    [sys.executable, "-B", "-c", script],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(completed.returncode, 0, completed.stderr)
                self.assertIn("macos proxy isolation ok", completed.stdout or "")
                self.assertNotIn(
                    "child-proxy-secret", (completed.stdout or "") + (completed.stderr or ""),
                )
                with self.assertRaises(NetworkIsolationError):
                    isolation.assert_clean()

    def test_violation_report_names_the_running_test(self):
        with isolated_test_environment(source_root=ROOT) as isolation:
            set_current_test("tests.test_fixture.Case.test_case")
            try:
                with self.assertRaises(NetworkIsolationError):
                    urllib.request.build_opener().open("https://outside.invalid/id?token=id-secret")
            finally:
                set_current_test("")
            report = isolation.paths.report.read_text(encoding="utf-8")
            self.assertIn("tests.test_fixture.Case.test_case: ", report)
            self.assertIn("socket.", report.splitlines()[0])
            with self.assertRaises(NetworkIsolationError) as error:
                isolation.assert_clean()
            self.assertIn("tests.test_fixture.Case.test_case", str(error.exception))
            self.assertIn("socket.", str(error.exception))
            self.assertNotIn("id-secret", str(error.exception))

    def test_child_process_inherits_the_running_test_id(self):
        script = r'''
import urllib.request
from scripts.test_isolation import NetworkIsolationError

try:
    urllib.request.build_opener().open("https://outside.invalid/child?token=child-id-secret")
except NetworkIsolationError:
    pass
'''
        with isolated_test_environment(source_root=ROOT) as isolation:
            set_current_test("tests.test_fixture.Child.test_spawns")
            try:
                completed = subprocess.run(
                    [sys.executable, "-B", "-c", script],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    check=False,
                )
            finally:
                set_current_test("")
            self.assertEqual(completed.returncode, 0)
            report = isolation.paths.report.read_text(encoding="utf-8")
            self.assertIn("tests.test_fixture.Child.test_spawns: ", report)
            self.assertNotIn("child-id-secret", report)
            with self.assertRaises(NetworkIsolationError) as error:
                isolation.assert_clean()
            self.assertIn("tests.test_fixture.Child.test_spawns", str(error.exception))

    def test_runner_report_attributes_violations_to_the_test(self):
        from scripts.run_tests import _IsolationAwareRunner

        class Probe(unittest.TestCase):
            def test_probe(self):
                with self.assertRaises(NetworkIsolationError):
                    urllib.request.build_opener().open("https://outside.invalid/runner")

        with isolated_test_environment(source_root=ROOT) as isolation:
            suite = unittest.defaultTestLoader.loadTestsFromTestCase(Probe)
            result = _IsolationAwareRunner(verbosity=0, stream=io.StringIO()).run(suite)
            self.assertTrue(result.wasSuccessful(), result.errors + result.failures)
            report = isolation.paths.report.read_text(encoding="utf-8")
            self.assertIn("Probe.test_probe: socket.", report)
            with self.assertRaises(NetworkIsolationError) as error:
                isolation.assert_clean()
            self.assertIn("Probe.test_probe", str(error.exception))


    def test_child_cannot_inherit_an_external_configuration_database(self):
        with isolated_test_environment(source_root=ROOT) as isolation:
            external = str(isolation.root.parent / "must-not-be-read.sqlite")
            completed = subprocess.run(
                [sys.executable, "-c", "import os;print(os.environ['MULTI_SEARCH_CONFIG_DB'])"],
                env=dict(os.environ, MULTI_SEARCH_CONFIG_DB=external),
                capture_output=True, text=True,
            )
            self.assertEqual(completed.returncode, 0)
            self.assertEqual(completed.stdout.strip(), str(isolation.home / ".multi-search" / "config.sqlite"))


if __name__ == "__main__":
    unittest.main()
