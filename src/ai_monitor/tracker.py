from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path

DB_PATH = Path.home() / "Library" / "Application Support" / "AIProcessMonitor" / "history.sqlite3"
# CPU usage (percent) below this value is treated as idle for idle-duration tracking.
IDLE_CPU_THRESHOLD = 0.5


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
        self.db.execute("CREATE INDEX IF NOT EXISTS idx_resource_time ON resource_samples(observed_at)")
        self.db.execute("CREATE INDEX IF NOT EXISTS idx_sessions_started ON agent_sessions(started_at)")
        self.db.execute("CREATE INDEX IF NOT EXISTS idx_sessions_ended ON agent_sessions(ended_at)")
        self._purge_misclassified_services()
        self.db.commit()
        self.active: dict[tuple[int, str], tuple[str, str, datetime]] = {}
        self.last_sample_at: datetime | None = None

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

    def update_idle(self, rows) -> None:
        """Annotate AI rows with continuous idle duration and persist it.

        The idle clock starts at the last observation where CPU usage was at
        least ``IDLE_CPU_THRESHOLD``; the state is keyed by PID + start time
        and survives monitor restarts.
        """
        now_ts = time.time()
        seen: list[tuple[int, str]] = []
        try:
            existing = {
                (int(row[0]), str(row[1])): float(row[2])
                for row in self.db.execute(
                    "SELECT pid, started, last_active_at FROM process_idle"
                )
            }
        except sqlite3.Error:
            existing = {}
        upserts: list[tuple[int, str, float, float]] = []
        for row in rows:
            if not row.ai_related:
                continue
            key = (int(row.pid), str(row.started))
            seen.append(key)
            active = float(getattr(row, "cpu", 0.0) or 0.0) >= IDLE_CPU_THRESHOLD
            if active:
                last_active = now_ts
            else:
                last_active = existing.get(key, now_ts)
                if last_active > now_ts:
                    last_active = now_ts
            row.idle_seconds = 0.0 if active else max(0.0, now_ts - last_active)
            upserts.append((key[0], key[1], last_active, now_ts))
        if upserts:
            self.db.executemany("""
                INSERT INTO process_idle(pid, started, last_active_at, last_seen_at)
                VALUES(?,?,?,?)
                ON CONFLICT(pid, started) DO UPDATE SET
                    last_active_at=excluded.last_active_at,
                    last_seen_at=excluded.last_seen_at
            """, upserts)
        if seen:
            placeholders = ",".join("(?,?)" for _ in seen)
            params: list = []
            for pid, started in seen:
                params.extend((pid, started))
            self.db.execute(
                f"DELETE FROM process_idle WHERE (pid, started) NOT IN (VALUES {placeholders})",
                params,
            )
        else:
            self.db.execute("DELETE FROM process_idle")

    def update(self, rows) -> None:
        """Update idle state, per-process events and root-level Agent sessions."""
        self.update_idle(rows)
        now = datetime.now()
        now_text = now.isoformat(timespec="seconds")
        current_processes = {}
        for row in rows:
            if not row.ai_related:
                continue
            key = (row.pid, row.started)
            previous = self.active.get(key)
            observed_start = previous[2] if previous else now
            current_processes[key] = (row.name, row.command, observed_start)

        for key, (name, command, _) in current_processes.items():
            if key not in self.active:
                self.db.execute(
                    "INSERT INTO process_events(pid,name,command,event,observed_at) VALUES(?,?,?,?,?)",
                    (key[0], name, command, "START", now_text),
                )
        for key, (name, command, started_at) in self.active.items():
            if key not in current_processes:
                duration = max(0.0, (now - started_at).total_seconds())
                self.db.execute(
                    "INSERT INTO process_events(pid,name,command,event,observed_at,duration_seconds) VALUES(?,?,?,?,?,?)",
                    (key[0], name, command, "STOP", now_text, duration),
                )
        self.active = current_processes

        roots = {}
        for row in rows:
            if row.ai_related and row.pid == row.root_pid:
                members = [r for r in rows if r.ai_related and r.root_pid == row.pid]
                roots[self._session_key(row)] = {
                    "row": row,
                    "tool": row.category or row.name,
                    "cpu": float(row.total_cpu),
                    "memory": float(row.total_memory_mb),
                    "count": len(members),
                }

        # Insert/update sessions while preserving their original start time.
        for (root_pid, root_started), data in roots.items():
            row = data["row"]
            self.db.execute("""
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
                root_pid, root_started, data["tool"], row.name, root_started,
                data["cpu"], data["memory"], data["cpu"], data["memory"], data["count"],
            ))

        # Sessions not seen in this scan have ended. The end time is the first
        # scan that notices their disappearance, not an exact OS exit timestamp.
        active_keys = set(roots)
        open_sessions = self.db.execute(
            "SELECT id,root_pid,root_started,started_at FROM agent_sessions WHERE ended_at IS NULL"
        ).fetchall()
        for session in open_sessions:
            key = (int(session["root_pid"]), str(session["root_started"]))
            if key not in active_keys:
                try:
                    started_at = datetime.fromisoformat(session["started_at"])
                    duration = max(0.0, (now - started_at).total_seconds())
                except ValueError:
                    duration = None
                self.db.execute("""
                    UPDATE agent_sessions
                    SET ended_at=?, duration_seconds=?, end_reason='监控首次发现进程已退出'
                    WHERE id=? AND ended_at IS NULL
                """, (now_text, duration, session["id"]))
        self.db.commit()

    def sample_resources(self, rows, interval_seconds: int = 15) -> None:
        now = datetime.now()
        if self.last_sample_at and (now - self.last_sample_at).total_seconds() < interval_seconds:
            return
        roots = {}
        for row in rows:
            if row.ai_related and row.pid == row.root_pid:
                roots[row.root_pid] = row
        for root_pid, root in roots.items():
            members = [r for r in rows if r.ai_related and r.root_pid == root_pid]
            self.db.execute(
                "INSERT INTO resource_samples(observed_at,root_pid,root_started,tool,cpu,memory_mb,process_count) VALUES(?,?,?,?,?,?,?)",
                (now.isoformat(timespec="seconds"), root_pid, root.started, root.category or root.name,
                 float(root.total_cpu), float(root.total_memory_mb), len(members)),
            )
        cutoff = (now - timedelta(days=7)).isoformat(timespec="seconds")
        self.db.execute("DELETE FROM resource_samples WHERE observed_at < ?", (cutoff,))
        self.db.commit()
        self.last_sample_at = now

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
