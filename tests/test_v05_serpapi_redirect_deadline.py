"""Regression tests for V05: SerpApi redirect resolution deadlines and thread exit."""
import json
import socket
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

from multi_search_mcp.src.search.searchers import serpapi
from multi_search_mcp.src.support import http as support_http
from multi_search_mcp.src.support.concurrency import BoundedDaemonExecutor

OPAQUE_FAST = "https://www.google.com/url?opi=89978449&q=CAESfast&sa=U"
OPAQUE_SLOW = "https://www.google.com/url?opi=89978449&q=CAESslow&sa=U"
PLAIN_REDIRECT = "https://www.google.com/url?q=https://example.org/plain%3Fa%3D1&sa=U"
DIRECT_LINK = "https://example.com/direct"
GOTO_HOP = "https://www.google.com/goto?url=CAEShop"


def _api_response(links):
    result = mock.MagicMock()
    result.__enter__.return_value = result
    result.read.return_value = json.dumps({"organic_results": [
        {"title": str(index), "link": link} for index, link in enumerate(links)
    ]}).encode()
    return result


def _redirect_response(location):
    result = mock.MagicMock()
    result.__enter__.return_value = result
    result.headers = {"Location": location}
    return result


def _live_threads(prefix: str) -> list[threading.Thread]:
    return [
        thread for thread in threading.enumerate()
        if thread.name.startswith(prefix) and thread.is_alive()
    ]


class _LocalHTTPStub:
    """Minimal loopback HTTP server with controllable bounded response behavior."""

    def __init__(self, handler):
        self._handler = handler
        self._stop = threading.Event()
        self._sock = socket.socket()
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(8)
        self.port = self._sock.getsockname()[1]
        self._workers: list[threading.Thread] = []
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_exc):
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(timeout=1.0)
        for worker in self._workers:
            worker.join(timeout=1.0)

    def _serve(self):
        while not self._stop.is_set():
            self._sock.settimeout(0.05)
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            worker = threading.Thread(
                target=self._handle_conn, args=(conn,), daemon=True,
            )
            self._workers.append(worker)
            worker.start()

    def _handle_conn(self, conn):
        try:
            conn.settimeout(1.0)
            conn.recv(4096)
            self._handler(conn, self._stop)
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass


