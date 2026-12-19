"""Low-overhead self profiling for AI Process Monitor.

The profiler keeps recent timings in bounded in-memory ring buffers and only
aggregates them when a snapshot is requested (UI refresh / periodic flush).
It never writes to SQLite per sample; the tracker persists snapshots at a low
frequency.
"""

from __future__ import annotations

import math
import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Iterable

import psutil

SCAN_WINDOW = 512
STAGE_WINDOW = 256
SELF_RESOURCE_MIN_INTERVAL_SECONDS = 0.5


def _percentile(values: Iterable[float], fraction: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    index = max(0, min(len(ordered) - 1, math.ceil(fraction * len(ordered)) - 1))
    return float(ordered[index])


def _mean(values: list[float]) -> float:
    return (sum(values) / len(values)) if values else 0.0


@dataclass(frozen=True)
class StageProfile:
    name: str
    count: int
    last_ms: float
    avg_ms: float
    p95_ms: float


@dataclass(frozen=True)
class SelfProfileSnapshot:
    observed_at: float
    cpu_percent: float
    rss_mb: float
    process_threads: int
    background_threads: int
    scan_count: int
    scan_error_count: int
    last_scan_ms: float
    avg_scan_ms: float
    p95_scan_ms: float
    last_process_count: int
    sqlite_writes: int
    sqlite_ms: float
    stages: tuple[StageProfile, ...]

    def stage_map(self) -> dict[str, StageProfile]:
        return {stage.name: stage for stage in self.stages}

    def to_dict(self) -> dict:
        return {
            "observed_at": self.observed_at,
            "cpu_percent": self.cpu_percent,
            "rss_mb": self.rss_mb,
            "process_threads": self.process_threads,
            "background_threads": self.background_threads,
            "scan_count": self.scan_count,
            "scan_error_count": self.scan_error_count,
            "last_scan_ms": self.last_scan_ms,
            "avg_scan_ms": self.avg_scan_ms,
            "p95_scan_ms": self.p95_scan_ms,
            "last_process_count": self.last_process_count,
            "sqlite_writes": self.sqlite_writes,
            "sqlite_ms": self.sqlite_ms,
            "stages": [
                {
                    "name": stage.name,
                    "count": stage.count,
                    "last_ms": stage.last_ms,
                    "avg_ms": stage.avg_ms,
                    "p95_ms": stage.p95_ms,
                }
                for stage in self.stages
            ],
        }


class SelfProfiler:
    """Thread-safe in-memory profiler for the monitor process itself."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._scan_ms: deque[float] = deque(maxlen=SCAN_WINDOW)
        self._stage_ms: dict[str, deque[float]] = {}
        self._stage_last: dict[str, float] = {}
        self._stage_count: dict[str, int] = {}
        self._scan_count = 0
        self._scan_error_count = 0
        self._last_process_count = 0
        self._sqlite_writes = 0
        self._sqlite_ms = 0.0
        self._self_proc: psutil.Process | None = None
        self._cpu_percent = 0.0
        self._rss_mb = 0.0
        self._process_threads = 0
        self._last_self_sample_at = 0.0
        self._init_self_process()

    def _init_self_process(self) -> None:
        try:
            proc = psutil.Process(os.getpid())
            proc.cpu_percent(interval=None)  # prime the non-blocking counter
            self._self_proc = proc
            self._sample_self_locked(force=True)
        except (psutil.Error, OSError):
            self._self_proc = None

    def _sample_self_locked(self, *, force: bool = False) -> None:
        proc = self._self_proc
        if proc is None:
            return
        now = time.monotonic()
        if not force and now - self._last_self_sample_at < SELF_RESOURCE_MIN_INTERVAL_SECONDS:
            return
        try:
            self._cpu_percent = float(proc.cpu_percent(interval=None))
            self._rss_mb = float(proc.memory_info().rss) / (1024 * 1024)
            self._process_threads = int(proc.num_threads())
            self._last_self_sample_at = now
        except (psutil.Error, OSError):
            pass

    def reset(self) -> None:
        with self._lock:
            self._scan_ms.clear()
            self._stage_ms.clear()
            self._stage_last.clear()
            self._stage_count.clear()
            self._scan_count = 0
            self._scan_error_count = 0
            self._last_process_count = 0
            self._sqlite_writes = 0
            self._sqlite_ms = 0.0
            self._cpu_percent = 0.0
            self._last_self_sample_at = 0.0
            if self._self_proc is not None:
                try:
                    self._self_proc.cpu_percent(interval=None)
                except (psutil.Error, OSError):
                    pass

    def record_scan(
        self, duration_ms: float, process_count: int, *, failed: bool = False
    ) -> None:
        value = max(0.0, float(duration_ms))
        with self._lock:
            self._scan_count += 1
            if failed:
                self._scan_error_count += 1
            self._scan_ms.append(value)
            if not failed:
                self._last_process_count = int(process_count)

    def record_stage(self, name: str, duration_ms: float) -> None:
        value = max(0.0, float(duration_ms))
        with self._lock:
            bucket = self._stage_ms.get(name)
            if bucket is None:
                bucket = deque(maxlen=STAGE_WINDOW)
                self._stage_ms[name] = bucket
            bucket.append(value)
            self._stage_last[name] = value
            self._stage_count[name] = self._stage_count.get(name, 0) + 1

    def record_sqlite(self, writes: int, duration_ms: float) -> None:
        if writes <= 0:
            return
        with self._lock:
            self._sqlite_writes += int(writes)
            self._sqlite_ms += max(0.0, float(duration_ms))

    def snapshot(self) -> SelfProfileSnapshot:
        with self._lock:
            self._sample_self_locked()
            scan_values = list(self._scan_ms)
            stage_values = {
                name: (list(bucket), self._stage_last.get(name, 0.0), self._stage_count.get(name, 0))
                for name, bucket in self._stage_ms.items()
            }
            scan_count = self._scan_count
            scan_error_count = self._scan_error_count
            last_process_count = self._last_process_count
            sqlite_writes = self._sqlite_writes
            sqlite_ms = self._sqlite_ms
            cpu_percent = self._cpu_percent
            rss_mb = self._rss_mb
            process_threads = self._process_threads

        stages = tuple(
            StageProfile(
                name=name,
                count=count,
                last_ms=last,
                avg_ms=_mean(values),
                p95_ms=_percentile(values, 0.95),
            )
            for name, (values, last, count) in sorted(stage_values.items())
        )
        return SelfProfileSnapshot(
            observed_at=time.time(),
            cpu_percent=cpu_percent,
            rss_mb=rss_mb,
            process_threads=process_threads,
            background_threads=(
                max(0, process_threads - 1)
                if process_threads > 0
                else max(0, threading.active_count() - 1)
            ),
            scan_count=scan_count,
            scan_error_count=scan_error_count,
            last_scan_ms=scan_values[-1] if scan_values else 0.0,
            avg_scan_ms=_mean(scan_values),
            p95_scan_ms=_percentile(scan_values, 0.95),
            last_process_count=last_process_count,
            sqlite_writes=sqlite_writes,
            sqlite_ms=sqlite_ms,
            stages=stages,
        )


PROFILER = SelfProfiler()


def get_profiler() -> SelfProfiler:
    return PROFILER
