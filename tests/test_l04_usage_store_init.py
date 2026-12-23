"""L04 regression tests: concurrent first init, crash recovery, and version guards."""
from __future__ import annotations

import logging
import multiprocessing
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from multi_search_mcp.src.plugins import usage_store
from multi_search_mcp.src.plugins.base import BalanceReport
from multi_search_mcp.src.state.key_state import key_fingerprint

NOW = datetime(2026, 11, 12, 12, tzinfo=timezone.utc)
LOGGER = "multi_search_mcp.src.plugins.usage_store"


class _DropCounter(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.count = 0

    def emit(self, record: logging.LogRecord) -> None:
        if "failed to write usage data" in record.getMessage():
            self.count += 1


def _concurrent_writer(barrier, db_path: str, index: int, iterations: int, queue) -> None:
    handler = _DropCounter()
    log = logging.getLogger(LOGGER)
    previous_level = log.level
    log.setLevel(logging.DEBUG)
    log.addHandler(handler)
    try:
        barrier.wait(timeout=15)
        for step in range(iterations):
            usage_store.record_call(
                "tavily", "search", failed=(step % 2 == 0), path=db_path, now=NOW,
            )
            usage_store.append_balance(
                BalanceReport(
                    provider="tavily", status="ok", scope="key", unit="credits",
                    remaining=100 - step, limit=100, used=step,
                    key_fingerprint=key_fingerprint("fixture-key"),
                    fetched_at=(NOW - timedelta(seconds=index * 100 + step)).isoformat(),
                ),
                path=db_path, now=NOW,
            )
        queue.put(("writer", handler.count))
    finally:
        log.removeHandler(handler)
        log.setLevel(previous_level)


def _concurrent_reader(barrier, db_path: str, iterations: int, queue) -> None:
    errors = 0
    barrier.wait(timeout=15)
    for _ in range(iterations):
        snapshot = usage_store.read_usage(path=db_path, now=NOW)
        if snapshot.usage_error is not None:
            errors += 1
    queue.put(("reader", errors))


class UsageStoreL04Tests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="usage-store-l04-")
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.path = self.home / "usage.sqlite"

    def test_concurrent_first_initialization_preserves_all_counts_and_has_no_read_errors(self) -> None:
        context = multiprocessing.get_context("spawn")
        writers, readers, iterations = 6, 2, 5
        barrier = context.Barrier(writers + readers)
        queue = context.Queue()
        processes = [
            context.Process(
                target=_concurrent_writer,
                args=(barrier, str(self.path), idx, iterations, queue),
            )
            for idx in range(writers)
        ]
        processes += [
            context.Process(
                target=_concurrent_reader,
                args=(barrier, str(self.path), iterations * 3, queue),
            )
            for _ in range(readers)
        ]
        try:
            for process in processes:
                process.start()
            for process in processes:
                process.join(timeout=20)
                self.assertEqual(process.exitcode, 0)
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=5)
        dropped = 0
        read_errors = 0
        for _ in processes:
            kind, value = queue.get(timeout=5)
            if kind == "writer":
                dropped += value
            else:
                read_errors += value
        self.assertEqual(dropped, 0)
        self.assertEqual(read_errors, 0)
        snapshot = usage_store.read_usage(path=self.path, now=NOW)
        self.assertIsNone(snapshot.usage_error)
        self.assertEqual(len(snapshot.history), writers * iterations)
        self.assertEqual(len(snapshot.daily), 1)
        row = snapshot.daily[0]
        self.assertEqual(row["calls"], writers * iterations)
        self.assertEqual(row["failures"], writers * ((iterations + 1) // 2))
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            self.assertEqual(
                conn.execute("PRAGMA user_version").fetchone()[0],
                usage_store.USAGE_SCHEMA_VERSION,
            )
        leftovers = [p for p in self.home.iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_interrupted_initialization_before_publish_recovers_on_next_write(self) -> None:
        with mock.patch.object(usage_store, "_publish_database", side_effect=RuntimeError("interrupted")):
            with self.assertLogs(LOGGER, level="DEBUG") as logs:
                usage_store.record_call("tavily", "search", path=self.path, now=NOW)
            self.assertEqual(logs.output, [f"DEBUG:{LOGGER}:failed to write usage data"])
        self.assertFalse(self.path.exists())
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertEqual(
            usage_store.read_usage(path=self.path, now=NOW),
            usage_store.UsageSnapshot(),
        )

        # Next write initializes cleanly without leaving a broken file.
        usage_store.record_call("tavily", "search", failed=True, path=self.path, now=NOW)
        snapshot = usage_store.read_usage(path=self.path, now=NOW)
        self.assertIsNone(snapshot.usage_error)
        self.assertEqual(snapshot.daily[0]["calls"], 1)
        self.assertEqual(snapshot.daily[0]["failures"], 1)
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(
                conn.execute("PRAGMA user_version").fetchone()[0],
                usage_store.USAGE_SCHEMA_VERSION,
            )

    def test_interrupted_schema_setup_cleans_temp_files_and_does_not_block_reads(self) -> None:
        real_connect = sqlite3.connect

        def failing_connect(*args, **kwargs):
            conn = real_connect(*args, **kwargs)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.close()
            raise RuntimeError("crash during schema setup")

        with mock.patch.object(usage_store.sqlite3, "connect", side_effect=failing_connect):
            with self.assertLogs(LOGGER, level="DEBUG"):
                usage_store.record_call("tavily", "search", path=self.path, now=NOW)
        self.assertFalse(self.path.exists())
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertEqual(usage_store.read_usage(path=self.path, now=NOW).usage_error, None)

        usage_store.record_call("exa", "search", path=self.path, now=NOW)
        snapshot = usage_store.read_usage(path=self.path, now=NOW)
        self.assertIsNone(snapshot.usage_error)
        self.assertEqual(snapshot.daily[0]["provider"], "exa")
        self.assertEqual(snapshot.daily[0]["calls"], 1)

    def test_higher_and_negative_user_version_databases_are_protected(self) -> None:
        for bad_version in (usage_store.USAGE_SCHEMA_VERSION + 1, 99, -1):
            with self.subTest(version=bad_version):
                db = self.home / f"version_{bad_version}.sqlite"
                usage_store.record_call("tavily", "search", path=db, now=NOW)
                with closing(sqlite3.connect(db)) as conn, conn:
                    conn.execute(f"PRAGMA user_version = {bad_version}")
                before_bytes = db.read_bytes()
                before_mtime = db.stat().st_mtime_ns
                self.assertEqual(
                    usage_store.read_usage(path=db, now=NOW),
                    usage_store.UsageSnapshot(usage_error="unreadable"),
                )
                with self.assertLogs(LOGGER, level="DEBUG"):
                    usage_store.record_call("exa", "search", path=db, now=NOW)
                    usage_store.append_balance(
                        BalanceReport(provider="exa", status="ok", fetched_at=NOW.isoformat()),
                        path=db, now=NOW,
                    )
                self.assertEqual(db.read_bytes(), before_bytes)
                self.assertEqual(db.stat().st_mtime_ns, before_mtime)
                self.assertEqual(
                    [p for p in self.home.iterdir() if p.name.startswith(f".{db.name}.")],
                    [],
                )

    def test_legacy_user_version_zero_database_is_readable_and_writable(self) -> None:
        usage_store.record_call("tavily", "search", path=self.path, now=NOW)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("PRAGMA user_version = 0")
        before_bytes = self.path.read_bytes()
        snapshot = usage_store.read_usage(path=self.path, now=NOW)
        self.assertIsNone(snapshot.usage_error)
        self.assertEqual(snapshot.daily[0]["calls"], 1)
        self.assertEqual(self.path.read_bytes(), before_bytes)

        usage_store.record_call("tavily", "search", failed=True, path=self.path, now=NOW)
        after = usage_store.read_usage(path=self.path, now=NOW)
        self.assertIsNone(after.usage_error)
        self.assertEqual((after.daily[0]["calls"], after.daily[0]["failures"]), (2, 1))
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(
                conn.execute("PRAGMA user_version").fetchone()[0],
                usage_store.USAGE_SCHEMA_VERSION,
            )

    def test_version_bump_between_check_and_write_lock_aborts_write(self) -> None:
        usage_store.record_call("tavily", "search", path=self.path, now=NOW)
        real_check_database = usage_store._check_database

        def bumping_check(conn: sqlite3.Connection) -> int:
            version = real_check_database(conn)
            with closing(sqlite3.connect(self.path)) as other, other:
                other.execute(f"PRAGMA user_version = {usage_store.USAGE_SCHEMA_VERSION + 1}")
            return version

        with mock.patch.object(usage_store, "_check_database", side_effect=bumping_check):
            with self.assertLogs(LOGGER, level="DEBUG"):
                usage_store.record_call("exa", "search", path=self.path, now=NOW)
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(
                conn.execute("PRAGMA user_version").fetchone()[0],
                usage_store.USAGE_SCHEMA_VERSION + 1,
            )
            self.assertEqual(
                conn.execute("SELECT SUM(calls) FROM call_daily").fetchone()[0],
                1,
            )

    def test_mid_init_peer_sees_missing_not_corrupt_and_recovers_after_stale_tmp(self) -> None:
        # Simulate a leftover temp file from a hard-killed initializer.
        stale = self.home / f".{self.path.name}.stale.tmp"
        stale.write_bytes(b"partial init")
        publish = usage_store._publish_database

        def observing_link(src, dst):
            # Before publish, concurrent reader sees empty clean snapshot, never unreadable.
            self.assertEqual(
                usage_store.read_usage(path=self.path, now=NOW),
                usage_store.UsageSnapshot(),
            )
            return publish(src, dst)

        with mock.patch.object(usage_store, "_publish_database", side_effect=observing_link):
            usage_store.record_call("tavily", "search", path=self.path, now=NOW)
        snapshot = usage_store.read_usage(path=self.path, now=NOW)
        self.assertIsNone(snapshot.usage_error)
        self.assertEqual(snapshot.daily[0]["calls"], 1)
        self.assertTrue(stale.exists())  # unrelated leftover is not blindly deleted

    def test_corrupt_file_appearing_during_init_is_never_overwritten(self) -> None:
        corrupt = b"corrupt database payload"
        publish = usage_store._publish_database

        def racing_corrupt_link(src, dst):
            Path(dst).write_bytes(corrupt)
            return publish(src, dst)

        with mock.patch.object(usage_store, "_publish_database", side_effect=racing_corrupt_link):
            with self.assertLogs(LOGGER, level="DEBUG"):
                usage_store.record_call("tavily", "search", path=self.path, now=NOW)
        self.assertEqual(self.path.read_bytes(), corrupt)
        self.assertEqual(list(self.home.iterdir()), [self.path])

    def test_unsupported_publication_fails_gracefully_without_creating_target(self) -> None:
        with mock.patch.object(usage_store, "_publish_database", side_effect=OSError("not supported")):
            with self.assertLogs(LOGGER, level="DEBUG") as logs:
                usage_store.record_call("tavily", "search", path=self.path, now=NOW)
            self.assertEqual(logs.output, [f"DEBUG:{LOGGER}:failed to write usage data"])
        self.assertFalse(self.path.exists())
        self.assertEqual(list(self.home.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
