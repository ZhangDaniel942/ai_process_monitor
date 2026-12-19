"""Tests for lifecycle persistence, idle tracking and self-profile storage."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import ai_monitor.tracker as tracker_module
from ai_monitor.self_profile import SelfProfiler
from ai_monitor.tracker import LifecycleTracker


def make_row(
    pid: int,
    *,
    ppid: int = 1,
    name: str = "node",
    command: str = "node /usr/local/bin/opencode",
    category: str = "OpenCode",
    ai_related: bool = True,
    root_pid: int | None = None,
    started: str = "2026-01-01T00:00:00",
    cpu: float = 0.1,
    total_cpu: float | None = 0.0,
    total_memory_mb: float = 0.0,
):
    return SimpleNamespace(
        pid=pid,
        ppid=ppid,
        name=name,
        command=command,
        category=category,
        ai_related=ai_related,
        root_pid=pid if root_pid is None else root_pid,
        started=started,
        cpu=cpu,
        total_cpu=cpu if total_cpu is None else total_cpu,
        total_memory_mb=total_memory_mb,
        idle_seconds=None,
    )


class FakeProfiler:
    def __init__(self) -> None:
        self.sqlite_calls: list[tuple[int, float]] = []

    def record_sqlite(self, writes: int, duration_ms: float) -> None:
        self.sqlite_calls.append((int(writes), float(duration_ms)))


class TrackerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "history.sqlite3"
        self.enterContext(
            mock.patch.object(tracker_module, "DB_PATH", self.db_path)
        )
        self.profiler = FakeProfiler()
        self.enterContext(
            mock.patch.object(
                tracker_module, "get_profiler", return_value=self.profiler
            )
        )
        self.trackers: list[LifecycleTracker] = []

    def tearDown(self) -> None:
        for tracker in self.trackers:
            try:
                tracker.close()
            except sqlite3.Error:
                pass

    def new_tracker(self) -> LifecycleTracker:
        tracker = LifecycleTracker()
        self.trackers.append(tracker)
        return tracker

    @staticmethod
    def _scalar(db, sql: str, params=()):
        row = db.execute(sql, params).fetchone()
        return None if row is None else row[0]

    def test_update_records_lifecycle_and_skips_noop_writes(self) -> None:
        tracker = self.new_tracker()
        started = datetime.now().isoformat(timespec="seconds")
        root = make_row(
            100, root_pid=100, started=started, cpu=0.1,
            total_cpu=0.6, total_memory_mb=120.0,
        )
        child = make_row(
            101, ppid=100, root_pid=100, started=started, cpu=0.2,
            total_cpu=0.0, total_memory_mb=0.0,
        )
        rows = [root, child]
        tracker.update(rows)

        events = [
            (row[0], row[1])
            for row in tracker.db.execute(
                "SELECT pid, event FROM process_events ORDER BY id"
            )
        ]
        self.assertEqual(events, [(100, "START"), (101, "START")])
        session = tracker.db.execute(
            "SELECT * FROM agent_sessions"
        ).fetchone()
        self.assertEqual(session["root_pid"], 100)
        self.assertEqual(session["root_started"], started)
        self.assertEqual(session["tool"], "OpenCode")
        self.assertEqual(session["peak_process_count"], 2)
        self.assertAlmostEqual(session["peak_cpu"], 0.6)
        self.assertAlmostEqual(session["peak_memory_mb"], 120.0)
        self.assertIsNone(session["ended_at"])
        self.assertEqual(
            self._scalar(tracker.db, "SELECT COUNT(*) FROM process_idle"), 2
        )
        self.assertTrue(self.profiler.sqlite_calls)

        # Identical scan with idle processes: no events, no session updates
        # and no idle upserts, so no SQLite writes/commit occur at all.
        self.profiler.sqlite_calls.clear()
        tracker.update(rows)
        self.assertEqual(self.profiler.sqlite_calls, [])
        self.assertEqual(tracker._db_write_count, 0)

        # Resource changes update the open session in place (peak preserved).
        root.total_cpu = 1.2
        root.total_memory_mb = 150.0
        child.cpu = 0.4
        tracker.update(rows)
        session = tracker.db.execute(
            "SELECT * FROM agent_sessions"
        ).fetchone()
        self.assertAlmostEqual(session["peak_cpu"], 1.2)
        self.assertAlmostEqual(session["last_cpu"], 1.2)
        self.assertAlmostEqual(session["peak_memory_mb"], 150.0)
        self.assertAlmostEqual(session["last_memory_mb"], 150.0)
        self.assertEqual(session["peak_process_count"], 2)

        # A newly appearing descendant adds an event, updates the process
        # count peak and contributes its CPU/memory to the root totals.
        grandchild = make_row(
            102, ppid=101, root_pid=100, started=started, cpu=0.2,
            total_cpu=0.0, total_memory_mb=0.0,
        )
        root.total_cpu = 1.4
        rows.append(grandchild)
        tracker.update(rows)
        starts = tracker.db.execute(
            "SELECT pid FROM process_events WHERE event='START' ORDER BY id"
        ).fetchall()
        self.assertEqual([r[0] for r in starts], [100, 101, 102])
        session = tracker.db.execute("SELECT * FROM agent_sessions").fetchone()
        self.assertEqual(session["peak_process_count"], 3)
        self.assertAlmostEqual(session["peak_cpu"], 1.4)

        # Disappearance writes STOP events, ends the session and cleans idle
        # state for every vanished AI process.
        tracker.update([])
        stops = tracker.db.execute(
            "SELECT pid, duration_seconds FROM process_events "
            "WHERE event='STOP' ORDER BY pid"
        ).fetchall()
        self.assertEqual([r[0] for r in stops], [100, 101, 102])
        for stop in stops:
            self.assertIsNotNone(stop[1])
            self.assertGreaterEqual(stop[1], 0.0)
        session = tracker.db.execute("SELECT * FROM agent_sessions").fetchone()
        self.assertIsNotNone(session["ended_at"])
        self.assertIsNotNone(session["duration_seconds"])
        self.assertIn("退出", session["end_reason"])
        self.assertEqual(
            self._scalar(tracker.db, "SELECT COUNT(*) FROM process_idle"), 0
        )
        counts = tracker.get_session_counts()
        self.assertEqual((counts["total"], counts["active"], counts["ended"]), (1, 0, 1))

    def test_nested_roots_and_pid_reuse_are_tracked_separately(self) -> None:
        tracker = self.new_tracker()
        first_started = "2026-02-01T10:00:00"
        second_started = "2026-02-01T10:05:00"
        outer_root = make_row(
            200, root_pid=200, category="OpenCode", started=first_started,
            total_cpu=1.0, total_memory_mb=80.0,
        )
        outer_child = make_row(
            201, ppid=200, root_pid=200, category="OpenCode",
            started=first_started, cpu=0.2,
        )
        nested_root = make_row(
            202, ppid=200, name="node", category="Gemini", root_pid=202,
            started=first_started, cpu=0.3, total_cpu=0.9,
            total_memory_mb=60.0,
        )
        nested_child = make_row(
            203, ppid=202, name="python", category="Gemini", root_pid=202,
            started=first_started, cpu=0.1,
        )
        tracker.update([outer_root, outer_child, nested_root, nested_child])
        sessions = tracker.get_sessions()
        self.assertEqual(len(sessions), 2)
        by_pid = {row["root_pid"]: row for row in sessions}
        self.assertEqual(by_pid[200]["peak_process_count"], 2)
        self.assertEqual(by_pid[202]["peak_process_count"], 2)
        self.assertEqual(by_pid[202]["tool"], "Gemini")

        # The outer root exits; the nested root remains an independent session.
        tracker.update([nested_root, nested_child])
        counts = tracker.get_session_counts()
        self.assertEqual((counts["active"], counts["ended"]), (1, 1))
        ended = [
            row for row in tracker.get_sessions(status="已结束")
        ]
        self.assertEqual([row["root_pid"] for row in ended], [200])

        # PID 200 is reused by a new process identity (different start time):
        # it must open a new session instead of reviving the ended one.
        reused = make_row(
            200, root_pid=200, category="OpenCode", started=second_started,
            total_cpu=0.5, total_memory_mb=40.0,
        )
        tracker.update([reused, nested_root, nested_child])
        rows = tracker.get_sessions()
        self.assertEqual(len(rows), 3)
        identities = {(row["root_pid"], row["root_started"]) for row in rows}
        self.assertEqual(
            identities,
            {
                (200, first_started),
                (200, second_started),
                (202, first_started),
            },
        )
        counts = tracker.get_session_counts()
        self.assertEqual((counts["total"], counts["active"], counts["ended"]), (3, 2, 1))

    def test_restart_recovers_open_sessions_and_resumes_peaks(self) -> None:
        tracker = self.new_tracker()
        started = "2026-03-01T12:00:00"
        root = make_row(
            300, root_pid=300, started=started, category="Codex",
            cpu=0.1, total_cpu=0.6, total_memory_mb=100.0,
        )
        child = make_row(
            301, ppid=300, root_pid=300, started=started, category="Codex",
            cpu=0.1,
        )
        tracker.update([root, child])
        tracker.close()

        restored = self.new_tracker()
        root2 = make_row(
            300, root_pid=300, started=started, category="Codex",
            cpu=0.2, total_cpu=2.5, total_memory_mb=180.0,
        )
        child2 = make_row(
            301, ppid=300, root_pid=300, started=started, category="Codex",
            cpu=0.2,
        )
        restored.update([root2, child2])
        rows = restored.get_sessions()
        self.assertEqual(len(rows), 1)
        session = rows[0]
        self.assertEqual(session["started_at"], started)
        self.assertIsNone(session["ended_at"])
        self.assertAlmostEqual(session["peak_cpu"], 2.5)
        self.assertAlmostEqual(session["last_cpu"], 2.5)
        self.assertAlmostEqual(session["peak_memory_mb"], 180.0)
        self.assertEqual(session["peak_process_count"], 2)

        restored.update([])
        ended = restored.get_sessions(status="已结束")
        self.assertEqual(len(ended), 1)
        self.assertEqual(ended[0]["started_at"], started)
        self.assertIsNotNone(ended[0]["ended_at"])

    def test_idle_state_is_cached_between_scans_and_survives_restart(self) -> None:
        tracker = self.new_tracker()
        started = "2026-04-01T00:00:00"
        active = make_row(400, root_pid=400, started=started, cpu=1.0)
        with mock.patch.object(tracker_module.time, "time", return_value=1000.0):
            tracker.update_idle([active])
        self.assertEqual(active.idle_seconds, 0.0)
        self.profiler.sqlite_calls.clear()
        # Active process updates its last-active timestamp, so an upsert is
        # required while the timestamp changes.
        with mock.patch.object(tracker_module.time, "time", return_value=1010.0):
            tracker.update_idle([active])
        self.assertTrue(self.profiler.sqlite_calls)
        tracker.close()

        restored = self.new_tracker()
        idle = make_row(400, root_pid=400, started=started, cpu=0.1)
        self.profiler.sqlite_calls.clear()
        with mock.patch.object(tracker_module.time, "time", return_value=1070.0):
            restored.update_idle([idle])
        self.assertAlmostEqual(idle.idle_seconds, 60.0)
        # Already-persisted idle state with unchanged last_active_at is not
        # rewritten.
        self.assertEqual(self.profiler.sqlite_calls, [])
        row = restored.db.execute(
            "SELECT last_active_at, last_seen_at FROM process_idle "
            "WHERE pid=400 AND started=?",
            (started,),
        ).fetchone()
        self.assertAlmostEqual(row["last_active_at"], 1010.0)
        self.assertAlmostEqual(row["last_seen_at"], 1010.0)

        # Process disappears -> stale row deleted.
        restored.update_idle([])
        self.assertEqual(
            self._scalar(restored.db, "SELECT COUNT(*) FROM process_idle"), 0
        )

        # Same PID with a different start time is a distinct idle identity and
        # starts with no idle time when inactive.
        reused = make_row(400, root_pid=400, started="2026-04-02T00:00:00", cpu=0.1)
        with mock.patch.object(tracker_module.time, "time", return_value=2000.0):
            restored.update_idle([reused])
        self.assertEqual(reused.idle_seconds, 0.0)
        self.assertEqual(
            self._scalar(restored.db, "SELECT COUNT(*) FROM process_idle"), 1
        )

    def test_sample_resources_groups_roots_throttles_pruning_and_interval(self) -> None:
        tracker = self.new_tracker()
        old_time = (datetime.now() - timedelta(days=8)).isoformat(timespec="seconds")
        tracker.db.execute(
            "INSERT INTO resource_samples"
            "(observed_at,root_pid,root_started,tool,cpu,memory_mb,process_count) "
            "VALUES(?,?,?,?,?,?,?)",
            (old_time, 999, "old", "OldTool", 1.0, 2.0, 1),
        )
        tracker.db.commit()

        root = make_row(
            500, root_pid=500, category="OpenCode", started="s1",
            cpu=0.1, total_cpu=1.5, total_memory_mb=90.0,
        )
        child = make_row(501, ppid=500, root_pid=500, started="s1", cpu=0.1)
        nested = make_row(
            502, root_pid=502, category="Gemini", started="s2",
            cpu=0.2, total_cpu=0.8, total_memory_mb=30.0,
        )
        nested_child = make_row(
            503, ppid=502, root_pid=502, started="s2", category="Gemini", cpu=0.2
        )
        rows = [root, child, nested, nested_child]
        self.profiler.sqlite_calls.clear()
        tracker.sample_resources(rows, interval_seconds=0)
        # First sample both inserts new rows and prunes old rows (>7 days).
        self.assertEqual(len(self.profiler.sqlite_calls), 1)
        self.assertEqual(self.profiler.sqlite_calls[0][0], 2)

        history = tracker.get_resource_history(hours=1)
        # Both roots share the same sample timestamp and are aggregated into
        # one chart point.
        self.assertEqual(len(history), 1)
        self.assertAlmostEqual(history[0][1], 1.5 + 0.8)
        self.assertAlmostEqual(history[0][2], 90.0 + 30.0)
        samples = tracker.db.execute(
            "SELECT root_pid, tool, cpu, memory_mb, process_count "
            "FROM resource_samples ORDER BY root_pid"
        ).fetchall()
        self.assertEqual(
            [(r[0], r[1], r[4]) for r in samples],
            [(500, "OpenCode", 2), (502, "Gemini", 2)],
        )
        self.assertEqual(
            self._scalar(
                tracker.db,
                "SELECT COUNT(*) FROM resource_samples WHERE root_pid=999",
            ),
            0,
        )

        # Second sample within the prune interval only inserts rows.
        self.profiler.sqlite_calls.clear()
        tracker.last_sample_at = None
        tracker.sample_resources(rows, interval_seconds=0)
        self.assertEqual(len(self.profiler.sqlite_calls), 1)
        self.assertEqual(self.profiler.sqlite_calls[0][0], 1)

        # Normal 15 second interval suppresses the immediate duplicate scan.
        self.profiler.sqlite_calls.clear()
        tracker.sample_resources(rows, interval_seconds=15)
        self.assertEqual(self.profiler.sqlite_calls, [])
        self.assertEqual(
            self._scalar(tracker.db, "SELECT COUNT(*) FROM resource_samples"), 4
        )

    def test_legacy_database_is_migrated_without_losing_history(self) -> None:
        now = datetime.now()
        historical_time = (now - timedelta(minutes=30)).isoformat(timespec="seconds")
        conn = sqlite3.connect(self.db_path)
        conn.execute("""
            CREATE TABLE process_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                pid INTEGER NOT NULL, name TEXT NOT NULL, command TEXT,
                event TEXT NOT NULL, observed_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE resource_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                observed_at TEXT NOT NULL,
                root_pid INTEGER NOT NULL,
                root_started TEXT NOT NULL,
                tool TEXT NOT NULL,
                cpu REAL NOT NULL,
                memory_mb REAL NOT NULL,
                process_count INTEGER NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE agent_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                root_pid INTEGER NOT NULL,
                root_started TEXT NOT NULL,
                tool TEXT NOT NULL,
                process_name TEXT NOT NULL,
                started_at TEXT NOT NULL,
                ended_at TEXT,
                duration_seconds REAL,
                peak_cpu REAL NOT NULL DEFAULT 0,
                peak_memory_mb REAL NOT NULL DEFAULT 0,
                last_cpu REAL NOT NULL DEFAULT 0,
                last_memory_mb REAL NOT NULL DEFAULT 0,
                peak_process_count INTEGER NOT NULL DEFAULT 1,
                end_reason TEXT,
                UNIQUE(root_pid, root_started)
            )
        """)
        conn.execute(
            "INSERT INTO process_events(pid,name,command,event,observed_at) "
            "VALUES(7,'node','node old','START','2026-01-01T00:00:00')"
        )
        conn.execute(
            "INSERT INTO resource_samples"
            "(observed_at,root_pid,root_started,tool,cpu,memory_mb,process_count) "
            "VALUES(?,77,'old-start','Codex',3.0,64.0,2)",
            (historical_time,),
        )
        conn.execute("""
            INSERT INTO agent_sessions
                (root_pid,root_started,tool,process_name,started_at,ended_at,
                 duration_seconds,peak_cpu,peak_memory_mb,last_cpu,last_memory_mb,
                 peak_process_count,end_reason)
            VALUES(77,'old-start','Codex','node','2026-01-01T00:00:00',
                   '2026-01-01T00:10:00',600,3.0,64.0,3.0,64.0,2,'退出')
        """)
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
        conn.close()

        tracker = self.new_tracker()
        columns = {
            row[1] for row in tracker.db.execute("PRAGMA table_info(process_events)")
        }
        self.assertIn("duration_seconds", columns)
        tables = {
            row[0]
            for row in tracker.db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        self.assertTrue({"process_events", "resource_samples", "agent_sessions",
                         "process_idle", "self_profile_samples"} <= tables)
        self.assertEqual(
            self._scalar(tracker.db, "SELECT COUNT(*) FROM process_events"), 1
        )
        sessions = tracker.get_sessions()
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0]["duration_seconds"], 600)
        history = tracker.get_resource_history(hours=1)
        self.assertEqual(len(history), 1)
        self.assertAlmostEqual(history[0][1], 3.0)
        self.assertAlmostEqual(history[0][2], 64.0)
        self.assertEqual(
            tracker.db.execute("PRAGMA user_version").fetchone()[0], 1
        )

    def test_self_profile_batch_persistence_history_and_retention(self) -> None:
        tracker = self.new_tracker()
        old_time = (datetime.now() - timedelta(days=8)).isoformat(timespec="seconds")
        tracker.db.execute(
            "INSERT INTO self_profile_samples(observed_at,cpu_percent,rss_mb,"
            "scan_count,scan_last_ms,scan_avg_ms,scan_p95_ms,"
            "last_process_count,sqlite_writes,sqlite_ms,thread_count,detail_json) "
            "VALUES(?,1,1,0,0,0,0,0,0,0,0,'{}')",
            (old_time,),
        )
        tracker.db.commit()

        profiler = SelfProfiler()
        profiler.record_scan(10.0, 100)
        profiler.record_scan(20.0, 120)
        profiler.record_stage("collector", 4.0)
        snapshot = profiler.snapshot()
        older = replace(
            snapshot,
            observed_at=snapshot.observed_at - 120.0,
            cpu_percent=3.5,
            rss_mb=42.0,
        )
        tracker.record_self_profile(older)
        tracker.record_self_profile(snapshot)

        rows = tracker.get_self_profile_history(hours=24)
        self.assertEqual(len(rows), 2)
        self.assertAlmostEqual(rows[0]["cpu_percent"], 3.5)
        self.assertEqual(rows[1]["scan_count"], 2)
        self.assertEqual(rows[1]["last_process_count"], 120)
        detail = json.loads(rows[1]["detail_json"])
        self.assertEqual(detail["scan_count"], 2)
        self.assertAlmostEqual(detail["avg_scan_ms"], 15.0)
        self.assertEqual(detail["stages"][0]["name"], "collector")
        self.assertAlmostEqual(detail["stages"][0]["last_ms"], 4.0)
        # 8 day old sample was pruned on the first profile write.
        self.assertEqual(
            self._scalar(tracker.db, "SELECT COUNT(*) FROM self_profile_samples"),
            2,
        )

        # When called without an explicit snapshot the tracker queries the
        # global profiler lazily.
        fake = mock.Mock()
        fake.snapshot.return_value = snapshot
        fake.record_sqlite = self.profiler.record_sqlite
        with mock.patch.object(tracker_module, "get_profiler", return_value=fake):
            tracker.record_self_profile()
        self.assertEqual(fake.snapshot.call_count, 1)
        self.assertEqual(
            self._scalar(tracker.db, "SELECT COUNT(*) FROM self_profile_samples"),
            3,
        )


if __name__ == "__main__":
    unittest.main()