class SerpApiRedirectDeadlineTests(unittest.TestCase):
    def test_stalled_redirect_returns_at_deadline_and_keeps_fast_results(self):
        release = threading.Event()
        prefix = "test-serpapi-v05-fast-and-slow"
        pool = BoundedDaemonExecutor(
            max_workers=2, thread_name_prefix=prefix, max_detached=2,
        )

        def fake_http(req, timeout, **_options):
            url = getattr(req, "full_url", req)
            if url.startswith("https://serpapi.com/"):
                return _api_response([OPAQUE_FAST, OPAQUE_SLOW, PLAIN_REDIRECT, DIRECT_LINK])
            if url == OPAQUE_FAST:
                return _redirect_response("https://example.com/resolved-fast")
            # Simulate a DNS/OS stall that ignores socket timeout (bounded by release/2s).
            release.wait(timeout=2.0)
            return _redirect_response("https://example.com/late")

        try:
            started = time.monotonic()
            with mock.patch.object(serpapi, "_REDIRECT_POOL", pool), \
                    mock.patch.object(serpapi, "urlopen_retry", side_effect=fake_http):
                rows = serpapi.search_serpapi("query", "fixture-key", timeout=0.15)
            elapsed = time.monotonic() - started
        finally:
            release.set()
            pool.shutdown(wait=True, cancel_futures=True)

        self.assertLess(elapsed, 0.5)
        self.assertEqual(
            [row["url"] for row in rows],
            [
                "https://example.com/resolved-fast",
                OPAQUE_SLOW,
                "https://example.org/plain?a=1",
                DIRECT_LINK,
            ],
        )

    def test_blocked_getaddrinfo_does_not_exceed_redirect_deadline(self):
        dns_entered = threading.Event()
        release = threading.Event()
        prefix = "test-serpapi-v05-dns"
        pool = BoundedDaemonExecutor(
            max_workers=1, thread_name_prefix=prefix, max_detached=1,
        )
        dial_targets = []

        def slow_getaddrinfo(host, port, *args, **kwargs):
            if host == "www.google.com":
                dns_entered.set()
                release.wait(timeout=2.0)
            raise socket.gaierror(-2, "mock dns complete")

        def fake_create_connection(
            address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None, **kwargs,
        ):
            dial_targets.append(address)
            host, port = address
            socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            raise AssertionError("mock dns must stop before opening a socket")

        def fake_http(req, timeout, **options):
            url = getattr(req, "full_url", req)
            if url.startswith("https://serpapi.com/"):
                return _api_response([OPAQUE_SLOW])
            return support_http.urlopen_retry(req, timeout=timeout, **options)

        with mock.patch.object(serpapi, "_REDIRECT_POOL", pool), \
                mock.patch.object(socket, "create_connection", side_effect=fake_create_connection), \
                mock.patch.object(socket, "getaddrinfo", side_effect=slow_getaddrinfo), \
                mock.patch.object(serpapi, "urlopen_retry", side_effect=fake_http):
            try:
                started = time.monotonic()
                rows = serpapi.search_serpapi("query", "fixture-key", timeout=0.15)
                elapsed = time.monotonic() - started
                entered = dns_entered.wait(timeout=0.5)
            finally:
                release.set()
                pool.shutdown(wait=True, cancel_futures=True)

        self.assertTrue(entered, "worker did not enter blocked getaddrinfo stub")
        self.assertEqual(dial_targets, [("www.google.com", 443)])
        self.assertLess(elapsed, 0.5)
        self.assertEqual([row["url"] for row in rows], [OPAQUE_SLOW])
        self.assertEqual(pool.detached_count, 0)
        self.assertEqual(_live_threads(prefix), [])

    def test_stalled_redirect_does_not_delay_subprocess_exit_direct_or_via_runner(self):
        scripts = {
            "direct": """
import json, threading, time
from unittest import mock
from multi_search_mcp.src.search.searchers import serpapi

SLOW = "https://www.google.com/url?q=CAESslow"

def fake_http(req, timeout, **_kw):
    url = getattr(req, "full_url", req)
    resp = mock.MagicMock()
    resp.__enter__.return_value = resp
    if url.startswith("https://serpapi.com/"):
        resp.read.return_value = json.dumps({"organic_results": [
            {"title": "slow", "link": SLOW},
        ]}).encode()
        return resp
    threading.Event().wait(3.0)
    resp.headers = {"Location": "https://example.com/late"}
    return resp

t0 = time.monotonic()
with mock.patch.object(serpapi, "urlopen_retry", side_effect=fake_http):
    rows = serpapi.search_serpapi("q", "fixture-key", timeout=0.15)
print(json.dumps({"elapsed": round(time.monotonic() - t0, 4), "urls": [r["url"] for r in rows]}))
""",
            "runner": """
import json, threading, time
from unittest import mock
from multi_search_mcp.src.search.searchers import serpapi
from multi_search_mcp.src.search.search_runner import ProviderSpec, SearchRunner, SearchRunnerConfig

SLOW = "https://www.google.com/url?q=CAESslow"

def fake_http(req, timeout, **_kw):
    url = getattr(req, "full_url", req)
    resp = mock.MagicMock()
    resp.__enter__.return_value = resp
    if url.startswith("https://serpapi.com/"):
        resp.read.return_value = json.dumps({"organic_results": [
            {"title": "slow", "link": SLOW},
        ]}).encode()
        return resp
    threading.Event().wait(3.0)
    resp.headers = {"Location": "https://example.com/late"}
    return resp

def call_serp(query, cfg, ctx, key):
    return serpapi.search_serpapi(query, key, timeout=cfg.timeout, deadline=ctx.deadline)

runner = SearchRunner(
    SearchRunnerConfig("test", {"serpapi": 10}, 0.15, "google_light", {"serpapi": "fixture-key"}),
    {"serpapi": ProviderSpec("serpapi", "serpapi", call_serp, key_name="serpapi")},
    route_resolver=lambda _r: ["serpapi"],
)
t0 = time.monotonic()
with mock.patch.object(serpapi, "urlopen_retry", side_effect=fake_http):
    rows = runner.run("q")
print(json.dumps({"elapsed": round(time.monotonic() - t0, 4), "rows": rows}))
""",
        }
        for mode, script in scripts.items():
            with self.subTest(mode=mode):
                started = time.monotonic()
                completed = subprocess.run(
                    [sys.executable, "-B", "-c", script],
                    capture_output=True,
                    text=True,
                    timeout=1.5,
                    check=False,
                )
                proc_elapsed = time.monotonic() - started
                self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
                self.assertLess(proc_elapsed, 1.2)
                payload = json.loads(completed.stdout.strip())
                self.assertLess(payload["elapsed"], 0.6)
                if mode == "direct":
                    self.assertEqual(payload["urls"], ["https://www.google.com/url?q=CAESslow"])

    def test_repeated_stalled_redirects_keep_threads_bounded_and_recover(self):
        release = threading.Event()
        prefix = "test-serpapi-v05-bound"
        pool = BoundedDaemonExecutor(
            max_workers=2, thread_name_prefix=prefix, max_detached=2,
        )

        def stalled_http(req, timeout, **_kw):
            release.wait(timeout=2.0)
            return _redirect_response("https://example.com/late")

        try:
            with mock.patch.object(serpapi, "_REDIRECT_POOL", pool), \
                    mock.patch.object(serpapi, "urlopen_retry", side_effect=stalled_http):
                for _ in range(4):
                    rows = [{"url": OPAQUE_SLOW}]
                    started = time.monotonic()
                    serpapi._resolve_links(rows, time.monotonic() + 0.05)
                    self.assertLess(time.monotonic() - started, 0.4)
                    self.assertEqual(rows[0]["url"], OPAQUE_SLOW)
                    self.assertLessEqual(len(_live_threads(prefix)), 4)

                # Plain destinations still resolve without waiting for a worker slot.
                plain_rows = [{"url": PLAIN_REDIRECT}]
                started = time.monotonic()
                serpapi._resolve_links(plain_rows, time.monotonic() - 1.0)
                self.assertLess(time.monotonic() - started, 0.2)
                self.assertEqual(plain_rows[0]["url"], "https://example.org/plain?a=1")

            # After the stall ends, the pool recovers for subsequent redirects.
            release.set()
            pool._tasks.join()
            self.assertEqual(pool.detached_count, 0)
            fresh_rows = [{"url": OPAQUE_FAST}]
            with mock.patch.object(serpapi, "_REDIRECT_POOL", pool), \
                    mock.patch.object(
                        serpapi, "urlopen_retry",
                        return_value=_redirect_response("https://example.com/fresh"),
                    ):
                serpapi._resolve_links(fresh_rows, time.monotonic() + 1.0)
            self.assertEqual(fresh_rows[0]["url"], "https://example.com/fresh")
        finally:
            release.set()
            pool.shutdown(wait=True, cancel_futures=True)

    def test_real_loopback_http_stub_bounds_delayed_headers_and_body(self):
        def fast_302(conn, _stop):
            conn.sendall(b"HTTP/1.1 302 Found\r\nLocation: https://example.com/ok\r\n\r\n")

        def slow_302(conn, stop):
            if not stop.wait(0.8):
                conn.sendall(b"HTTP/1.1 302 Found\r\nLocation: https://example.com/slow\r\n\r\n")

        def trickle_headers(conn, stop):
            conn.sendall(b"HTTP/1.1 302 Found\r\n")
            for idx in range(5):
                if stop.wait(0.15):
                    return
                conn.sendall(f"X-Pad-{idx}: v\r\n".encode())
            conn.sendall(b"Location: https://example.com/trickle-hdr\r\n\r\n")

        def trickle_body(conn, stop):
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 500\r\n\r\n")
            for _ in range(5):
                if stop.wait(0.15):
                    return
                conn.sendall(b"x" * 100)

        cases = [
            ("fast_302", fast_302, "https://example.com/ok"),
            ("slow_302", slow_302, None),
            ("trickle_headers", trickle_headers, None),
            ("trickle_body", trickle_body, None),
        ]
        for name, handler, expected in cases:
            with self.subTest(case=name), _LocalHTTPStub(handler) as stub:
                redirect_url = f"http://127.0.0.1:{stub.port}/url?q=CAESstub"

                def fake_http(req, timeout, **options):
                    url = getattr(req, "full_url", req)
                    if url.startswith("https://serpapi.com/"):
                        return _api_response([redirect_url])
                    return support_http.urlopen_retry(req, timeout=timeout, **options)

                started = time.monotonic()
                with mock.patch.object(serpapi, "_GOOGLE_REDIRECT_HOSTS", {"127.0.0.1"}), \
                        mock.patch.object(support_http, "check_host_is_not_local", return_value=None), \
                        mock.patch.object(serpapi, "urlopen_retry", side_effect=fake_http):
                    rows = serpapi.search_serpapi("query", "fixture-key", timeout=0.2)
                elapsed = time.monotonic() - started
                self.assertLess(elapsed, 0.5)
                self.assertEqual(rows[0]["url"], expected or redirect_url)

    def test_meta_refresh_skips_wait_past_deadline(self):
        page = mock.MagicMock()
        page.__enter__.return_value = page
        page.headers = {}
        page.read.return_value = (
            b'<html><head><meta content="5;url=/goto?url=CAEShop" http-equiv="refresh"></head></html>'
        )
        calls = []

        def fake_http(req, timeout, **_kw):
            url = getattr(req, "full_url", req)
            if url.startswith("https://serpapi.com/"):
                return _api_response([OPAQUE_SLOW])
            calls.append(url)
            return page

        with mock.patch.object(serpapi, "urlopen_retry", side_effect=fake_http), \
                mock.patch.object(serpapi.time, "sleep") as sleep:
            started = time.monotonic()
            rows = serpapi.search_serpapi("query", "fixture-key", timeout=0.3)
            elapsed = time.monotonic() - started

        self.assertLess(elapsed, 0.3)
        self.assertEqual(rows[0]["url"], OPAQUE_SLOW)
        self.assertEqual(calls, [OPAQUE_SLOW])
        sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
