"""Tests for the low-overhead Monitor Self-Profile implementation."""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest import mock

import psutil

import ai_monitor.self_profile as self_profile
from ai_monitor.self_profile import (
    SCAN_WINDOW,
    STAGE_WINDOW,
    SelfProfiler,
    _percentile,
)


class FakeProcess:
    def __init__(self, *, cpu: float = 12.5, rss_mb: float = 64.0,
                 threads: int = 7) -> None:
        self.cpu = cpu
        self.rss_mb = rss_mb
        self.threads = threads
        self.calls = {"cpu": [], "memory": 0, "threads": 0}

    def cpu_percent(self, interval=None):
        self.calls["cpu"].append(interval)
        return self.cpu

    def memory_info(self):
        self.calls["memory"] += 1
        return SimpleNamespace(rss=int(self.rss_mb * 1024 * 1024))

    def num_threads(self):
        self.calls["threads"] += 1
        return self.threads


class SelfProfileTests(unittest.TestCase):
    def _profiler(self, proc: FakeProcess | None = None):
        proc = proc or FakeProcess()
        now = [10.0]
        patcher_process = mock.patch.object(
            self_profile.psutil, "Process", return_value=proc
        )
        patcher_clock = mock.patch.object(
            self_profile.time, "monotonic", side_effect=lambda: now[0]
        )
        patcher_process.start()
        patcher_clock.start()
        self.addCleanup(patcher_process.stop)
        self.addCleanup(patcher_clock.stop)
        return SelfProfiler(), proc, now

    def test_percentile_helper(self) -> None:
        self.assertEqual(_percentile([], 0.95), 0.0)
        self.assertEqual(_percentile([5.0], 0.95), 5.0)
        self.assertAlmostEqual(_percentile(list(range(1, 101)), 0.95), 95.0)

    def test_self_resource_sampling_is_throttled(self) -> None:
        profiler, proc, now = self._profiler()
        # Initialization primes CPU percent and takes one forced sample.
        self.assertEqual(proc.calls["cpu"], [None, None])
        self.assertEqual(proc.calls["memory"], 1)
        self.assertEqual(proc.calls["threads"], 1)
        snapshot = profiler.snapshot()
        self.assertAlmostEqual(snapshot.cpu_percent, 12.5)
        self.assertAlmostEqual(snapshot.rss_mb, 64.0)
        self.assertEqual(snapshot.process_threads, 7)
        self.assertEqual(snapshot.background_threads, 6)

        # Snapshot inside the 0.5s throttle window reuses cached values.
        proc.cpu = 33.0
        proc.rss_mb = 128.0
        proc.threads = 9
        now[0] = 10.2
        snapshot = profiler.snapshot()
        self.assertAlmostEqual(snapshot.cpu_percent, 12.5)
        self.assertAlmostEqual(snapshot.rss_mb, 64.0)
        self.assertEqual(snapshot.process_threads, 7)
        self.assertEqual(len(proc.calls["cpu"]), 2)

        # After the interval it refreshes.
        now[0] = 10.6
        snapshot = profiler.snapshot()
        self.assertAlmostEqual(snapshot.cpu_percent, 33.0)
        self.assertAlmostEqual(snapshot.rss_mb, 128.0)
        self.assertEqual(snapshot.process_threads, 9)
        self.assertEqual(len(proc.calls["cpu"]), 3)

    def test_process_creation_failure_falls_back_to_zeroes(self) -> None:
        with mock.patch.object(
            self_profile.psutil,
            "Process",
            side_effect=psutil.AccessDenied(pid=1),
        ):
            profiler = SelfProfiler()
        snapshot = profiler.snapshot()
        self.assertEqual(snapshot.cpu_percent, 0.0)
        self.assertEqual(snapshot.rss_mb, 0.0)
        self.assertEqual(snapshot.process_threads, 0)
        self.assertGreaterEqual(snapshot.background_threads, 0)

    def test_scan_stage_and_sqlite_aggregates(self) -> None:
        profiler, _proc, _now = self._profiler()
        profiler.record_scan(10.0, 100)
        profiler.record_scan(20.0, 110)
        profiler.record_scan(30.0, 999, failed=True)
        profiler.record_scan(40.0, 120)
        profiler.record_stage("collector", 1.0)
        for value in range(2, 101):
            profiler.record_stage("collector", float(value))
        profiler.record_stage("ui.refresh", 5.0)
        profiler.record_sqlite(3, 1.5)
        profiler.record_sqlite(0, 99.0)
        profiler.record_sqlite(-2, 99.0)
        profiler.record_sqlite(2, 0.5)

        snapshot = profiler.snapshot()
        self.assertEqual(snapshot.scan_count, 4)
        self.assertEqual(snapshot.scan_error_count, 1)
        self.assertEqual(snapshot.last_process_count, 120)
        self.assertAlmostEqual(snapshot.last_scan_ms, 40.0)
        self.assertAlmostEqual(snapshot.avg_scan_ms, 25.0)
        self.assertAlmostEqual(snapshot.p95_scan_ms, 40.0)
        self.assertEqual(snapshot.sqlite_writes, 5)
        self.assertAlmostEqual(snapshot.sqlite_ms, 2.0)

        stages = snapshot.stage_map()
        self.assertEqual(set(stages), {"collector", "ui.refresh"})
        collector_stage = stages["collector"]
        self.assertEqual(collector_stage.count, 100)
        self.assertAlmostEqual(collector_stage.last_ms, 100.0)
        self.assertAlmostEqual(collector_stage.avg_ms, 50.5)
        self.assertAlmostEqual(collector_stage.p95_ms, 95.0)
        self.assertAlmostEqual(stages["ui.refresh"].last_ms, 5.0)

        data = snapshot.to_dict()
        self.assertEqual(data["scan_count"], 4)
        self.assertEqual(
            [stage["name"] for stage in data["stages"]],
            ["collector", "ui.refresh"],
        )
        self.assertIsInstance(json.dumps(data), str)

    def test_ring_buffers_are_bounded_and_reset_clears_state(self) -> None:
        profiler, _proc, _now = self._profiler()
        for value in range(1, 601):
            profiler.record_scan(float(value), value)
        for value in range(1, 301):
            profiler.record_stage("collector", float(value))
        profiler.record_sqlite(1, 0.25)

        snapshot = profiler.snapshot()
        self.assertEqual(snapshot.scan_count, 600)
        # Last SCAN_WINDOW values are 89..600.
        self.assertAlmostEqual(
            snapshot.avg_scan_ms, sum(range(89, 601)) / SCAN_WINDOW
        )
        self.assertAlmostEqual(snapshot.p95_scan_ms, 89.0 + 486.0)
        stage = snapshot.stage_map()["collector"]
        self.assertEqual(stage.count, 300)
        # Last STAGE_WINDOW values are 45..300.
        self.assertAlmostEqual(
            stage.avg_ms, sum(range(45, 301)) / STAGE_WINDOW
        )
        self.assertAlmostEqual(stage.p95_ms, 45.0 + 243.0)

        profiler.reset()
        snapshot = profiler.snapshot()
        self.assertEqual(snapshot.scan_count, 0)
        self.assertEqual(snapshot.scan_error_count, 0)
        self.assertEqual(snapshot.sqlite_writes, 0)
        self.assertEqual(snapshot.stages, ())
        self.assertEqual(snapshot.last_process_count, 0)


if __name__ == "__main__":
    unittest.main()
