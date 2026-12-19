"""Offscreen smoke tests for the Port Monitor UI."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

import ai_monitor.port_monitor_ui as port_ui
from ai_monitor.port_monitor import PortEntry, PortSnapshot
from ai_monitor.port_monitor_ui import PortMonitorWidget
from ai_monitor.theme import apply_theme


def _entry(port: int, protocol: str, pid: int, name: str, exe: str,
           address: str = "127.0.0.1", family: str = "IPv4") -> PortEntry:
    return PortEntry(
        port=port, protocol=protocol, address=address, family=family,
        pid=pid, process_name=name, exe=exe,
        command=f"{exe} --serve", started="2026-12-19 10:00:00",
        username="daniel", state="LISTEN" if protocol == "TCP" else "",
    )


class PortMonitorUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        apply_theme(cls.app)

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = QSettings(
            str(Path(self.tmp.name) / "settings.ini"), QSettings.Format.IniFormat
        )
        self.entries = [
            _entry(8000, "TCP", 100, "node", "/usr/local/bin/node"),
            _entry(8001, "TCP", 100, "node", "/usr/local/bin/node"),
            _entry(5353, "UDP", 200, "python3.12", "/opt/homebrew/bin/python3.12",
                   address="*", family="IPv4"),
            _entry(9000, "TCP", 300, "worker", "/tmp/worker"),
        ]
        self.entries[2] = PortEntry(
            port=5353, protocol="UDP", address="*", family="IPv4",
            pid=200, process_name="python3.12",
            exe="/opt/homebrew/bin/python3.12", command="python app.py",
            started="2026-12-19 10:01:00", username="daniel", state="",
        )
        self.snapshot = PortSnapshot(
            entries=self.entries, notes=["权限提示：测试"], source="lsof",
            elapsed_ms=42,
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _widget(self) -> PortMonitorWidget:
        widget = PortMonitorWidget(settings=self.settings, autostart=False)
        widget._timer.stop()
        widget.apply_snapshot(self.snapshot)
        return widget

    def test_rows_protocol_filter_and_sort(self) -> None:
        widget = self._widget()
        self.app.processEvents()
        self.assertEqual(widget.table.rowCount(), 4)
        self.assertEqual(widget.table.columnCount(), 7)
        self.assertEqual(widget.card_rows.value.text(), "4")
        self.assertEqual(widget.card_tcp.value.text(), "3")
        self.assertEqual(widget.card_udp.value.text(), "1")

        widget.protocol_filter.setCurrentIndex(2)  # UDP
        self.app.processEvents()
        self.assertEqual(widget.table.rowCount(), 1)
        self.assertEqual(widget.table.item(0, 0).text(), "5353")
        widget._reset_filters()
        self.app.processEvents()
        self.assertEqual(widget.table.rowCount(), 4)

        widget.table.sortItems(0)
        self.app.processEvents()
        ports = [widget.table.item(row, 0).text() for row in range(widget.table.rowCount())]
        self.assertEqual(ports, ["5353", "8000", "8001", "9000"])
        widget.close()

    def test_search_reverse_lookup_and_detail(self) -> None:
        widget = self._widget()
        self.app.processEvents()
        widget.search.setText("8000")
        self.app.processEvents()
        self.assertEqual(widget.table.rowCount(), 1)
        self.assertIn("端口 8000", widget.reverse_note.text())
        self.assertIn("node", widget.reverse_note.text())

        widget.table.selectRow(0)
        self.app.processEvents()
        self.assertEqual(widget.process_ports.rowCount(), 2)
        self.assertIn("node", widget.detail_title.text())
        self.assertIn("PID 100", widget.detail_subtitle.text())

        widget.search.setText("9999")
        self.app.processEvents()
        self.assertEqual(widget.table.rowCount(), 0)
        self.assertIn("没有发现占用端口 9999", widget.reverse_note.text())
        widget.close()

    def test_search_by_process_and_signals(self) -> None:
        widget = self._widget()
        self.app.processEvents()
        widget.search.setText("python")
        self.app.processEvents()
        self.assertEqual(widget.table.rowCount(), 1)
        self.assertEqual(widget.table.item(0, 3).text(), "python3.12")

        captured: list[int] = []
        located: list[int] = []
        widget.processDetailRequested.connect(captured.append)
        widget.locateProcessRequested.connect(located.append)
        widget._request_process_detail()
        widget._request_locate_process()
        self.assertEqual(captured, [200])
        self.assertEqual(located, [200])
        widget.close()

    def test_auto_timer_only_runs_while_visible(self) -> None:
        widget = PortMonitorWidget(settings=self.settings, autostart=False)
        widget.apply_snapshot(self.snapshot)
        self.assertFalse(widget._timer.isActive())
        widget.show()
        self.app.processEvents()
        self.assertTrue(widget._timer.isActive())
        widget.hide()
        self.app.processEvents()
        self.assertFalse(widget._timer.isActive())
        widget.close()

    def test_refresh_button_stays_stable_during_automatic_scans(self) -> None:
        widget = self._widget()
        widget.show()
        self.app.processEvents()
        widget._timer.stop()

        class _DummyPool:
            def __init__(self) -> None:
                self.started = []

            def start(self, task) -> None:
                self.started.append(task)

        pool = _DummyPool()
        original_text = widget.refresh_btn.text()
        original_width = widget.refresh_btn.width()
        original_toggle_x = widget.auto_toggle.x()
        original_combo_x = widget.interval_combo.x()

        with mock.patch.object(
            port_ui,
            "QThreadPool",
            SimpleNamespace(globalInstance=lambda: pool),
        ):
            widget.refresh_ports(manual=False)
        self.app.processEvents()
        # An automatic scan must not relabel / resize the toolbar or move
        # its neighbours; that was the source of the visible flicker.
        self.assertTrue(widget.refresh_btn.isEnabled())
        self.assertEqual(widget.refresh_btn.text(), original_text)
        self.assertEqual(widget.refresh_btn.width(), original_width)
        self.assertEqual(widget.auto_toggle.x(), original_toggle_x)
        self.assertEqual(widget.interval_combo.x(), original_combo_x)
        widget._on_scan_done(widget._request_id, self.snapshot)

        # A manual scan may disable the button for feedback, but keeps the
        # same label and geometry so the row still does not jump.
        with mock.patch.object(
            port_ui,
            "QThreadPool",
            SimpleNamespace(globalInstance=lambda: pool),
        ):
            widget.refresh_ports(manual=True)
        self.app.processEvents()
        self.assertFalse(widget.refresh_btn.isEnabled())
        self.assertEqual(widget.refresh_btn.text(), original_text)
        self.assertEqual(widget.refresh_btn.width(), original_width)
        self.assertEqual(widget.auto_toggle.x(), original_toggle_x)
        widget._on_scan_done(widget._request_id, self.snapshot)
        self.assertTrue(widget.refresh_btn.isEnabled())
        widget.close()

    def test_process_ports_table_updates_selection(self) -> None:
        widget = self._widget()
        self.app.processEvents()
        node_row = next(
            row for row in range(widget.table.rowCount())
            if widget.table.item(row, 0).text() == "8000"
        )
        widget.table.selectRow(node_row)
        self.app.processEvents()
        self.assertEqual(widget.process_ports.rowCount(), 2)
        widget.process_ports.selectRow(1)
        widget._select_process_port(1, 0)
        self.app.processEvents()
        selected_port = widget.table.item(widget.table.currentRow(), 0)
        self.assertEqual(selected_port.text(), "8001")
        widget.close()


if __name__ == "__main__":
    unittest.main()
