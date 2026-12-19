"""Offscreen smoke test for the Environment Configuration Center UI."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QMessageBox

from ai_monitor.env_sources import SourceRecord, SourceScan
from ai_monitor.environment_center import build_items
import ai_monitor.environment_center_ui as ui_module
from ai_monitor.environment_center_ui import EnvironmentCenterWidget
from ai_monitor.theme import apply_theme


class EnvironmentCenterUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        apply_theme(cls.app)

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = QSettings(
            str(Path(self.tmp.name) / "settings.ini"), QSettings.Format.IniFormat
        )
        self.scan = SourceScan(records=[
            SourceRecord("HTTP_PROXY", "http://process:7897", "process", "当前进程环境", order=0),
            SourceRecord("HTTP_PROXY", "http://file:7897", "shell", "Shell 配置",
                         path=str(Path(self.tmp.name) / ".zshrc"), line=3, order=12),
            SourceRecord("OPENAI_API_KEY", "sk-abcdefghijklmnopqrstuvwxyz",
                         "process", "当前进程环境", order=0),
            SourceRecord("PIP_INDEX_URL", "https://pypi.example/simple", "tool", "pip 配置",
                         path=str(Path(self.tmp.name) / "pip.conf"), line=2, order=20),
        ])
        self.snapshot = mock.Mock()
        self.snapshot.items = build_items(self.scan)
        self.snapshot.files = [str(Path(self.tmp.name) / ".zshrc")]
        self.snapshot.notes = []
        self.snapshot.process_variables = 3
        self.snapshot.scanned_at = 1.0
        self.snapshot.conflict_count = sum(item.conflict for item in self.snapshot.items)
        self.snapshot.duplicate_count = sum(
            item.duplicate and not item.conflict for item in self.snapshot.items
        )
        self.snapshot.sensitive_count = sum(item.sensitive for item in self.snapshot.items)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _widget(self) -> EnvironmentCenterWidget:
        with mock.patch.object(ui_module, "collect_environment", return_value=self.snapshot):
            widget = EnvironmentCenterWidget(
                settings=self.settings,
                project_dirs=[],
                home=Path(self.tmp.name),
            )
        widget._timer.stop()
        return widget

    def test_rows_filters_and_reveal(self) -> None:
        widget = self._widget()
        with mock.patch.object(ui_module, "collect_environment", return_value=self.snapshot):
            widget.refresh_scan(manual=True)
        self.app.processEvents()
        self.assertEqual(widget.table.rowCount(), len(self.snapshot.items))
        self.assertEqual(widget.table.columnCount(), 7)

        widget.category_filter.setCurrentIndex(1)  # 代理
        self.app.processEvents()
        self.assertEqual(widget.table.rowCount(), 1)
        widget._reset_filters()
        self.app.processEvents()
        self.assertEqual(widget.table.rowCount(), len(self.snapshot.items))

        widget.search.setText("PIP_INDEX")
        self.app.processEvents()
        self.assertEqual(widget.table.rowCount(), 1)
        self.assertEqual(widget.table.item(0, 0).text(), "PIP_INDEX_URL")
        widget.search.clear()
        self.app.processEvents()

        # Select the sensitive API key row; the table stays masked even after
        # the explicit reveal in the detail pane.
        target_row = next(
            row for row in range(widget.table.rowCount())
            if widget.table.item(row, 0).text() == "OPENAI_API_KEY"
        )
        widget.table.selectRow(target_row)
        self.app.processEvents()
        self.assertTrue(widget.reveal_btn.isEnabled())
        self.assertEqual(widget.table.item(target_row, 1).text(), "••••••••")
        with mock.patch.object(
            QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes
        ):
            widget._toggle_reveal()
        self.app.processEvents()
        self.assertIn("sk-abcdefghijklmnopqrstuvwxyz", widget.meta_labels["当前生效值"].text())
        self.assertEqual(widget.table.item(target_row, 1).text(), "••••••••")

        # A refresh of the same selection must not silently re-mask the value
        # the user explicitly revealed.
        with mock.patch.object(ui_module, "collect_environment", return_value=self.snapshot):
            widget.refresh_scan(manual=True)
        self.app.processEvents()
        self.assertTrue(widget._reveal_sensitive)
        self.assertIn("sk-abcdefghijklmnopqrstuvwxyz", widget.meta_labels["当前生效值"].text())

        widget.close()

    def test_auto_timer_only_runs_while_visible(self) -> None:
        with mock.patch.object(ui_module, "collect_environment", return_value=self.snapshot):
            widget = EnvironmentCenterWidget(
                settings=self.settings,
                project_dirs=[],
                home=Path(self.tmp.name),
            )
        self.assertFalse(widget._timer.isActive())
        widget.show()
        self.app.processEvents()
        self.assertTrue(widget._timer.isActive())
        widget.hide()
        self.app.processEvents()
        self.assertFalse(widget._timer.isActive())
        widget.close()

    def test_conflict_filter_and_project_menu(self) -> None:
        widget = self._widget()
        with mock.patch.object(ui_module, "collect_environment", return_value=self.snapshot):
            widget.refresh_scan(manual=True)
        self.app.processEvents()
        widget.status_filter.setCurrentIndex(widget.status_filter.findText("有冲突"))
        self.app.processEvents()
        self.assertGreaterEqual(widget.table.rowCount(), 1)
        for row in range(widget.table.rowCount()):
            self.assertTrue(widget.table.item(row, 6).text().startswith("冲突"))
        self.assertIn("当前显示", widget.list_note.text())
        widget.close()


if __name__ == "__main__":
    unittest.main()