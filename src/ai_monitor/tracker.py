from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path

from .self_profile import SelfProfileSnapshot, get_profiler

DB_PATH = Path.home() / "Library" / "Application Support" / "AIProcessMonitor" / "history.sqlite3"
# CPU usage (percent) below this value is treated as idle for idle-duration tracking.
IDLE_CPU_THRESHOLD = 0.5
SELF_PROFILE_RETENTION_DAYS = 7
SELF_PROFILE_PRUNE_INTERVAL_SECONDS = 3600.0


class LifecycleTracker:
    """Persist process events, AI Agent sessions, and periodic resource snapshots."""

    def __init__(self) -> None:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(DB_PATH)
        self.db.row_factory = sqlite3.Row
        # WAL + NORMAL avoids an fsync on every 2.5s lifecycle write while
        # remaining crash-safe; this measurably lowers background disk wakeups.
        try:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=NORMAL")
            self.db.execute("PRAGMA busy_timeout=3000")
        except sqlite3.Error:
            pass
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS process_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                pid INTEGER NOT NULL, name TEXT NOT NULL, command TEXT,
                event TEXT NOT NULL, observed_at TEXT NOT NULL,
                duration_seconds REAL
            )
        """)
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS resource_samples (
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
        # One durable session per AI root process identity. PID alone is not
        # sufficient because macOS can reuse PIDs; root_started disambiguates.
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS agent_sessions (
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
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(process_events)")}
        if "duration_seconds" not in columns:
            self.db.execute("ALTER TABLE process_events ADD COLUMN duration_seconds REAL")
        # Last CPU activity per AI process identity, used for idle duration.
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS process_idle (
                pid INTEGER NOT NULL,
                started TEXT NOT NULL,
                last_active_at REAL NOT NULL,
                last_seen_at REAL NOT NULL,
                PRIMARY KEY(pid, started)
            )
        """)
        # Monitor Self-Profile samples. Independent table so existing schemas
        # are untouched; created lazily-compatible on every startup.
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS self_profile_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                observed_at TEXT NOT NULL,
                cpu_percent REAL NOT NULL,
                rss_mb REAL NOT NULL,
                scan_count INTEGER NOT NULL,
                scan_last_ms REAL NOT NULL,
                scan_avg_ms REAL NOT NULL,
                scan_p95_ms REAL NOT NULL,
                last_process_count INTEGER NOT NULL,
                sqlite_writes INTEGER NOT NULL,
                sqlite_ms REAL NOT NULL,
                thread_count INTEGER NOT NULL,
                detail_json TEXT NOT NULL
            )
        """)
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS idx_resource_time ON resource_samples(observed_at)"
        )
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS idx_sessions_started ON agent_sessions(started_at)"
        )
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS idx_sessions_ended ON agent_sessions(ended_at)"
        )
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS idx_self_profile_time "
            "ON self_profile_samples(observed_at)"
        )
        self._purge_misclassified_services()
        self.db.commit()
        self.active: dict[tuple[int, str], tuple[str, str, datetime]] = {}
        self.last_sample_at: datetime | None = None

        # In-memory mirrors of rows that are expensive to re-read every scan.
        self._idle_last_active: dict[tuple[int, str], float] | None = None
        self._open_sessions: dict[tuple[int, str], dict] | None = None
        self._last_prune_at = 0.0
        self._self_profile_prune_at = 0.0

        # Accumulated SQLite write telemetry for the current public call.
        self._db_write_count = 0
        self._db_write_ms = 0.0

    # ------------------------------------------------------------ db telemetry
    def _write(self, sql: str, params=()):
        started = time.perf_counter()
        try:
            return self.db.execute(sql, params)
        finally:
            self._db_write_count += 1
            self._db_write_ms += (time.perf_counter() - started) * 1000.0

    def _write_many(self, sql: str, seq):
        started = time.perf_counter()
        try:
            return self.db.executemany(sql, seq)
        finally:
            self._db_write_count += 1
            self._db_write_ms += (time.perf_counter() - started) * 1000.0

    def _commit_writes(self) -> None:
        if not self._db_write_count:
            return
        started = time.perf_counter()
        self.db.commit()
        self._db_write_ms += (time.perf_counter() - started) * 1000.0

    def _flush_db_telemetry(self) -> None:
        if self._db_write_count:
            get_profiler().record_sqlite(self._db_write_count, self._db_write_ms)
            self._db_write_count = 0
            self._db_write_ms = 0.0

    def _purge_misclassified_services(self) -> None:
        """One-time cleanup of records mistakenly attributed to macOS system services.

        Earlier versions classified ``CursorUIViewService`` (Apple's
        TextInputUIMacHelper text-caret service) as the Cursor AI editor. Its
        historical sessions, samples and events are removed once; the schema
        version lives in ``PRAGMA user_version`` so this never runs again.
        """
        if self.db.execute("PRAGMA user_version").fetchone()[0] >= 1:
            return
        self.db.execute("""
            DELETE FROM resource_samples
            WHERE tool = 'Cursor' AND (
                root_pid IN (
                    SELECT root_pid FROM agent_sessions
                    WHERE lower(process_name) LIKE 'cursoruiviewserv%'
                )
                OR root_pid IN (
                    SELECT pid FROM process_events
                    WHERE lower(name) LIKE 'cursoruiviewserv%'
                )
            )
        """)
        self.db.execute("DELETE FROM agent_sessions WHERE lower(process_name) LIKE 'cursoruiviewserv%'")
        self.db.execute("DELETE FROM process_events WHERE lower(name) LIKE 'cursoruiviewserv%'")
        self.db.execute("PRAGMA user_version = 1")

    @staticmethod
    def _session_key(row):
        return (int(row.pid), str(row.started))

    @staticmethod
    def _root_summaries(rows) -> dict[tuple[int, str], tuple[object, int]]:
        """Group AI roots and descendant counts in one pass over ``rows``."""
        counts: dict[int, int] = {}
        roots: dict[tuple[int, str], object] = {}
        for row in rows:
            if not row.ai_related:
                continue
            root_pid = int(row.root_pid)
            counts[root_pid] = counts.get(root_pid, 0) + 1
            if row.pid == root_pid:
                roots[LifecycleTracker._session_key(row)] = row
        return {
            key: (root, counts.get(int(root.pid), 0))
            for key, root in roots.items()
        }

    # -------------------------------------------------------------------- idle
    def _load_idle_state(self) -> dict[tuple[int, str], float]:
        try:
            return {
                (int(row[0]), str(row[1])): float(row[2])
                for row in self.db.execute(
                    "SELECT pid, started, last_active_at FROM process_idle"
                )
            }
        except sqlite3.Error:
            return {}

    def _update_idle_impl(self, rows) -> None:
        now_ts = time.time()
        if self._idle_last_active is None:
            self._idle_last_active = self._load_idle_state()
        idle_state = self._idle_last_active
        seen: set[tuple[int, str]] = set()
        upserts: list[tuple[int, str, float, float]] = []
        for row in rows:
            if not row.ai_related:
                continue
            key = (int(row.pid), str(row.started))
            seen.add(key)
            active = float(getattr(row, "cpu", 0.0) or 0.0) >= IDLE_CPU_THRESHOLD
            if active:
                last_active = now_ts
            else:
                last_active = idle_state.get(key, now_ts)
                if last_active > now_ts:
                    last_active = now_ts
            row.idle_seconds = 0.0 if active else max(0.0, now_ts - last_active)
            previous = idle_state.get(key)
            if previous is None or previous != last_active:
                upserts.append((key[0], key[1], last_active, now_ts))
                idle_state[key] = last_active
        if upserts:
            self._write_many("""
                INSERT INTO process_idle(pid, started, last_active_at, last_seen_at)
                VALUES(?,?,?,?)
                ON CONFLICT(pid, started) DO UPDATE SET
                    last_active_at=excluded.last_active_at,
                    last_seen_at=excluded.last_seen_at
            """, upserts)
        stale = [key for key in idle_state if key not in seen]
        if stale:
            self._write_many(
                "DELETE FROM process_idle WHERE pid=? AND started=?", stale
            )
            for key in stale:
                del idle_state[key]

    def update_idle(self, rows) -> None:
        """Annotate AI rows with continuous idle duration and persist changes.

        The idle clock starts at the last observation where CPU usage was at
        least ``IDLE_CPU_THRESHOLD``; the state is keyed by PID + start time
        and survives monitor restarts. Rows whose persisted state did not
        change are not written again.
        """
        try:
            self._update_idle_impl(rows)
            self._commit_writes()
        finally:
            self._flush_db_telemetry()

    # ----------------------------------------------------------------- sessions
    def _load_open_sessions(self) -> dict[tuple[int, str], dict]:
        sessions: dict[tuple[int, str], dict] = {}
        try:
            cursor = self.db.execute("""
                SELECT root_pid, root_started, started_at, tool, process_name,
                       peak_cpu, peak_memory_mb, last_cpu, last_memory_mb,
                       peak_process_count
                FROM agent_sessions
                WHERE ended_at IS NULL
            """)
            for row in cursor:
                key = (int(row["root_pid"]), str(row["root_started"]))
                sessions[key] = {
                    "started_at": str(row["started_at"]),
                    "tool": str(row["tool"]),
                    "last_values": (
                        str(row["tool"]),
                        str(row["process_name"]),
                        float(row["peak_cpu"]),
                        float(row["peak_memory_mb"]),
                        float(row["last_cpu"]),
                        float(row["last_memory_mb"]),
                        int(row["peak_process_count"]),
                    ),
                }
        except sqlite3.Error:
            sessions = {}
        return sessions

    @staticmethod
    def _session_update_is_noop(values: tuple, target: tuple) -> bool:
        old_tool, old_name, peak_cpu, peak_mem, last_cpu, last_mem, peak_count = values
        tool, name, cpu, memory, count = target
        return (
            tool == old_tool
            and name == old_name
            and cpu == last_cpu
            and memory == last_mem
            and cpu <= peak_cpu
            and memory <= peak_mem
            and count <= peak_count
        )

    def update(self, rows) -> None:
        """Update idle state, per-process events and root-level Agent sessions."""
        try:
            self._update_idle_impl(rows)
            now = datetime.now()
            now_text = now.isoformat(timespec="seconds")
            current_processes: dict[tuple[int, str], tuple[str, str, datetime]] = {}
            for row in rows:
                if not row.ai_related:
                    continue
                key = (row.pid, row.started)
                previous = self.active.get(key)
                observed_start = previous[2] if previous else now
                current_processes[key] = (row.name, row.command, observed_start)

            start_rows = [
                (key[0], name, command, "START", now_text)
                for key, (name, command, _) in current_processes.items()
                if key not in self.active
            ]
            if start_rows:
                self._write_many(
                    "INSERT INTO process_events(pid,name,command,event,observed_at) "
                    "VALUES(?,?,?,?,?)",
                    start_rows,
                )
            stop_rows = []
            for key, (name, command, started_at) in self.active.items():
                if key not in current_processes:
                    duration = max(0.0, (now - started_at).total_seconds())
                    stop_rows.append(
                        (key[0], name, command, "STOP", now_text, duration)
                    )
            if stop_rows:
                self._write_many(
                    "INSERT INTO process_events"
                    "(pid,name,command,event,observed_at,duration_seconds) "
                    "VALUES(?,?,?,?,?,?)",
                    stop_rows,
                )
            self.active = current_processes

            roots = self._root_summaries(rows)
            if self._open_sessions is None:
                self._open_sessions = self._load_open_sessions()
            open_sessions = self._open_sessions

            # Insert/update sessions while preserving their original start time.
            for key, (root, count) in roots.items():
                root_pid, root_started = key
                tool = root.category or root.name
                cpu = float(root.total_cpu)
                memory = float(root.total_memory_mb)
                session = open_sessions.get(key)
                if session is not None:
                    target = (tool, root.name, cpu, memory, count)
                    if self._session_update_is_noop(session["last_values"], target):
                        continue
                    self._write("""
                        INSERT INTO agent_sessions
                            (root_pid,root_started,tool,process_name,started_at,peak_cpu,
                             peak_memory_mb,last_cpu,last_memory_mb,peak_process_count)
                        VALUES(?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(root_pid,root_started) DO UPDATE SET
                            tool=excluded.tool,
                            process_name=excluded.process_name,
                            peak_cpu=MAX(agent_sessions.peak_cpu, excluded.peak_cpu),
                            peak_memory_mb=MAX(agent_sessions.peak_memory_mb, excluded.peak_memory_mb),
                            last_cpu=excluded.last_cpu,
                            last_memory_mb=excluded.last_memory_mb,
                            peak_process_count=MAX(agent_sessions.peak_process_count, excluded.peak_process_count)
                        WHERE agent_sessions.ended_at IS NULL
                    """, (
                        root_pid, root_started, tool, root.name, root_started,
                        cpu, memory, cpu, memory, count,
                    ))
                    old = session["last_values"]
                    session["tool"] = tool
                    session["last_values"] = (
                        tool, root.name,
                        max(old[2], cpu), max(old[3], memory),
                        cpu, memory, max(old[6], int(count)),
                    )
                else:
                    self._write("""
                        INSERT INTO agent_sessions
                            (root_pid,root_started,tool,process_name,started_at,peak_cpu,
                             peak_memory_mb,last_cpu,last_memory_mb,peak_process_count)
                        VALUES(?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(root_pid,root_started) DO UPDATE SET
                            tool=excluded.tool,
                            process_name=excluded.process_name,
                            peak_cpu=MAX(agent_sessions.peak_cpu, excluded.peak_cpu),
                            peak_memory_mb=MAX(agent_sessions.peak_memory_mb, excluded.peak_memory_mb),
                            last_cpu=excluded.last_cpu,
                            last_memory_mb=excluded.last_memory_mb,
                            peak_process_count=MAX(agent_sessions.peak_process_count, excluded.peak_process_count)
                        WHERE agent_sessions.ended_at IS NULL
                    """, (
                        root_pid, root_started, tool, root.name, root_started,
                        cpu, memory, cpu, memory, count,
                    ))
                    open_sessions[key] = {
                        "started_at": str(root_started),
                        "tool": tool,
                        "last_values": (
                            tool, root.name, cpu, memory, cpu, memory, int(count),
                        ),
                    }

            # Sessions not seen in this scan have ended. The end time is the
            # first scan that notices their disappearance, not an exact OS exit.
            active_keys = set(roots)
            ended_keys = [key for key in open_sessions if key not in active_keys]
            for key in ended_keys:
                session = open_sessions.pop(key)
                try:
                    started_at = datetime.fromisoformat(session["started_at"])
                    duration = max(0.0, (now - started_at).total_seconds())
                except ValueError:
                    duration = None
                self._write("""
                    UPDATE agent_sessions
                    SET ended_at=?, duration_seconds=?, end_reason='监控首次发现进程已退出'
                    WHERE root_pid=? AND root_started=? AND ended_at IS NULL
                """, (now_text, duration, key[0], key[1]))

            self._commit_writes()
        finally:
            self._flush_db_telemetry()

    def sample_resources(self, rows, interval_seconds: int = 15) -> None:
        try:
            now = datetime.now()
            if self.last_sample_at and (now - self.last_sample_at).total_seconds() < interval_seconds:
                return
            roots = self._root_summaries(rows)
            observed_text = now.isoformat(timespec="seconds")
            samples = [
                (
                    observed_text, int(root.pid), str(root.started),
                    root.category or root.name, float(root.total_cpu),
                    float(root.total_memory_mb), int(count),
                )
                for root, count in roots.values()
            ]
            if samples:
                self._write_many(
                    "INSERT INTO resource_samples"
                    "(observed_at,root_pid,root_started,tool,cpu,memory_mb,process_count) "
                    "VALUES(?,?,?,?,?,?,?)",
                    samples,
                )
            # Retention pruning only needs hourly granularity; running a DELETE
            # on every 15 second sample was an unnecessary write transaction.
            monotonic_now = time.monotonic()
            if (
                self._last_prune_at == 0.0
                or monotonic_now - self._last_prune_at >= 3600.0
            ):
                cutoff = (now - timedelta(days=7)).isoformat(timespec="seconds")
                self._write("DELETE FROM resource_samples WHERE observed_at < ?", (cutoff,))
                self._last_prune_at = monotonic_now
            self._commit_writes()
            self.last_sample_at = now
        finally:
            self._flush_db_telemetry()

    def get_resource_history(self, hours: int = 1, tool: str | None = None, limit: int = 6000):
        """Return ``(observed_at, cpu, memory_mb)`` totals per timestamp, oldest first.

        Every tool is sampled at the same 15-second tick, so rows sharing an
        ``observed_at`` are aggregated into a single point. When ``tool`` is
        given only that tool's samples are used. The ``limit`` keeps the most
        recent points of the requested window (the window is read newest-first
        before being reversed for charting).
        """
        cutoff = (datetime.now() - timedelta(hours=hours)).isoformat(timespec="seconds")
        sql = "SELECT observed_at, SUM(cpu), SUM(memory_mb) FROM resource_samples WHERE observed_at >= ?"
        params: list = [cutoff]
        if tool and tool != "全部工具":
            sql += " AND tool = ?"
            params.append(tool)
        sql += " GROUP BY observed_at ORDER BY observed_at DESC LIMIT ?"
        params.append(limit)
        rows = self.db.execute(sql, params).fetchall()
        rows.reverse()
        return rows

    # -------------------------------------------------------------- self profile
    def record_self_profile(self, snapshot: SelfProfileSnapshot | None = None) -> None:
        """Persist one aggregated self-profile sample (low-frequency batch)."""
        try:
            if snapshot is None:
                snapshot = get_profiler().snapshot()
            observed = datetime.fromtimestamp(snapshot.observed_at).isoformat(
                timespec="seconds"
            )
            detail = json.dumps(
                snapshot.to_dict(), ensure_ascii=False, separators=(",", ":")
            )
            self._write("""
                INSERT INTO self_profile_samples(
                    observed_at, cpu_percent, rss_mb, scan_count, scan_last_ms,
                    scan_avg_ms, scan_p95_ms, last_process_count,
                    sqlite_writes, sqlite_ms, thread_count, detail_json
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
            """, (
                observed, float(snapshot.cpu_percent), float(snapshot.rss_mb),
                int(snapshot.scan_count), float(snapshot.last_scan_ms),
                float(snapshot.avg_scan_ms), float(snapshot.p95_scan_ms),
                int(snapshot.last_process_count), int(snapshot.sqlite_writes),
                float(snapshot.sqlite_ms), int(snapshot.process_threads), detail,
            ))
            now_mono = time.monotonic()
            if (
                self._self_profile_prune_at == 0.0
                or now_mono - self._self_profile_prune_at
                >= SELF_PROFILE_PRUNE_INTERVAL_SECONDS
            ):
                cutoff = (
                    datetime.now() - timedelta(days=SELF_PROFILE_RETENTION_DAYS)
                ).isoformat(timespec="seconds")
                self._write(
                    "DELETE FROM self_profile_samples WHERE observed_at < ?", (cutoff,)
                )
                self._self_profile_prune_at = now_mono
            self._commit_writes()
        finally:
            self._flush_db_telemetry()

    def get_self_profile_history(self, hours: int = 24, limit: int = 500):
        """Return persisted self-profile rows, oldest first."""
        cutoff = (datetime.now() - timedelta(hours=hours)).isoformat(timespec="seconds")
        rows = self.db.execute("""
            SELECT observed_at, cpu_percent, rss_mb, scan_count, scan_last_ms,
                   scan_avg_ms, scan_p95_ms, last_process_count,
                   sqlite_writes, sqlite_ms, thread_count, detail_json
            FROM self_profile_samples
            WHERE observed_at >= ?
            ORDER BY observed_at DESC LIMIT ?
        """, (cutoff, limit)).fetchall()
        rows.reverse()
        return rows

    def get_sessions(self, limit: int = 500, status: str = "全部"):
        where = ""
        if status == "运行中":
            where = "WHERE ended_at IS NULL"
        elif status == "已结束":
            where = "WHERE ended_at IS NOT NULL"
        return self.db.execute(f"""
            SELECT id,root_pid,root_started,tool,process_name,started_at,ended_at,
                   duration_seconds,peak_cpu,peak_memory_mb,last_cpu,last_memory_mb,
                   peak_process_count,end_reason
            FROM agent_sessions {where}
            ORDER BY started_at DESC LIMIT ?
        """, (limit,)).fetchall()

    def get_session_counts(self):
        return self.db.execute("""
            SELECT COUNT(*) AS total,
                   SUM(CASE WHEN ended_at IS NULL THEN 1 ELSE 0 END) AS active,
                   SUM(CASE WHEN ended_at IS NOT NULL THEN 1 ELSE 0 END) AS ended
            FROM agent_sessions
        """).fetchone()

    def get_event_counts(self):
        return self.db.execute(
            "SELECT event, COUNT(*) FROM process_events GROUP BY event"
        ).fetchall()

    def close(self) -> None:
        self.db.close()
