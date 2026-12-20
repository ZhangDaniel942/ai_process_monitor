"""Tests for process collection, caching, classification and resource grouping."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

import psutil

import ai_monitor.collector as collector


class FakeUids:
    def __init__(self, real: int | None):
        self.real = real


class FakeProcess:
    def __init__(
        self,
        pid: int,
        ppid: int,
        name: str,
        *,
        cmdline: list[str] | str | None = None,
        create_time: float = 1000.0,
        cpu: float = 0.0,
        rss_mb: float = 10.0,
        vsz_mb: float = 20.0,
        exe: str = "/usr/bin/fake",
        cwd: str = "/tmp",
        uid: int | None = 501,
        status: str = "sleeping",
        denied: set[str] | None = None,
    ):
        if isinstance(cmdline, str):
            cmdline = cmdline.split()
        self.pid = pid
        self.ppid = ppid
        self.name = name
        self.cmdline_value = list(cmdline or [])
        self.create_time = create_time
        self.cpu = cpu
        self.exe_value = exe
        self.cwd_value = cwd
        self.uid = uid
        self.status_value = status
        self.denied = denied or set()
        self.calls = {"cmdline": 0, "exe": 0, "cwd": 0, "cpu": 0}
        self.info = {
            "pid": pid,
            "ppid": ppid,
            "name": name,
            "create_time": create_time,
            "status": status,
            "memory_info": SimpleNamespace(
                rss=int(rss_mb * 1024 * 1024), vms=int(vsz_mb * 1024 * 1024)
            ),
            "uids": FakeUids(uid) if uid is not None else None,
        }

    def _check_denied(self, name: str) -> None:
        if name in self.denied:
            raise psutil.AccessDenied(pid=self.pid)

    def cmdline(self):
        self.calls["cmdline"] += 1
        self._check_denied("cmdline")
        return list(self.cmdline_value)

    def exe(self):
        self.calls["exe"] += 1
        self._check_denied("exe")
        return self.exe_value

    def username(self):
        self._check_denied("username")
        return {0: "root", 88: "_windowserver"}.get(self.uid, "daniel")

    def cwd(self):
        self.calls["cwd"] += 1
        self._check_denied("cwd")
        return self.cwd_value

    def cpu_percent(self, interval=None):
        self.calls["cpu"] += 1
        return self.cpu


class CollectorTests(unittest.TestCase):
    def setUp(self) -> None:
        collector.reset_process_cache()

    def tearDown(self) -> None:
        collector.reset_process_cache()

    @staticmethod
    def _tree() -> list[FakeProcess]:
        return [
            FakeProcess(1, 0, "launchd", cmdline="/sbin/launchd", cpu=0.1, uid=0),
            FakeProcess(
                100,
                1,
                "node",
                cmdline="node /opt/homebrew/bin/opencode",
                cpu=1.0,
                rss_mb=100.0,
            ),
            FakeProcess(
                101,
                100,
                "node",
                cmdline="node /tmp/worker.js",
                cpu=1.5,
                rss_mb=50.0,
            ),
            FakeProcess(
                102,
                101,
                "python",
                cmdline="python helper.py",
                cpu=0.5,
                rss_mb=25.0,
            ),
            FakeProcess(
                103,
                101,
                "node",
                cmdline="node /usr/local/bin/gemini",
                cpu=0.4,
                rss_mb=40.0,
                create_time=1100.0,
            ),
            FakeProcess(
                104,
                103,
                "python",
                cmdline="python gemini_helper.py",
                cpu=0.1,
                rss_mb=5.0,
                create_time=1101.0,
            ),
            FakeProcess(
                300,
                1,
                "python",
                cmdline="python unrelated.py",
                cpu=2.0,
                rss_mb=500.0,
            ),
        ]

    def _patch_processes(self, processes: list[FakeProcess], attrs_seen: list | None = None):
        def fake_iter(attrs=None):
            if attrs_seen is not None:
                attrs_seen.append(list(attrs or []))
            return iter(processes)

        return mock.patch.object(collector.psutil, "process_iter", side_effect=fake_iter)

    def test_collects_basic_attrs_and_inherits_multilevel_descendants(self) -> None:
        attrs_seen: list[list[str]] = []
        processes = self._tree()
        with self._patch_processes(processes, attrs_seen):
            rows = collector.collect_processes(ai_only=False)
        self.assertEqual(len(rows), 7)
        self.assertNotIn("username", attrs_seen[0])
        self.assertNotIn("cmdline", attrs_seen[0])
        self.assertNotIn("exe", attrs_seen[0])
        self.assertNotIn("cwd", attrs_seen[0])

        by_pid = {row.pid: row for row in rows}
        # Root 100 is OpenCode; its generic Node.js child and grandchildren
        # inherit the closest AI root even though their own paths do not match.
        root = by_pid[100]
        self.assertEqual(root.category, "OpenCode")
        self.assertTrue(root.ai_related)
        self.assertEqual(by_pid[101].root_pid, 100)
        self.assertTrue(by_pid[101].ai_related)
        self.assertEqual(by_pid[101].category, "OpenCode")
        self.assertEqual(by_pid[102].root_pid, 100)
        self.assertEqual(by_pid[102].parent_name, "node")
        self.assertAlmostEqual(root.total_cpu, 3.0, places=6)
        self.assertAlmostEqual(root.total_memory_mb, 175.0, places=6)
        self.assertEqual(by_pid[102].total_cpu, 0.0)
        self.assertEqual(by_pid[101].ports, "")

        # A nested recognized AI process becomes its own root and is not
        # aggregated into its AI ancestor.
        nested = by_pid[103]
        self.assertEqual(nested.category, "Gemini")
        self.assertEqual(nested.root_pid, 103)
        self.assertEqual(by_pid[104].root_pid, 103)
        self.assertEqual(by_pid[104].category, "Gemini")
        self.assertAlmostEqual(nested.total_cpu, 0.5, places=6)
        self.assertAlmostEqual(nested.total_memory_mb, 45.0, places=6)

        unrelated = by_pid[300]
        self.assertFalse(unrelated.ai_related)
        self.assertEqual(unrelated.root_pid, 0)
        self.assertAlmostEqual(unrelated.total_cpu, 0.0, places=6)

    def test_ai_only_filters_out_unrelated_processes(self) -> None:
        with self._patch_processes(self._tree()):
            rows = collector.collect_processes(ai_only=True)
        self.assertEqual({row.pid for row in rows}, {100, 101, 102, 103, 104})

    def test_static_detail_cache_avoids_repeated_calls(self) -> None:
        processes = self._tree()
        with self._patch_processes(processes):
            collector.collect_processes(ai_only=False)
            first_calls = {p.pid: dict(p.calls) for p in processes}
            for p in processes:
                self.assertEqual(p.calls["cmdline"], 1)
                self.assertEqual(p.calls["exe"], 1)
                self.assertEqual(p.calls["cwd"], 1)
            for p in processes:
                p.cpu += 0.25
            rows = collector.collect_processes(ai_only=False)
        by_pid = {row.pid: row for row in rows}
        self.assertAlmostEqual(by_pid[100].cpu, 1.25, places=6)
        for p in processes:
            self.assertEqual(p.calls["cmdline"], first_calls[p.pid]["cmdline"])
            self.assertEqual(p.calls["exe"], first_calls[p.pid]["exe"])
            self.assertEqual(p.calls["cwd"], first_calls[p.pid]["cwd"])
            self.assertEqual(p.calls["cpu"], first_calls[p.pid]["cpu"] + 1)
        stats = collector.process_cache_stats()
        self.assertEqual(stats["static_entries"], len(processes))
        if collector.platform_support.is_windows():
            # Windows resolves owners per process instead of caching POSIX UIDs.
            self.assertEqual(stats["uid_entries"], 0)
        else:
            self.assertGreaterEqual(stats["uid_entries"], 1)

    def test_cache_prunes_exited_processes(self) -> None:
        processes = self._tree()
        with self._patch_processes(processes):
            collector.collect_processes(ai_only=False)
        self.assertEqual(collector.process_cache_stats()["static_entries"], 7)
        alive = [p for p in processes if p.pid != 300]
        with self._patch_processes(alive):
            rows = collector.collect_processes(ai_only=False)
        self.assertEqual(len(rows), 6)
        self.assertEqual(collector.process_cache_stats()["static_entries"], 6)

    def test_pid_reuse_invalidates_cache_and_reclassifies(self) -> None:
        first = FakeProcess(
            500, 1, "node", cmdline="node /usr/local/bin/opencode", create_time=100.0
        )
        with self._patch_processes([first]):
            rows = collector.collect_processes(ai_only=False)
        self.assertEqual(rows[0].category, "OpenCode")

        replacement = FakeProcess(
            500, 1, "node", cmdline="node /tmp/worker.js", create_time=200.0
        )
        with self._patch_processes([replacement]):
            rows = collector.collect_processes(ai_only=False)
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0].ai_related)
        self.assertEqual(rows[0].category, "")
        self.assertEqual(rows[0].create_time, 200.0)
        self.assertEqual(replacement.calls["cmdline"], 1)
        self.assertEqual(replacement.calls["exe"], 1)
        self.assertEqual(replacement.calls["cwd"], 1)
        self.assertEqual(collector.process_cache_stats()["static_entries"], 1)

    def test_incomplete_details_are_retried_after_interval(self) -> None:
        denied = FakeProcess(
            600,
            1,
            "claude",
            cmdline="claude --flag",
            denied={"cmdline", "exe", "cwd"},
        )
        with self._patch_processes([denied]):
            with mock.patch.object(collector.time, "monotonic", return_value=1000.0):
                rows = collector.collect_processes(ai_only=False)
            self.assertEqual(rows[0].name, "claude")
            self.assertEqual(rows[0].category, "Claude Code")
            self.assertEqual(rows[0].command, "")
            self.assertEqual(denied.calls["cmdline"], 1)

            with mock.patch.object(collector.time, "monotonic", return_value=1005.0):
                collector.collect_processes(ai_only=False)
            self.assertEqual(denied.calls["cmdline"], 1)

            with mock.patch.object(collector.time, "monotonic", return_value=1011.0):
                collector.collect_processes(ai_only=False)
            self.assertEqual(denied.calls["cmdline"], 2)
            self.assertEqual(denied.calls["exe"], 2)
            self.assertEqual(denied.calls["cwd"], 2)

    def test_uid_cache_avoids_repeated_pwd_lookup(self) -> None:
        processes = [
            FakeProcess(1, 0, "a", uid=501),
            FakeProcess(2, 0, "b", uid=501),
            FakeProcess(3, 0, "c", uid=501),
        ]
        with mock.patch.object(collector, "pwd") as fake_pwd, \
                mock.patch.object(
                    collector.platform_support, "is_windows", return_value=False
                ):
            fake_pwd.getpwuid.return_value = SimpleNamespace(pw_name="daniel")
            with self._patch_processes(processes):
                rows = collector.collect_processes(ai_only=False)
        self.assertEqual({row.username for row in rows}, {"daniel"})
        fake_pwd.getpwuid.assert_called_once_with(501)

    def test_system_classification_keeps_root_and_underscore_accounts(self) -> None:
        processes = [
            FakeProcess(1, 0, "launchd", uid=0, exe="/sbin/launchd"),
            FakeProcess(2, 0, "windowserver", uid=88, exe="/System/x"),
            FakeProcess(3, 0, "app", uid=501),
        ]
        with mock.patch.object(collector, "pwd") as fake_pwd, \
                mock.patch.object(
                    collector.platform_support, "is_windows", return_value=False
                ):
            fake_pwd.getpwuid.side_effect = lambda uid: SimpleNamespace(
                pw_name={0: "root", 88: "_windowserver", 501: "daniel"}[uid]
            )
            with self._patch_processes(processes):
                rows = collector.collect_processes(ai_only=False)
        flags = {row.pid: row.is_system for row in rows}
        self.assertEqual(flags, {1: True, 2: True, 3: False})

    def test_vanished_and_zombie_processes_do_not_break_collection(self) -> None:
        class VanishedProcess(FakeProcess):
            @property
            def info(self):
                raise psutil.NoSuchProcess(pid=self.pid)

            @info.setter
            def info(self, value):
                self._ignored_info = value

        class ZombieProcess(FakeProcess):
            def cmdline(self):
                self.calls["cmdline"] += 1
                raise psutil.ZombieProcess(pid=self.pid)

            def exe(self):
                self.calls["exe"] += 1
                raise psutil.ZombieProcess(pid=self.pid)

            def cwd(self):
                self.calls["cwd"] += 1
                raise psutil.ZombieProcess(pid=self.pid)

            def cpu_percent(self, interval=None):
                self.calls["cpu"] += 1
                raise psutil.ZombieProcess(pid=self.pid)

        vanished = VanishedProcess(700, 1, "node", cmdline="node opencode")
        zombie = ZombieProcess(701, 1, "claude", cmdline="claude --flag")
        healthy = FakeProcess(
            702, 1, "node", cmdline="node /usr/local/bin/opencode", cpu=1.0
        )
        with self._patch_processes([vanished, zombie, healthy]):
            rows = collector.collect_processes(ai_only=False)
        by_pid = {row.pid: row for row in rows}
        self.assertEqual(set(by_pid), {701, 702})
        zombie_row = by_pid[701]
        self.assertEqual(zombie_row.category, "Claude Code")
        self.assertTrue(zombie_row.ai_related)
        self.assertEqual(zombie_row.command, "")
        self.assertEqual(zombie_row.cpu, 0.0)
        self.assertAlmostEqual(by_pid[702].total_cpu, 1.0, places=6)

    def test_refresh_process_row_details_updates_and_detects_pid_reuse(self) -> None:
        processes = self._tree()
        with self._patch_processes(processes):
            row = next(
                r for r in collector.collect_processes(ai_only=False) if r.pid == 101
            )
        self.assertEqual(row.cwd, "/tmp")

        class FreshProc:
            def create_time(self):
                return row.create_time

            def name(self):
                return "node"

            def cmdline(self):
                return ["node", "/opt/homebrew/bin/opencode", "serve"]

            def exe(self):
                return "/opt/homebrew/bin/node"

            def cwd(self):
                return "/workspace/project"

            def username(self):
                return "daniel"

        with mock.patch.object(collector.psutil, "Process", return_value=FreshProc()):
            self.assertTrue(collector.refresh_process_row_details(row))
        self.assertEqual(row.command, "node /opt/homebrew/bin/opencode serve")
        self.assertEqual(row.cwd, "/workspace/project")
        self.assertEqual(row.exe, "/opt/homebrew/bin/node")
        self.assertEqual(row.category, "OpenCode")
        # Refresh updates the existing (pid, create_time) cache entry instead
        # of adding a duplicate key.
        self.assertEqual(collector.process_cache_stats()["static_entries"], 7)

        class ReusedProc(FreshProc):
            def create_time(self):
                return row.create_time + 1000.0

        with mock.patch.object(collector.psutil, "Process", return_value=ReusedProc()):
            self.assertFalse(collector.refresh_process_row_details(row))
        self.assertEqual(row.cwd, "/workspace/project")

        with mock.patch.object(
            collector.psutil,
            "Process",
            side_effect=psutil.NoSuchProcess(pid=row.pid),
        ):
            self.assertFalse(collector.refresh_process_row_details(row))


if __name__ == "__main__":
    unittest.main()
