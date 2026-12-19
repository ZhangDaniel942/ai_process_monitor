"""Offscreen tests for Config Center watcher power behavior."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

import ai_monitor.config_center as cc
import ai_monitor.config_center_ui as ui_module
from ai_monitor.config_center_ui import ConfigCenterWidget


class ConfigCenterUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_watcher_timer_only_runs_while_visible(self) -> None:
        with mock.patch.object(ui_module, "discover_configs", return_value=[]):
            widget = ConfigCenterWidget(store_dir=self.root / "store")
            self.assertFalse(widget._timer.isActive())
            widget.show()
            self.app.processEvents()
            self.assertTrue(widget._timer.isActive())
            widget.hide()
            self.app.processEvents()
            self.assertFalse(widget._timer.isActive())
            widget.close()

    def test_refresh_scan_passes_previous_entries(self) -> None:
        widget = ConfigCenterWidget(store_dir=self.root / "store")
        widget._initial_scan_done = True
        sentinel = {"demo": object()}
        widget._entries = sentinel  # type: ignore[assignment]
        with mock.patch.object(
            ui_module, "discover_configs", return_value=[]
        ) as discover:
            widget.refresh_scan(manual=False)
        discover.assert_called_once_with(previous=sentinel)
        widget.close()

    def test_discovery_reuses_sensitive_scan_for_unchanged_content(self) -> None:
        path = self.root / ".demo_config"
        path.write_text("plain_setting=value\n", encoding="utf-8")
        with mock.patch.object(
            cc, "detect_sensitive_hits", wraps=cc.detect_sensitive_hits
        ) as detect:
            first = cc._entry_from_path(path, "测试配置")
            second = cc._entry_from_path(path, "测试配置", previous=first)
            self.assertEqual(detect.call_count, 1)
        self.assertEqual(second.sha256, first.sha256)
        self.assertEqual(second.sensitive, first.sensitive)

    def test_discovery_marks_changed_sensitive_content(self) -> None:
        path = self.root / "credentials.json"
        path.write_text('{"api_key": "secret-value"}\n', encoding="utf-8")
        entry = cc._entry_from_path(path, "测试配置")
        self.assertTrue(entry.sensitive)

    def test_snapshot_from_entry_matches_metadata(self) -> None:
        path = self.root / "demo.conf"
        path.write_text("key=value\n", encoding="utf-8")
        entry = cc._entry_from_path(path, "测试配置")
        snap = ConfigCenterWidget._snapshot_from_entry(entry)
        self.assertTrue(snap["exists"])
        self.assertEqual(snap["sha"], entry.sha256)
        self.assertEqual(snap["mtime_ns"], entry.mtime_ns)
        self.assertEqual(snap["mode"], entry.mode)


if __name__ == "__main__":
    unittest.main()
