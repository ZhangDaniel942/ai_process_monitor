"""Tests for the Port Monitor backend."""

from __future__ import annotations

import subprocess
import unittest
from unittest import mock

from ai_monitor import port_monitor as port_monitor_module
from ai_monitor.port_monitor import (
    LsofSocket,
    PortEntry,
    PortSnapshot,
    ProcessInfo,
    build_port_entries,
    collect_ports,
    display_address,
    group_by_process,
    lookup_port,
    parse_lsof_output,
)

SAMPLE_LSOF = """\
p111
cnode
f20
tIPv4
PTCP
n127.0.0.1:8000
TST=LISTEN
f21
tIPv6
PTCP
n*:8000
TST=LISTEN
f22
tIPv4
PTCP
n*:8080->93.184.216.34:5555
p222
cpython3.12
f3
tIPv4
PUDP
n*:5353
f4
tIPv6
PUDP
n[::1]:5354
f5
tIPv4
PUDP
n*:*
"""


def _info(pid: int | None) -> ProcessInfo | None:
    if pid == 111:
        return ProcessInfo(
            pid=111, name="node", exe="/usr/local/bin/node",
            username="daniel", started="2026-12-19 10:00:00",
            command="node server.js",
        )
    if pid == 222:
        return ProcessInfo(
            pid=222, name="python3.12", exe="/opt/homebrew/bin/python3.12",
            username="daniel", started="2026-12-19 10:01:00",
            command="python3.12 app.py",
        )
    return None


class ParserTests(unittest.TestCase):
    def test_parse_lsof_tcp_udp_and_skip_remote(self) -> None:
        records = parse_lsof_output(SAMPLE_LSOF)
        keys = [(record.pid, record.protocol, record.address, record.port,
                 record.family) for record in records]
        self.assertIn((111, "TCP", "127.0.0.1", 8000, "IPv4"), keys)
        self.assertIn((111, "TCP", "*", 8000, "IPv6"), keys)
        self.assertIn((222, "UDP", "*", 5353, "IPv4"), keys)
        self.assertIn((222, "UDP", "::1", 5354, "IPv6"), keys)
        self.assertNotIn(8080, [record.port for record in records])
        self.assertNotIn("*", [record.address for record in records if record.port is None])

    def test_display_address(self) -> None:
        self.assertEqual(display_address("*", "IPv4"), "0.0.0.0")
        self.assertEqual(display_address("*", "IPv6"), "[::]")
        self.assertEqual(display_address("::1", "IPv6"), "[::1]")
        self.assertEqual(display_address("127.0.0.1", "IPv4"), "127.0.0.1")

    def test_build_entries_and_groups(self) -> None:
        records = parse_lsof_output(SAMPLE_LSOF)
        entries = build_port_entries(records, info_lookup=_info)
        self.assertEqual(len(entries), 4)
        node = next(
            entry for entry in entries
            if entry.pid == 111 and entry.port == 8000 and entry.address == "127.0.0.1"
        )
        self.assertEqual(node.process_name, "node")
        self.assertEqual(node.exe, "/usr/local/bin/node")
        self.assertEqual(node.started, "2026-12-19 10:00:00")
        self.assertEqual(node.address_display, "127.0.0.1")

        groups = group_by_process(entries)
        self.assertEqual(len(groups), 2)
        python_group = next(group for group in groups if group.pid == 222)
        self.assertEqual([item.port for item in python_group.entries], [5353, 5354])
        self.assertEqual(len(lookup_port(entries, 8000)), 2)
        self.assertEqual(len(lookup_port(entries, 9999)), 0)

    def test_duplicate_socket_is_deduplicated(self) -> None:
        record = LsofSocket(pid=1, command="a", protocol="TCP", family="IPv4",
                            address="127.0.0.1", port=1234, state="LISTEN")
        entries = build_port_entries(
            [record, record],
            info_lookup=lambda pid: ProcessInfo(pid=1, name="a"),
        )
        self.assertEqual(len(entries), 1)


class CollectionTests(unittest.TestCase):
    def test_collect_ports_parses_lsof(self) -> None:
        completed = subprocess.CompletedProcess(
            args=["lsof"], returncode=0, stdout=SAMPLE_LSOF, stderr=""
        )
        with mock.patch(
            "ai_monitor.port_monitor.platform_support.is_windows",
            return_value=False,
        ), mock.patch(
            "ai_monitor.port_monitor.shutil.which", return_value="/usr/sbin/lsof"
        ), mock.patch.object(
            port_monitor_module.os, "geteuid", return_value=501, create=True
        ), mock.patch(
            "ai_monitor.port_monitor.subprocess.run", return_value=completed
        ), mock.patch(
            "ai_monitor.port_monitor.resolve_process_info", side_effect=_info
        ):
            snapshot = collect_ports(include_udp=True)
        self.assertEqual(snapshot.source, "lsof")
        self.assertEqual(snapshot.row_count, 4)
        self.assertEqual(snapshot.tcp_count, 2)
        self.assertEqual(snapshot.udp_count, 2)
        self.assertEqual(snapshot.process_count, 2)
        self.assertTrue(any("不会自动使用 sudo" in note for note in snapshot.notes))

    def test_collect_ports_falls_back_when_lsof_fails(self) -> None:
        fallback_entry = PortEntry(
            port=9000, protocol="TCP", address="127.0.0.1", family="IPv4",
            pid=7, process_name="fake", exe="/tmp/fake", command="fake",
            started="", username="", state="LISTEN",
        )
        with mock.patch(
            "ai_monitor.port_monitor.platform_support.is_windows",
            return_value=False,
        ), mock.patch(
            "ai_monitor.port_monitor.shutil.which", return_value="/usr/sbin/lsof"
        ), mock.patch.object(
            port_monitor_module.os, "geteuid", return_value=501, create=True
        ), mock.patch(
            "ai_monitor.port_monitor.subprocess.run", side_effect=OSError("boom")
        ), mock.patch(
            "ai_monitor.port_monitor._collect_with_psutil",
            return_value=([fallback_entry], ["psutil 提示"]),
        ):
            snapshot = collect_ports()
        self.assertEqual(snapshot.source, "psutil")
        self.assertEqual(snapshot.row_count, 1)
        self.assertTrue(any("回退到 psutil" in note for note in snapshot.notes))

    def test_empty_snapshot_shape(self) -> None:
        snapshot = PortSnapshot(entries=[])
        self.assertEqual(snapshot.row_count, 0)
        self.assertEqual(snapshot.process_count, 0)


if __name__ == "__main__":
    unittest.main()
