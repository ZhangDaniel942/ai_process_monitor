"""Offscreen tests for tab ordering and power-aware scheduling."""

from __future__ import annotations

import os
import re
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractButton, QApplication, QComboBox, QGraphicsDropShadowEffect, QLabel,
    QLineEdit, QPlainTextEdit, QTabWidget, QTableWidget, QTextEdit, QTreeWidget,
    QWidget,
)

import ai_monitor.app as app_module
import ai_monitor.i18n as i18n
import ai_monitor.menubar as menubar_module
import ai_monitor.port_monitor_ui as port_ui
import ai_monitor.theme as theme
import ai_monitor.tool_guide_ui as tool_guide_ui
import ai_monitor.tracker as tracker_module
from ai_monitor.collector import ProcessRow
from ai_monitor.port_monitor import empty_snapshot
from ai_monitor.self_profile import SelfProfileSnapshot, StageProfile
from ai_monitor.theme import apply_theme


class MainWindowPowerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        apply_theme(cls.app)

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.enterContext(
            mock.patch.dict(
                os.environ,
                {
                    "AI_MONITOR_SETTINGS_INI": str(self.root / "settings.ini"),
                    "HF_HUB_CACHE": str(self.root / "hf-cache"),
                    "HF_DATASETS_CACHE": str(self.root / "hf-datasets"),
                    "OLLAMA_MODELS": str(self.root / "ollama-models"),
                },
            )
        )
        self.enterContext(
            mock.patch.object(
                tracker_module, "DB_PATH", self.root / "history.sqlite3"
            )
        )
        self.enterContext(
            mock.patch.object(app_module, "collect_processes", return_value=[])
        )
        self.enterContext(
            mock.patch.object(app_module, "collect_listening_ports", return_value={})
        )
        self.enterContext(
            mock.patch.object(
                app_module,
                "collect_launch_services",
                return_value={
                    "user": [], "system": [], "user_note": "", "system_note": "",
                },
            )
        )
        self.enterContext(
            mock.patch.object(
                port_ui, "collect_ports", return_value=empty_snapshot("测试")
            )
        )
        self.enterContext(
            mock.patch.object(tool_guide_ui, "detect_tool_guides", return_value=[])
        )
        self.window = app_module.MainWindow()
        self.addCleanup(self._close_window, self.window)

    def _close_window(self, window) -> None:
        if window is None:
            return
        window._force_quit = True
        try:
            window.close()
        except RuntimeError:
            pass
        self.app.processEvents()

    def _stored_setting(self, key: str):
        settings = QSettings(
            os.environ["AI_MONITOR_SETTINGS_INI"],
            QSettings.Format.IniFormat,
        )
        settings.sync()
        return settings.value(key)

    @staticmethod
    def _collect_cjk_texts(root: QWidget) -> dict[str, set[str]]:
        cjk = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
        found: dict[str, set[str]] = {}

        def add(source: str, text) -> None:
            if isinstance(text, str) and cjk.search(text):
                found.setdefault(text, set()).add(source)

        def scan_menu(menu) -> None:
            add("menu.title", menu.title())
            add("menu.tooltip", menu.toolTip())
            for action in menu.actions():
                add("menu.action", action.text())
                add("menu.action.tip", action.toolTip())
                if action.menu() is not None:
                    scan_menu(action.menu())

        def scan_widget(widget: QWidget) -> None:
            cls = type(widget).__name__
            if isinstance(widget, QLabel):
                add(cls + ".text", widget.text())
            if isinstance(widget, QAbstractButton):
                add(cls + ".text", widget.text())
            if isinstance(widget, QLineEdit):
                if widget.isReadOnly():
                    add(cls + ".text", widget.text())
                add(cls + ".placeholder", widget.placeholderText())
            if isinstance(widget, QPlainTextEdit):
                add(cls + ".placeholder", widget.placeholderText())
            if isinstance(widget, QTextEdit):
                add(cls + ".text", widget.toPlainText())
                add(cls + ".placeholder", widget.placeholderText())
            if isinstance(widget, QComboBox):
                for i in range(widget.count()):
                    add(cls + ".item", widget.itemText(i))
            if isinstance(widget, QTabWidget):
                for i in range(widget.count()):
                    add("tab.text", widget.tabText(i))
            if isinstance(widget, QTableWidget):
                for c in range(widget.columnCount()):
                    header = widget.horizontalHeaderItem(c)
                    if header is not None:
                        add("table.header", header.text())
                        add("table.header.tip", header.toolTip())
                for r in range(widget.rowCount()):
                    for c in range(widget.columnCount()):
                        item = widget.item(r, c)
                        if item is not None:
                            add("table.item", item.text())
                            add("table.item.tip", item.toolTip())
            if isinstance(widget, QTreeWidget):
                header = widget.headerItem()
                if header is not None:
                    for c in range(widget.columnCount()):
                        add("tree.header", header.text(c))
                        add("tree.header.tip", header.toolTip(c))

                def walk(item) -> None:
                    for c in range(widget.columnCount()):
                        add("tree.item", item.text(c))
                        add("tree.item.tip", item.toolTip(c))
                    for i in range(item.childCount()):
                        walk(item.child(i))

                for i in range(widget.topLevelItemCount()):
                    walk(widget.topLevelItem(i))
            add(cls + ".tooltip", widget.toolTip())
            add(cls + ".windowTitle", widget.windowTitle())
            for action in widget.actions():
                add("widget.action", action.text())
                add("widget.action.tip", action.toolTip())
            for child in widget.findChildren(QWidget):
                scan_widget(child)

        scan_widget(root)
        menubar = getattr(root, "menubar", None)
        if menubar is not None:
            scan_menu(menubar._menu)
        return found

    def _wait_idle(self, timeout: float = 3.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.app.processEvents()
            if not self.window._scan_in_flight:
                self.app.processEvents()
                if not self.window._rescan_pending:
                    return
            time.sleep(0.005)
        self.fail("background scan did not finish in time")

    def test_tab_order_places_hf_before_port(self) -> None:
        window = self.window
        texts = [window.tabs.tabText(i) for i in range(window.tabs.count())]
        self.assertEqual(
            texts[:5],
            [
                "AI 总览", "进程监控", "HuggingFace 缓存", "Ollama 缓存",
                "端口监控",
            ],
        )
        self.assertLess(texts.index("HuggingFace 缓存"), texts.index("端口监控"))
        self.assertLess(texts.index("Ollama 缓存"), texts.index("端口监控"))
        self.assertIs(window.tabs.widget(2), window.hf_cache)
        self.assertIs(window.tabs.widget(3), window.ollama_cache)
        self.assertIs(window.tabs.widget(4), window.port_monitor)
        self.assertIs(window.tabs.currentWidget(), window.overview_tab)

    def test_timers_pause_when_hidden_or_minimized_and_resume(self) -> None:
        window = self.window
        window.show()
        self.app.processEvents()
        self._wait_idle()
        self.assertTrue(window.timer.isActive())
        self.assertEqual(window.timer.interval(), app_module.DEFAULT_REFRESH_INTERVAL_MS)

        window.tabs.setCurrentWidget(window.port_monitor)
        self.app.processEvents()
        self.assertTrue(window.port_monitor._timer.isActive())
        self.assertFalse(window.config_center._timer.isActive())
        self.assertFalse(window.environment_center._timer.isActive())

        window.hide()
        self.app.processEvents()
        self.assertTrue(window.timer.isActive())
        self.assertEqual(
            window.timer.interval(), app_module.BACKGROUND_REFRESH_INTERVAL_MS
        )
        self.assertFalse(window.port_monitor._timer.isActive())
        self.assertFalse(window.config_center._timer.isActive())
        self.assertFalse(window.environment_center._timer.isActive())

        window.show()
        self.app.processEvents()
        self.assertEqual(window.timer.interval(), app_module.DEFAULT_REFRESH_INTERVAL_MS)
        self.assertTrue(window.port_monitor._timer.isActive())
        self._wait_idle()

        window.showMinimized()
        self.app.processEvents()
        self.assertTrue(window.isMinimized())
        self.assertEqual(
            window.timer.interval(), app_module.BACKGROUND_REFRESH_INTERVAL_MS
        )
        self.assertFalse(window.port_monitor._timer.isActive())

        window.showNormal()
        self.app.processEvents()
        self.assertFalse(window.isMinimized())
        self.assertEqual(window.timer.interval(), app_module.DEFAULT_REFRESH_INTERVAL_MS)
        self.assertTrue(window.port_monitor._timer.isActive())
        self._wait_idle()

        window.set_auto_refresh(False)
        self.assertFalse(window.timer.isActive())
        window.hide()
        window.show()
        self.app.processEvents()
        self.assertFalse(window.timer.isActive())
        window.set_auto_refresh(True)
        self.assertTrue(window.timer.isActive())
        self.assertEqual(window.timer.interval(), app_module.DEFAULT_REFRESH_INTERVAL_MS)
        self._wait_idle()

    def test_periodic_refresh_does_not_rescan_independent_tabs(self) -> None:
        window = self.window
        window.show()
        self.app.processEvents()
        self._wait_idle()
        cases = (
            (window.port_monitor, "refresh_ports"),
            (window.config_center, "refresh_scan"),
            (window.environment_center, "refresh_scan"),
            (window.hf_cache, "refresh_cache"),
            (window.ollama_cache, "refresh_cache"),
            (window.tool_guide, "refresh_guides"),
        )
        for widget, method_name in cases:
            window.tabs.setCurrentWidget(widget)
            self.app.processEvents()
            self._wait_idle()
            # Let any background cache work triggered by the tab switch drain.
            deadline = time.monotonic() + 3.0
            while (
                time.monotonic() < deadline
                and getattr(widget, "_scan_in_flight", False)
            ):
                self.app.processEvents()
                time.sleep(0.005)
            with mock.patch.object(widget, method_name) as refresh:
                window._refresh_visible(periodic=True)
                refresh.assert_not_called()
                window._refresh_visible()
                refresh.assert_called_once_with(manual=False)
            self.app.processEvents()

    def test_ports_only_collected_when_process_tab_visible(self) -> None:
        window = self.window
        calls: list[bool] = []
        window.scan_requested.connect(
            lambda _scan_id, include_ports: calls.append(bool(include_ports))
        )
        window.show()
        self.app.processEvents()
        window.tabs.setCurrentWidget(window.process_tab)
        self.app.processEvents()
        self._wait_idle()
        self.assertTrue(calls)
        self.assertTrue(calls[-1])

        window.tabs.setCurrentWidget(window.overview_tab)
        self.app.processEvents()
        calls.clear()
        window.refresh()
        self._wait_idle()
        self.assertEqual(calls, [False])

        window.hide()
        self.app.processEvents()
        calls.clear()
        window.refresh()
        self._wait_idle()
        self.assertEqual(calls, [False])

    def test_monitor_own_process_is_appended_to_process_list(self) -> None:
        window = self.window
        self_pid = os.getpid()
        self_row = ProcessRow(
            pid=self_pid,
            ppid=999001,  # stays top-level even if its parent is listed too
            name="AI Process Monitor",
            command="/Applications/AI Process Monitor.app/Contents/MacOS/AI Process Monitor",
            cpu=1.5,
            memory_mb=88.0,
            started="2026-12-19 10:00:00",
            status="running",
            ai_related=False,
        )
        ai_row = ProcessRow(
            pid=999001,
            ppid=1,
            name="node",
            command="node /opt/opencode/bin/opencode",
            cpu=5.0,
            memory_mb=120.0,
            started="2026-12-19 10:01:00",
            status="running",
            ai_related=True,
            category="OpenCode",
            root_pid=999001,
            is_root=True,
            total_cpu=5.0,
            total_memory_mb=120.0,
        )
        window.show()
        self.app.processEvents()
        self._wait_idle()
        with mock.patch.object(
            app_module, "collect_processes", return_value=[self_row, ai_row]
        ):
            window.refresh()
            self._wait_idle()
            window.tabs.setCurrentWidget(window.process_tab)
            self.app.processEvents()
            self._wait_idle()

        self.assertEqual([r.pid for r in window.last_rows], [999001, self_pid])
        self.assertEqual(window.last_rows[1].category, "监控自身")
        self.assertEqual(window.last_rows[1].root_pid, self_pid)
        self.assertFalse(window.last_rows[1].ai_related)
        self.assertEqual(self_row.category, "")

        def find_items() -> dict[int, list]:
            found: dict[int, list] = {}

            def walk(item) -> None:
                pid = item.data(0, Qt.ItemDataRole.UserRole)
                found.setdefault(pid, []).append(item)
                for i in range(item.childCount()):
                    walk(item.child(i))

            for i in range(window.tree.topLevelItemCount()):
                walk(window.tree.topLevelItem(i))
            return found

        items = find_items()
        self.assertIn(self_pid, items)
        self_item = items[self_pid][0]
        self.assertIsNone(self_item.parent())
        self.assertEqual(self_item.text(3), "监控自身")
        self.assertEqual(self_item.text(5), "1.5")
        self.assertEqual(self_item.text(6), "88.0")
        self.assertEqual(self_item.text(14), self_row.command)
        self.assertTrue(window.ai_only.isChecked())
        self.assertNotIn(self_pid, [r.pid for r in window.all_rows if r.ai_related])

        # Switching to all processes must not duplicate the monitor row.
        window.ai_only.setChecked(False)
        self.app.processEvents()
        items = find_items()
        self.assertEqual(len(items[self_pid]), 1)
        self.assertEqual(len(window.last_rows), 2)

    def test_all_tab_order_is_preserved_and_self_profile_lives_in_about(self) -> None:
        window = self.window
        texts = [window.tabs.tabText(i) for i in range(window.tabs.count())]
        self.assertEqual(
            texts,
            [
                "AI 总览", "进程监控", "HuggingFace 缓存", "Ollama 缓存",
                "端口监控", "Agent 会话", "后台服务", "配置中心", "环境配置",
                "使用指南", "设置", "说明",
            ],
        )
        self.assertIs(
            window.tabs.widget(texts.index("使用指南")), window.tool_guide
        )
        self.assertIs(window.tabs.widget(texts.index("设置")), window.settings_tab)
        for attr in (
            "self_profile_cpu", "self_profile_rss", "self_profile_threads",
            "self_profile_processes", "self_profile_scan_last",
            "self_profile_scan_avg", "self_profile_scan_p95",
            "self_profile_sqlite", "self_profile_stages",
        ):
            self.assertTrue(hasattr(window, attr), attr)

        snapshot = SelfProfileSnapshot(
            observed_at=time.time(),
            cpu_percent=12.5,
            rss_mb=64.0,
            process_threads=7,
            background_threads=2,
            scan_count=4,
            scan_error_count=1,
            last_scan_ms=15.0,
            avg_scan_ms=20.0,
            p95_scan_ms=30.0,
            last_process_count=123,
            sqlite_writes=5,
            sqlite_ms=2.5,
            stages=(
                StageProfile("collector", 4, 3.0, 4.0, 5.0),
                StageProfile("ui.refresh", 4, 1.5, 2.0, 2.5),
            ),
        )
        fake_profiler = SimpleNamespace(snapshot=lambda: snapshot)
        with mock.patch.object(
            app_module, "get_profiler", return_value=fake_profiler
        ):
            window.refresh_self_profile()
        self.assertEqual(window.self_profile_cpu.text(), "12.5%")
        self.assertEqual(window.self_profile_rss.text(), "64.0 MB")
        self.assertEqual(window.self_profile_threads.text(), "7 / 2")
        self.assertEqual(window.self_profile_processes.text(), "123")
        self.assertEqual(window.self_profile_scan_last.text(), "15.0 ms")
        self.assertEqual(window.self_profile_scan_avg.text(), "20.0 ms（4 次）")
        self.assertEqual(window.self_profile_scan_p95.text(), "30.0 ms")
        self.assertEqual(window.self_profile_sqlite.text(), "5 次 / 2.5 ms")
        stages_text = window.self_profile_stages.text()
        self.assertIn("进程采集 3.0 / 4.0 / 5.0 ms", stages_text)
        self.assertIn("UI 刷新 1.5 / 2.0 / 2.5 ms", stages_text)

    def test_auto_refresh_coalesces_duplicate_triggers_and_requests(self) -> None:
        window = self.window
        window.show()
        self.app.processEvents()
        self._wait_idle()
        calls: list[tuple[int, bool]] = []
        window.scan_requested.connect(
            lambda scan_id, include_ports: calls.append((scan_id, include_ports))
        )

        # A trigger right after a completed scan with the same port mode is
        # coalesced instead of starting another background scan.
        window._last_scan_started_at = time.monotonic()
        window._last_scan_finished_at = time.monotonic()
        window._request_auto_refresh()
        window._request_auto_refresh()
        self.app.processEvents()
        self.assertFalse(window._scan_in_flight)
        self.assertEqual(calls, [])

        window._last_scan_started_at = 0.0
        window._last_scan_finished_at = 0.0
        window._request_auto_refresh()
        window._request_auto_refresh()
        window._request_auto_refresh()
        self.assertFalse(window._rescan_pending)
        self._wait_idle()
        self.assertEqual(len(calls), 1)

        # A different port-enrichment requirement during an in-flight scan
        # queues exactly one follow-up scan.
        window._scan_in_flight = True
        window._rescan_pending = False
        window._last_scan_include_ports = False
        original_current = window.tabs.currentWidget()
        try:
            window.tabs.setCurrentWidget(window.process_tab)
            self.app.processEvents()
            # _on_tab_changed already requested the follow-up; explicit
            # duplicate calls must not add another pending scan.
            window._request_auto_refresh()
            self.assertTrue(window._rescan_pending)
        finally:
            window._scan_in_flight = False
            window._rescan_pending = False
            window.tabs.setCurrentWidget(original_current)
            self.app.processEvents()

    def test_activation_change_triggers_coalesced_refresh(self) -> None:
        window = self.window
        window.show()
        self.app.processEvents()
        self._wait_idle()
        calls: list[tuple[int, bool]] = []
        window.scan_requested.connect(
            lambda scan_id, include_ports: calls.append((scan_id, include_ports))
        )

        # Becoming active (e.g. Cmd-Tab / Dock click) requests a scan even
        # though no show or window-state event fired.
        window._last_scan_started_at = 0.0
        window._last_scan_finished_at = 0.0
        with mock.patch.object(window, "isActiveWindow", return_value=True):
            QApplication.sendEvent(window, QEvent(QEvent.Type.ActivationChange))
        self.app.processEvents()
        self._wait_idle()
        self.assertEqual(len(calls), 1)

        # An inactive window ignores the same event.
        calls.clear()
        window._last_scan_started_at = 0.0
        window._last_scan_finished_at = 0.0
        with mock.patch.object(window, "isActiveWindow", return_value=False):
            QApplication.sendEvent(window, QEvent(QEvent.Type.ActivationChange))
        self.app.processEvents()
        self._wait_idle()
        self.assertEqual(calls, [])

        # Hidden windows do not scan on activation either.
        window.hide()
        self.app.processEvents()
        calls.clear()
        window._last_scan_started_at = 0.0
        window._last_scan_finished_at = 0.0
        with mock.patch.object(window, "isActiveWindow", return_value=True):
            QApplication.sendEvent(window, QEvent(QEvent.Type.ActivationChange))
        self.app.processEvents()
        self._wait_idle()
        self.assertEqual(calls, [])

    def test_background_mode_skips_ui_rebuilds_but_keeps_tracking(self) -> None:
        window = self.window
        window.show()
        self.app.processEvents()
        self._wait_idle()
        window.hide()
        self.app.processEvents()
        self.assertTrue(window._is_background_mode())

        with mock.patch.object(window, "_update_summary_and_status") as summary, \
                mock.patch.object(window, "_refresh_visible") as refresh_visible, \
                mock.patch.object(
                    window.tracker, "update", wraps=window.tracker.update
                ) as tracker_update, \
                mock.patch.object(
                    window.tracker,
                    "sample_resources",
                    wraps=window.tracker.sample_resources,
                ) as tracker_sample:
            window.refresh()
            self._wait_idle()
            tracker_update.assert_called_once()
            tracker_sample.assert_called_once()
            summary.assert_not_called()
            refresh_visible.assert_not_called()
        self.assertFalse(window._last_scan_include_ports)
        self.assertNotEqual(window._last_updated_at, "--:--:--")
        self.assertIsNone(window._last_error)

        # Restoring the window immediately refreshes visible summaries and
        # triggers the visible-tab path again.
        with mock.patch.object(
            window, "_update_summary_and_status",
            wraps=window._update_summary_and_status,
        ) as summary, mock.patch.object(
            window, "_refresh_visible", wraps=window._refresh_visible
        ) as refresh_visible:
            window.show()
            self.app.processEvents()
            self._wait_idle()
            self.assertGreaterEqual(summary.call_count, 1)
            self.assertGreaterEqual(refresh_visible.call_count, 1)
        self.assertEqual(
            window.timer.interval(), app_module.DEFAULT_REFRESH_INTERVAL_MS
        )

    def test_process_detail_refreshes_slow_fields_before_dialog(self) -> None:
        window = self.window
        row = SimpleNamespace(pid=4242)
        with mock.patch.object(
            app_module, "refresh_process_row_details"
        ) as refresh_detail, mock.patch.object(
            app_module, "ProcessDetailDialog"
        ) as dialog_cls:
            window._show_process_detail(row)
        refresh_detail.assert_called_once_with(row)
        dialog_cls.assert_called_once()
        dialog_cls.return_value.exec.assert_called_once()

    def test_persist_self_profile_never_raises_and_cleanup_stops_timers(self) -> None:
        window = self.window
        self.assertTrue(window._profile_flush_timer.isActive())
        with mock.patch.object(
            window.tracker,
            "record_self_profile",
            side_effect=RuntimeError("db error"),
        ):
            window._persist_self_profile()

        with mock.patch.object(window, "_persist_self_profile") as persist:
            window._cleanup()
            persist.assert_called_once_with()
        self.assertFalse(window._profile_flush_timer.isActive())
        self.assertFalse(window.timer.isActive())
        self.assertFalse(window._scan_thread.isRunning())

    def test_language_switches_live_and_persists(self) -> None:
        self.addCleanup(i18n.set_language, "zh", retranslate=False)
        window = self.window
        self.assertEqual(i18n.current_language(), "zh")
        combo = window.settings_language_combo
        self.assertEqual(
            [combo.itemData(i) for i in range(combo.count())], ["zh", "en"]
        )
        self.assertEqual(combo.currentData(), "zh")
        self.assertEqual(window.tabs.tabText(0), "AI 总览")
        self.assertEqual(window.tabs.tabText(9), "使用指南")
        self.assertEqual(window.tabs.tabText(10), "设置")

        combo.setCurrentIndex(combo.findData("en"))
        self.app.processEvents()
        self.assertEqual(i18n.current_language(), "en")
        self.assertEqual(window.tabs.tabText(0), "AI Overview")
        self.assertEqual(window.tabs.tabText(9), "Usage Guide")
        self.assertEqual(window.tabs.tabText(10), "Settings")
        self.assertEqual(combo.currentText(), "English")
        self.assertEqual(
            combo.itemText(combo.findData("zh")), "Simplified Chinese"
        )
        self.assertEqual(self._stored_setting("ui/language"), "en")
        self.assertEqual(self._collect_cjk_texts(window), {})

        combo.setCurrentIndex(combo.findData("zh"))
        self.app.processEvents()
        self.assertEqual(i18n.current_language(), "zh")
        self.assertEqual(window.tabs.tabText(0), "AI 总览")
        self.assertEqual(window.tabs.tabText(9), "使用指南")
        self.assertEqual(window.tabs.tabText(10), "设置")
        self.assertEqual(combo.currentText(), "简体中文")
        self.assertEqual(self._stored_setting("ui/language"), "zh")

    def test_tool_guide_tab_language_switches_empty_state(self) -> None:
        self.addCleanup(i18n.set_language, "zh", retranslate=False)
        window = self.window
        guide = window.tool_guide
        self.assertEqual(guide.tool_combo.currentText(), "未检测到已安装的 AI 工具")
        self.assertEqual(guide.status_label.text(), "未检测到已安装的 AI 工具")
        self.assertFalse(guide.tool_combo.isEnabled())

        i18n.set_language("en")
        self.app.processEvents()
        self.assertEqual(guide.title_label.text(), "Usage Guide")
        self.assertEqual(guide.refresh_btn.text(), "Rescan")
        self.assertEqual(
            guide.tool_combo.currentText(), "No installed AI tools detected"
        )
        self.assertEqual(guide.status_label.text(), "No installed AI tools detected")
        self.assertFalse(guide.tool_combo.isEnabled())
        self.assertEqual(self._collect_cjk_texts(guide), {})

        i18n.set_language("zh")
        self.app.processEvents()
        self.assertEqual(guide.title_label.text(), "使用指南")
        self.assertEqual(guide.refresh_btn.text(), "重新检测")
        self.assertEqual(guide.tool_combo.currentText(), "未检测到已安装的 AI 工具")

    def test_windows_about_safety_text_translates_to_english(self) -> None:
        self.addCleanup(i18n.set_language, "zh", retranslate=False)
        with mock.patch.object(
            app_module.platform_support, "is_windows", return_value=True
        ), mock.patch.object(
            app_module.platform_support, "is_macos", return_value=False
        ), mock.patch.object(
            app_module.platform_support, "app_data_dir", return_value=self.root
        ):
            window = app_module.MainWindow()
            self.addCleanup(self._close_window, window)
            i18n.set_language("en")
            self.app.processEvents()
            self.assertEqual(self._collect_cjk_texts(window), {})

    def test_i18n_preserves_user_data_and_plain_text_edits(self) -> None:
        self.addCleanup(i18n.set_language, "zh", retranslate=False)
        from PySide6.QtWidgets import QPlainTextEdit

        user_values = [
            "a、b，c；d：e（f）？",
            "path/项目（草稿）/file.txt",
            "PID {0}  ·  {1}",
            "{0}：{1}",
            "{0}、{1}",
            "{0}（{1}）",
        ]
        i18n.set_language("en", retranslate=False)
        for value in user_values:
            self.assertEqual(i18n.translate(value), value)
        html_value = '<span style="color:#2563EB;">用户、数据：值（x）</span>'
        self.assertEqual(i18n.translate(html_value), html_value)
        user_path = "/tmp/项目、a：b（c）"
        self.assertEqual(
            i18n.translate("{0}\n已删除，可从历史版本恢复").format(user_path),
            f"{user_path}\nDeleted; can be restored from version history",
        )

        i18n.set_language("zh", retranslate=False)
        editor = QPlainTextEdit()
        editor.setPlainText(user_path)
        i18n.set_language("en")
        self.assertEqual(editor.toPlainText(), user_path)
        i18n.set_language("zh")
        self.assertEqual(editor.toPlainText(), user_path)

        # Application-owned placeholder text still translates, but a direct
        # setPlainText (user edit) must clear its remembered source.
        source = "[文件已删除] 请切换到「历史版本」标签页恢复历史备份。"
        i18n.set_plain_text_source(editor, source)
        self.assertEqual(editor.toPlainText(), source)
        i18n.set_language("en")
        self.assertEqual(
            editor.toPlainText(),
            '[File deleted] Switch to the "Version history" tab to restore a backup.',
        )
        editor.setPlainText(user_path)
        i18n.set_language("zh")
        self.assertEqual(editor.toPlainText(), user_path)

    def test_language_switch_restores_dynamic_environment_and_port_views(self) -> None:
        self.addCleanup(i18n.set_language, "zh", retranslate=False)
        from ai_monitor.environment_center import build_items
        from ai_monitor.env_sources import ScanNote, SourceRecord, SourceScan
        import ai_monitor.environment_center_ui as env_ui
        from ai_monitor.port_monitor import PortEntry, PortSnapshot

        window = self.window
        env = window.environment_center
        scan = SourceScan(records=[
            SourceRecord(
                "HTTP_PROXY", "http://process:7897", "process",
                "当前进程环境", order=0,
            ),
            SourceRecord(
                "HTTP_PROXY", "http://file:7897", "shell", "Shell 配置",
                path=str(self.root / ".zshrc"), line=3, order=12,
            ),
            SourceRecord(
                "PIP_INDEX_URL", "https://pypi.example/simple", "tool",
                "pip 配置", path=str(self.root / "pip.conf"), line=2, order=20,
            ),
        ])
        items = build_items(scan)
        snapshot = SimpleNamespace(
            items=items,
            files=[str(self.root / ".zshrc")],
            notes=[ScanNote(str(self.root / ".zshrc"), "读取失败：Permission denied", "warn")],
            process_variables=3,
            scanned_at=1.0,
            conflict_count=sum(item.conflict for item in items),
            duplicate_count=sum(
                item.duplicate and not item.conflict for item in items
            ),
            sensitive_count=sum(item.sensitive for item in items),
        )
        with mock.patch.object(env_ui, "collect_environment", return_value=snapshot):
            env.refresh_scan(manual=True)
        self.app.processEvents()
        self.assertIn("解析提示：", env.scan_note.text())

        port = window.port_monitor
        port._timer.stop()
        entries = [
            PortEntry(
                port=8000, protocol="TCP", address="127.0.0.1", family="IPv4",
                pid=100, process_name="node", exe="/usr/local/bin/node",
                command="node app.js", started="2026-12-19 10:00:00",
                username="daniel", state="LISTEN",
            ),
            PortEntry(
                port=5353, protocol="UDP", address="*", family="IPv4",
                pid=200, process_name="python", exe="/usr/bin/python",
                command="python app.py", started="2026-12-19 10:01:00",
                username="daniel", state="",
            ),
        ]
        port.apply_snapshot(PortSnapshot(
            entries=entries,
            notes=["lsof 读取超时，已回退到 psutil。"],
            source="lsof", elapsed_ms=12,
        ))
        port.search.setText("8000")
        self.app.processEvents()

        combo = window.settings_language_combo
        combo.setCurrentIndex(combo.findData("en"))
        self.app.processEvents()
        pip_row = next(
            row for row in range(env.table.rowCount())
            if env.table.item(row, 0).text() == "PIP_INDEX_URL"
        )
        self.assertEqual(
            env.table.item(pip_row, 3).text(), "pip configuration · pip.conf"
        )
        env.table.selectRow(pip_row)
        self.app.processEvents()
        self.assertEqual(
            env.meta_labels["来源"].text(), "pip configuration · pip.conf"
        )
        self.assertIn("Read failed: Permission denied", env.scan_note.text())
        self.assertEqual(
            env.list_note.text().split(" · ")[0], "2 items"
        )
        self.assertIn("Port 8000 used by node (PID 100)", port.reverse_note.text())
        port._reset_filters()
        self.app.processEvents()
        udp_row = next(
            row for row in range(port.table.rowCount())
            if port.table.item(row, 1).text() == "UDP"
        )
        self.assertEqual(
            port.table.item(udp_row, 1).toolTip(), "UDP · Local bind"
        )
        port.search.setText("8000")
        self.app.processEvents()
        self.assertIn("Note: lsof read timed out; fell back to psutil.", port.scan_note.text())
        self.assertTrue(port.list_note.text().startswith("Showing 1 items"))

        combo.setCurrentIndex(combo.findData("zh"))
        self.app.processEvents()
        pip_row = next(
            row for row in range(env.table.rowCount())
            if env.table.item(row, 0).text() == "PIP_INDEX_URL"
        )
        self.assertEqual(
            env.table.item(pip_row, 3).text(), "pip 配置 · pip.conf"
        )
        env.table.selectRow(pip_row)
        self.app.processEvents()
        self.assertEqual(env.meta_labels["来源"].text(), "pip 配置 · pip.conf")
        self.assertIn("解析提示：", env.scan_note.text())
        self.assertEqual(env.list_note.text().split(" · ")[0], "共 2 项")
        self.assertIn("端口 8000 被 node (PID 100) 占用", port.reverse_note.text())
        port._reset_filters()
        self.app.processEvents()
        udp_row = next(
            row for row in range(port.table.rowCount())
            if port.table.item(row, 1).text() == "UDP"
        )
        self.assertEqual(
            port.table.item(udp_row, 1).toolTip(), "UDP · 本地绑定"
        )
        self.assertIn("提示：lsof 读取超时，已回退到 psutil。", port.scan_note.text())

    def test_language_switch_restores_hf_dynamic_texts_and_errors(self) -> None:
        self.addCleanup(i18n.set_language, "zh", retranslate=False)
        from ai_monitor.hf_cache_monitor import (
            CachedFile, CachedRepo, CachedRevision, HFCacheSnapshot, OnlineRepo,
        )
        import ai_monitor.hf_cache_ui as hf_ui

        window = self.window
        hf = window.hf_cache
        repo_path = self.root / "models--org--demo"
        repo_path.mkdir()
        revision = CachedRevision(
            commit_hash="b" * 40,
            refs=(),
            size_bytes=2,
            last_modified=1_700_000_000,
            files=(CachedFile("config.json", 2),),
        )
        user_repo_id = "org/项目、repo"
        repo = CachedRepo(
            repo_id=user_repo_id,
            repo_type="dataset",
            repo_path=repo_path,
            size_bytes=2,
            file_count=1,
            revisions=(revision,),
            last_modified=1_700_000_000,
            last_accessed=1_700_000_000,
        )
        snapshot = HFCacheSnapshot(
            cache_dir=repo_path,
            repos=(repo,),
            total_bytes=2,
            incomplete_files=(),
            warnings=(
                "拒绝删除缓存目录之外的路径：/tmp/a",
                "拒绝删除缓存目录之外的路径：/tmp/b",
            ),
            exists=True,
            scanned_at=1_700_000_000,
        )
        hf.apply_cache_snapshot(snapshot)
        hf._apply_online_results(
            [OnlineRepo(
                repo_id="org/online", repo_type="dataset", downloads=5,
                likes=2, pipeline_tag="", tags=(), last_modified=None,
                gated=False, private=False, author="", size_bytes=2,
            )],
            "llama", "all", "",
        )
        self.app.processEvents()
        self.assertIn("拒绝删除缓存目录之外的路径", hf.scan_note.text())
        self.assertIn("未标记分支", hf.revision_combo.itemText(0))

        combo = window.settings_language_combo
        combo.setCurrentIndex(combo.findData("en"))
        self.app.processEvents()
        self.assertEqual(hf.table.item(0, 0).text(), user_repo_id)
        self.assertEqual(hf.table.item(0, 1).text(), "Dataset")
        self.assertEqual(hf.table.item(0, 1).toolTip(), "Dataset (dataset)")
        self.assertIn("Dataset repo · Last modified", hf.detail_subtitle.text())
        self.assertEqual(hf.revision_combo.itemText(0), "bbbbbbbb · Untagged")
        self.assertIn(
            "Untagged", hf.revision_combo.itemData(0, Qt.ItemDataRole.ToolTipRole)
        )
        self.assertIn("Refusing to delete a path outside the cache directory", hf.scan_note.text())
        self.assertIn("; ", hf.scan_note.text())
        self.assertNotIn("；", hf.scan_note.text())
        self.assertIn("Keyword \"llama\"", hf.online_note.text())
        self.assertIn("Datasets 1", hf.online_note.text())
        self.assertEqual(
            hf.online_subtitle.text(), "Dataset · Unknown author"
        )
        task_index = hf.task_combo.findData("text-generation")
        self.assertEqual(
            hf.task_combo.itemData(task_index, Qt.ItemDataRole.ToolTipRole),
            "Task tags: text-generation",
        )
        hf._delete_request_id = 5
        hf._delete_tasks = {}
        hf._deleting = True
        hf._on_delete_done(
            5, hf_ui._TaskError("权限不足，无法删除缓存：denied")
        )
        self.app.processEvents()
        self.assertEqual(
            hf.action_note.text(),
            "Delete failed: Permission denied; cannot delete cache: denied",
        )
        hf._deleting = True
        hf._on_delete_done(5, hf_ui._TaskError("自定义错误"))
        self.app.processEvents()
        self.assertEqual(hf.action_note.text(), "Delete failed: 自定义错误")

        combo.setCurrentIndex(combo.findData("zh"))
        self.app.processEvents()
        self.assertEqual(hf.table.item(0, 0).text(), user_repo_id)
        self.assertEqual(hf.table.item(0, 1).text(), "数据集")
        self.assertEqual(hf.table.item(0, 1).toolTip(), "数据集（dataset）")
        self.assertIn("数据集仓库 · 最近修改", hf.detail_subtitle.text())
        self.assertEqual(hf.revision_combo.itemText(0), "bbbbbbbb · 未标记分支")
        self.assertIn(
            "未标记分支",
            hf.revision_combo.itemData(0, Qt.ItemDataRole.ToolTipRole),
        )
        self.assertIn("拒绝删除缓存目录之外的路径", hf.scan_note.text())
        self.assertIn("；", hf.scan_note.text())
        self.assertIn("关键词「llama」", hf.online_note.text())
        self.assertEqual(hf.online_subtitle.text(), "数据集 · 未知作者")
        self.assertEqual(
            hf.task_combo.itemData(task_index, Qt.ItemDataRole.ToolTipRole),
            "任务标签：text-generation",
        )
        self.assertEqual(hf.action_note.text(), "删除失败：自定义错误")

    def test_language_switch_restores_ollama_dynamic_texts_and_errors(self) -> None:
        self.addCleanup(i18n.set_language, "zh", retranslate=False)
        import json
        from ai_monitor.ollama_cache_monitor import scan_ollama_cache

        window = self.window
        ollama = window.ollama_cache
        root = self.root / "ollama-models"
        blobs = root / "blobs"
        blobs.mkdir(parents=True)

        def write_blob(character: str, size: int, *, partial: bool = False) -> None:
            suffix = "-partial" if partial else ""
            (blobs / f"sha256-{character * 64}{suffix}").write_bytes(b"x" * size)

        def write_manifest(relative: str, payload) -> None:
            path = root / "manifests" / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(payload, str):
                path.write_text(payload, encoding="utf-8")
            else:
                path.write_text(json.dumps(payload), encoding="utf-8")

        write_blob("a", 10)
        write_blob("b", 20)
        write_manifest(
            "registry.ollama.ai/library/complete/latest",
            {
                "config": {
                    "mediaType": "application/vnd.ollama.image.config",
                    "digest": f"sha256:{'a' * 64}",
                    "size": 10,
                },
                "layers": [{
                    "mediaType": "application/vnd.ollama.image.model",
                    "digest": f"sha256:{'b' * 64}",
                    "size": 20,
                }],
            },
        )
        write_blob("d", 31)
        write_manifest(
            "registry.ollama.ai/library/bad-size/q4",
            {
                "layers": [{
                    "mediaType": "application/vnd.ollama.image.model",
                    "digest": f"sha256:{'d' * 64}",
                    "size": 40,
                }],
            },
        )
        write_blob("f", 7, partial=True)
        write_manifest(
            "registry.ollama.ai/library/partial-model/7b",
            {
                "config": {
                    "mediaType": "application/vnd.ollama.image.config",
                    "digest": f"sha256:{'f' * 64}",
                    "size": 60,
                },
                "layers": [{
                    "mediaType": "application/vnd.ollama.image.model",
                    "digest": f"sha256:{'e' * 64}",
                    "size": 50,
                }],
            },
        )
        write_manifest(
            "registry.ollama.ai/library/corrupt/latest", "{broken"
        )
        write_blob("g", 5)

        snapshot = scan_ollama_cache(root)
        ollama.apply_cache_snapshot(snapshot)
        self.app.processEvents()
        self.assertEqual(ollama.card_models.title.text(), "模型")
        self.assertEqual(ollama.sub_tabs.tabText(0), "模型缓存")
        self.assertEqual(ollama.table.horizontalHeaderItem(1).text(), "标签")
        self.assertIn("共 3 个模型", ollama.list_note.text())
        self.assertIn("提示：", ollama.scan_note.text())
        self.assertIn("无法解析模型清单", ollama.scan_note.text())

        def select_model(model_id: str) -> None:
            row = next(
                row for row in range(ollama.table.rowCount())
                if ollama.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
                == model_id
            )
            ollama.table.selectRow(row)
            self.app.processEvents()

        select_model("registry.ollama.ai/library/complete:latest")
        self.assertEqual(ollama.detail_title.text(), "complete:latest")
        self.assertIn("来源：registry.ollama.ai/library", ollama.detail_subtitle.text())
        self.assertEqual(ollama.layers_table.item(0, 0).text(), "配置")
        self.assertEqual(ollama.meta_labels["状态"].text(), "完整")
        self.assertEqual(ollama.delete_model_btn.text(), "删除模型")
        self.assertIn("独占 Blob", ollama.delete_model_btn.toolTip())
        select_model("registry.ollama.ai/library/partial-model:7b")
        self.assertEqual(ollama.meta_labels["状态"].text(), "缺少分片")
        self.assertEqual(ollama.layers_table.item(0, 3).text(), "未完成")
        self.assertEqual(ollama.layers_table.item(1, 3).text(), "缺失")

        combo = window.settings_language_combo
        combo.setCurrentIndex(combo.findData("en"))
        self.app.processEvents()
        self.assertEqual(ollama.card_models.title.text(), "Model")
        self.assertEqual(ollama.sub_tabs.tabText(0), "Model cache")
        self.assertEqual(ollama.table.horizontalHeaderItem(1).text(), "Tag")
        self.assertIn("models", ollama.list_note.text())
        self.assertIn("Unable to parse model manifest", ollama.scan_note.text())
        self.assertIn("Note: ", ollama.scan_note.text())
        self.assertEqual(ollama.meta_labels["状态"].text(), "Missing layers")
        self.assertEqual(ollama.layers_table.item(0, 3).text(), "Incomplete")
        self.assertEqual(ollama.layers_table.item(1, 3).text(), "Missing")
        select_model("registry.ollama.ai/library/complete:latest")
        self.assertIn("Source: registry.ollama.ai/library", ollama.detail_subtitle.text())
        self.assertEqual(ollama.layers_table.item(0, 0).text(), "Config")
        self.assertEqual(ollama.meta_labels["状态"].text(), "Complete")
        self.assertEqual(ollama.delete_model_btn.text(), "Delete model")
        self.assertIn("exclusive blobs", ollama.delete_model_btn.toolTip())
        self.assertEqual(self._collect_cjk_texts(ollama), {})

        # An error note must survive live language switches.
        ollama._show_scan_error("boom")
        self.assertEqual(ollama.scan_note.text(), "Scan failed: boom")

        combo.setCurrentIndex(combo.findData("zh"))
        self.app.processEvents()
        self.assertEqual(ollama.card_models.title.text(), "模型")
        self.assertEqual(ollama.sub_tabs.tabText(0), "模型缓存")
        self.assertEqual(ollama.scan_note.text(), "扫描失败：boom")
        self.assertEqual(ollama.meta_labels["状态"].text(), "完整")
        self.assertEqual(ollama.layers_table.item(0, 0).text(), "配置")

        # A later successful scan clears the error and restores warnings.
        ollama.apply_cache_snapshot(snapshot)
        self.app.processEvents()
        self.assertIn("提示：", ollama.scan_note.text())
        self.assertIn("无法解析模型清单", ollama.scan_note.text())

    def test_menubar_left_click_shows_main_and_right_click_opens_menu(self) -> None:
        from PySide6.QtWidgets import QSystemTrayIcon

        window = self.window
        controller = window.menubar
        self.assertIsNone(controller._tray.contextMenu())
        reasons = QSystemTrayIcon.ActivationReason

        with mock.patch.object(controller, "show_main") as show_main, \
                mock.patch.object(controller._menu, "popup") as popup:
            controller._on_tray_activated(reasons.Trigger)
            show_main.assert_called_once_with()
            popup.assert_not_called()

            show_main.reset_mock()
            controller._on_tray_activated(reasons.DoubleClick)
            show_main.assert_called_once_with()
            popup.assert_not_called()

            show_main.reset_mock()
            with mock.patch.object(
                menubar_module.QCursor, "pos",
                return_value=QPoint(120, 36),
            ) as cursor_pos:
                controller._on_tray_activated(reasons.Context)
            cursor_pos.assert_called_once_with()
            show_main.assert_not_called()
            popup.assert_called_once_with(QPoint(120, 36))

        # A real left click restores a hidden window and the Dock icon.
        window.hide()
        self.app.processEvents()
        with mock.patch.object(
            menubar_module, "set_dock_icon_visible"
        ) as dock_visible, mock.patch.object(
            menubar_module, "_macos_activate_app"
        ) as activate_app:
            controller._on_tray_activated(reasons.Trigger)
            self.app.processEvents()
        self.assertTrue(window.isVisible())
        dock_visible.assert_called_with(True)
        activate_app.assert_called_once_with()

    def test_language_switch_restores_config_dialogs_and_chrome(self) -> None:
        self.addCleanup(i18n.set_language, "zh", retranslate=False)
        from ai_monitor.config_center import _entry_from_path
        import ai_monitor.config_center_ui as cc_ui

        window = self.window
        home = self.root / "home"
        home.mkdir()
        zsh = home / ".zshrc"
        zsh.write_text("export HTTP_PROXY=http://127.0.0.1:7897\n", encoding="utf-8")
        a = home / "one.yml"
        b = home / "two.yml"
        a.write_text("demo: value\n", encoding="utf-8")
        b.write_text("demo: value\n", encoding="utf-8")
        entries = [
            _entry_from_path(zsh, "Shell 环境配置"),
            _entry_from_path(a, "开发环境配置"),
            _entry_from_path(b, "开发环境配置"),
        ]
        cc = cc_ui.ConfigCenterWidget(store_dir=self.root / "cc_store")
        self.addCleanup(cc.close)
        cc._timer.stop()
        cc._show_refresh_timer.stop()
        cc.store.add_event(
            str(zsh), "修改配置", "外部修改：node、python",
            "内容发生变化（1.0 KB）",
        )
        with mock.patch.object(
            cc_ui, "discover_configs", return_value=entries
        ), mock.patch.object(
            cc_ui, "analyze_workspace",
            wraps=cc_ui.analyze_workspace,
        ):
            cc.refresh_scan(manual=True, force=True)
        self.app.processEvents()
        self.assertIn("内容发生变化", self._config_event_text(cc))

        window.statusBar().showMessage("已向 claude [1001] 发送结束信号", 6000)
        window._update_summary_and_status()
        combo = window.settings_language_combo
        combo.setCurrentIndex(combo.findData("en"))
        self.app.processEvents()
        cc.apply_language()
        self.app.processEvents()
        self.assertIn(
            "External modification: node, python", self._config_event_text(cc)
        )
        cc.select_path(str(zsh))
        self.app.processEvents()
        self.assertEqual(
            cc.meta_labels["类别 / 格式"].text(),
            "Shell environment configuration · Shell",
        )
        status_col = next(
            item.text(5) for item in cc._iter_tree_items()
            if item.data(0, Qt.ItemDataRole.UserRole) == str(zsh)
        )
        self.assertEqual(status_col, "Editable")
        cc.select_path(str(a))
        self.app.processEvents()
        self.assertIn(
            f"Identical content to the following configs (duplicate configuration): {b}",
            cc.analysis_view.toPlainText(),
        )
        self.assertEqual(
            window.statusBar().currentMessage(),
            "Sent terminate signal to claude [1001]",
        )
        self.assertIn("Live monitoring", window.menubar._tray.toolTip())
        self.assertNotIn("监听", window.menubar._tray.toolTip())

        # Dialog dynamic texts follow the same live language listener.
        from ai_monitor.dialogs import (
            KillBatchConfirmDialog, KillConfirmDialog, ProcessDetailDialog,
        )
        row = SimpleNamespace(
            pid=4321, ppid=1, root_pid=4321, name="node、项目",
            command="node app.js", cpu=12.5, memory_mb=256.0,
            vsz_mb=1024.0, idle_seconds=145, total_cpu=13.0,
            total_memory_mb=300.0, started="2026-12-19 10:00:00",
            status="running", category="OpenCode", ai_related=True,
            is_system=False, parent_name="launchd", username="daniel",
            ports="3000", exe="/usr/bin/node", cwd="/tmp/project",
        )
        detail = ProcessDetailDialog(row, refresh_interval_text="2.5 秒")
        self.addCleanup(detail.close)
        confirm = KillConfirmDialog(
            row, force=True, include_children=True, child_count=2,
        )
        self.addCleanup(confirm.close)
        batch = KillBatchConfirmDialog([row], force=True)
        self.addCleanup(batch.close)
        self.assertEqual(detail._pill_label.text(), "●  Running")
        self.assertTrue(
            detail._subtitle_label.text().startswith(
                "PID 4321  ·  OpenCode  ·  Process group main process"
            )
        )
        self.assertIn("2.5 s", detail._hint_label.text())
        self.assertEqual(
            confirm._title_label.text(), "Force kill process tree: node、项目?"
        )
        self.assertEqual(
            batch._title_label.text(), "Force kill process (1 process(es))?"
        )

        combo.setCurrentIndex(combo.findData("zh"))
        self.app.processEvents()
        cc.apply_language()
        self.app.processEvents()
        self.assertIn("外部修改：node、python", self._config_event_text(cc))
        cc.select_path(str(zsh))
        self.app.processEvents()
        self.assertEqual(
            cc.meta_labels["类别 / 格式"].text(), "Shell 环境配置 · Shell"
        )
        cc.select_path(str(a))
        self.app.processEvents()
        self.assertIn(
            f"与以下配置内容完全相同（重复配置）：{b}",
            cc.analysis_view.toPlainText(),
        )
        self.assertEqual(window.statusBar().currentMessage(), "已向 claude [1001] 发送结束信号")
        self.assertIn("实时监控中", window.menubar._tray.toolTip())
        self.assertEqual(detail._pill_label.text(), "●  运行中")
        self.assertTrue(
            detail._subtitle_label.text().startswith(
                "PID 4321  ·  OpenCode  ·  进程组主进程"
            )
        )
        self.assertEqual(
            confirm._title_label.text(), "强制结束进程树：node、项目？"
        )
        self.assertEqual(batch._title_label.text(), "强制结束进程（1 个进程）？")

    def test_diff_dialog_localizes_chrome_without_translating_user_lines(self) -> None:
        self.addCleanup(i18n.set_language, "zh", retranslate=False)
        from ai_monitor.config_center_ui import DiffDialog

        dialog = DiffDialog(
            "版本对比 — {0}".format("应用.yml"),
            "运行中\nsame",
            "运行中\nchanged",
            "历史版本 {0}".format("2026-12-26 10:00:00"),
            "当前内容",
        )
        self.addCleanup(dialog.close)
        empty = DiffDialog("对比", "same", "same")
        self.addCleanup(empty.close)

        self.assertEqual(dialog.windowTitle(), "版本对比 — 应用.yml")
        self.assertIn("--- 历史版本 2026-12-26 10:00:00", dialog.view.toPlainText())
        self.assertIn("+++ 当前内容", dialog.view.toPlainText())
        self.assertIn("两段内容完全相同，没有差异。", empty.view.toPlainText())

        i18n.set_language("en")
        self.app.processEvents()
        self.assertEqual(dialog.windowTitle(), "Version comparison — 应用.yml")
        self.assertEqual(dialog._close_btn.text(), "Close")
        text = dialog.view.toPlainText()
        self.assertIn("--- Version 2026-12-26 10:00:00", text)
        self.assertIn("+++ Current content", text)
        # Diff lines are user data; even text that matches a UI translation
        # key must stay verbatim.
        self.assertIn("运行中", text)
        self.assertNotIn("Running", text)
        self.assertEqual(empty.windowTitle(), "Compare")
        self.assertIn(
            "Both contents are completely identical; no differences.",
            empty.view.toPlainText(),
        )

        i18n.set_language("zh")
        self.app.processEvents()
        self.assertEqual(dialog.windowTitle(), "版本对比 — 应用.yml")
        self.assertEqual(dialog._close_btn.text(), "关闭")
        self.assertIn(
            "--- 历史版本 2026-12-26 10:00:00", dialog.view.toPlainText()
        )
        self.assertIn("运行中", dialog.view.toPlainText())
        self.assertIn("两段内容完全相同，没有差异。", empty.view.toPlainText())

    def test_dialogs_follow_live_theme_switches(self) -> None:
        self.addCleanup(
            lambda: theme.apply_theme(self.app, "light", notify=False)
        )
        from ai_monitor.config_center_ui import DiffDialog
        from ai_monitor.dialogs import ProcessDetailDialog

        row = SimpleNamespace(
            pid=4321, ppid=1, root_pid=4321, name="node", command="node app.js",
            cpu=12.5, memory_mb=256.0, vsz_mb=1024.0, idle_seconds=145,
            total_cpu=13.0, total_memory_mb=300.0, started="2026-12-26 10:00:00",
            status="running", category="OpenCode", ai_related=True,
            is_system=False, parent_name="launchd", username="daniel",
            ports="3000", exe="/usr/bin/node", cwd="/tmp/project",
        )
        detail = ProcessDetailDialog(row)
        self.addCleanup(detail.close)
        diff = DiffDialog("版本对比 — 应用.yml", "a\nb", "a\nc")
        self.addCleanup(diff.close)

        combo = self.window.settings_theme_combo
        combo.setCurrentIndex(combo.findData("dark"))
        self.app.processEvents()
        dark_fg, dark_bg, dark_border = theme.tone("green", "dark")
        self.assertIn(dark_fg, detail._pill_label.styleSheet())
        self.assertIn(dark_bg, detail._pill_label.styleSheet())
        self.assertIn(dark_border, detail._pill_label.styleSheet())
        self.assertIn(
            theme.DARK_PALETTE["SURFACE_EDITOR"], diff.view.styleSheet()
        )
        self.assertIn(theme.DARK_PALETTE["BORDER"], diff.view.styleSheet())

        combo.setCurrentIndex(combo.findData("light"))
        self.app.processEvents()
        light_fg, light_bg, light_border = theme.tone("green", "light")
        self.assertIn(light_fg, detail._pill_label.styleSheet())
        self.assertIn(light_bg, detail._pill_label.styleSheet())
        self.assertIn(light_border, detail._pill_label.styleSheet())
        self.assertIn(
            theme.LIGHT_PALETTE["SURFACE_EDITOR"], diff.view.styleSheet()
        )
        self.assertIn(theme.LIGHT_PALETTE["BORDER"], diff.view.styleSheet())

    @staticmethod
    def _config_event_text(widget) -> str:
        texts = []
        for row in range(widget.events_table.rowCount()):
            item = widget.events_table.item(row, 3)
            if item is not None:
                texts.append(item.text())
        return "\n".join(texts)

    def test_theme_switches_live_between_light_and_dark(self) -> None:
        self.addCleanup(
            lambda: theme.apply_theme(self.app, "light", notify=False)
        )
        window = self.window
        combo = window.settings_theme_combo
        self.assertEqual(theme.current_theme(), "light")
        self.assertEqual(combo.currentData(), "light")
        self.assertIn(theme.LIGHT_PALETTE["STATUS_OK"], window.status_dot.styleSheet())
        self.assertIn(theme.LIGHT_PALETTE["TEXT"], window.about_title.styleSheet())

        combo.setCurrentIndex(combo.findData("dark"))
        self.app.processEvents()
        self.assertEqual(theme.current_theme(), "dark")
        self.assertEqual(self._stored_setting("ui/theme"), "dark")
        self.assertEqual(combo.currentData(), "dark")
        self.assertIn(theme.DARK_PALETTE["BG"], self.app.styleSheet())
        self.assertIn(theme.DARK_PALETTE["STATUS_OK"], window.status_dot.styleSheet())
        self.assertNotIn(
            theme.LIGHT_PALETTE["STATUS_OK"], window.status_dot.styleSheet()
        )
        self.assertIn(theme.DARK_PALETTE["TEXT"], window.about_title.styleSheet())

        combo.setCurrentIndex(combo.findData("light"))
        self.app.processEvents()
        self.assertEqual(theme.current_theme(), "light")
        self.assertEqual(self._stored_setting("ui/theme"), "light")
        self.assertIn(theme.LIGHT_PALETTE["BG"], self.app.styleSheet())
        self.assertIn(theme.LIGHT_PALETTE["STATUS_OK"], window.status_dot.styleSheet())

    def test_settings_controls_sync_both_directions_and_persist(self) -> None:
        window = self.window
        window.show()
        self.app.processEvents()
        self._wait_idle()

        self.assertEqual(window.settings_pause_toggle.isChecked(), window._paused)
        self.assertFalse(window._paused)
        self.assertEqual(
            window.settings_stay_toggle.isChecked(), window.menubar.stay_on_close
        )
        self.assertTrue(window.menubar.stay_on_close)
        self.assertEqual(
            window.settings_refresh_combo.currentData(), window._refresh_interval_ms
        )
        self.assertEqual(window.refresh_interval.currentData(), window._refresh_interval_ms)
        self.assertEqual(
            window.settings_port_auto_toggle.isChecked(),
            window.port_monitor.auto_toggle.isChecked(),
        )
        self.assertEqual(
            window.settings_port_interval_combo.currentData(),
            window.port_monitor._interval_ms,
        )

        # Process refresh interval from the settings page and from the process tab.
        window.settings_refresh_combo.setCurrentIndex(
            window.settings_refresh_combo.findData(5000)
        )
        self.app.processEvents()
        self.assertEqual(window._refresh_interval_ms, 5000)
        self.assertEqual(window.refresh_interval.currentData(), 5000)
        self.assertEqual(window.timer.interval(), 5000)
        self.assertEqual(self._stored_setting("monitor/refresh_interval_ms"), 5000)
        window.refresh_interval.setCurrentIndex(
            window.refresh_interval.findData(10000)
        )
        self.app.processEvents()
        self.assertEqual(window._refresh_interval_ms, 10000)
        self.assertEqual(window.settings_refresh_combo.currentData(), 10000)
        self.assertEqual(window.timer.interval(), 10000)
        self.assertEqual(self._stored_setting("monitor/refresh_interval_ms"), 10000)

        # Pause toggle syncs with the menu bar action and persistence.
        window.settings_pause_toggle.setChecked(True)
        self.app.processEvents()
        self.assertTrue(window._paused)
        self.assertFalse(window.timer.isActive())
        self.assertTrue(window.menubar._a_pause.isChecked())
        self.assertEqual(self._stored_setting("monitor/auto_refresh"), False)
        window.menubar._a_pause.setChecked(False)
        self.app.processEvents()
        self.assertFalse(window._paused)
        self.assertFalse(window.settings_pause_toggle.isChecked())
        self.assertTrue(window.timer.isActive())
        self.assertEqual(self._stored_setting("monitor/auto_refresh"), True)

        # Stay-on-close toggle syncs with the menu bar action.
        window.settings_stay_toggle.setChecked(False)
        self.app.processEvents()
        self.assertFalse(window.menubar.stay_on_close)
        self.assertFalse(window.menubar._a_stay.isChecked())
        self.assertEqual(self._stored_setting("menubar/stay_on_close"), False)
        window.menubar._a_stay.setChecked(True)
        self.app.processEvents()
        self.assertTrue(window.menubar.stay_on_close)
        self.assertTrue(window.settings_stay_toggle.isChecked())
        self.assertEqual(self._stored_setting("menubar/stay_on_close"), True)

        # Port auto refresh and interval sync with the port monitor controls.
        window.settings_port_auto_toggle.setChecked(False)
        self.app.processEvents()
        self.assertFalse(window.port_monitor.auto_toggle.isChecked())
        self.assertFalse(window.port_monitor._timer.isActive())
        self.assertEqual(self._stored_setting("port_monitor/auto_refresh"), False)
        window.port_monitor.auto_toggle.setChecked(True)
        self.app.processEvents()
        self.assertTrue(window.port_monitor.auto_toggle.isChecked())
        self.assertTrue(window.settings_port_auto_toggle.isChecked())
        self.assertEqual(self._stored_setting("port_monitor/auto_refresh"), True)

        window.settings_port_interval_combo.setCurrentIndex(
            window.settings_port_interval_combo.findData(10000)
        )
        self.app.processEvents()
        self.assertEqual(window.port_monitor._interval_ms, 10000)
        self.assertEqual(window.port_monitor.interval_combo.currentData(), 10000)
        self.assertEqual(self._stored_setting("port_monitor/interval_ms"), 10000)
        window.port_monitor.interval_combo.setCurrentIndex(
            window.port_monitor.interval_combo.findData(30000)
        )
        self.app.processEvents()
        self.assertEqual(window.port_monitor._interval_ms, 30000)
        self.assertEqual(window.settings_port_interval_combo.currentData(), 30000)
        self.assertEqual(self._stored_setting("port_monitor/interval_ms"), 30000)

    def test_settings_are_loaded_by_new_window(self) -> None:
        self.addCleanup(
            lambda: theme.apply_theme(self.app, "light", notify=False)
        )
        self.addCleanup(i18n.set_language, "zh", retranslate=False)
        window = self.window
        window.settings_language_combo.setCurrentIndex(
            window.settings_language_combo.findData("en")
        )
        window.settings_theme_combo.setCurrentIndex(
            window.settings_theme_combo.findData("dark")
        )
        window.settings_refresh_combo.setCurrentIndex(
            window.settings_refresh_combo.findData(5000)
        )
        window.settings_pause_toggle.setChecked(True)
        window.settings_stay_toggle.setChecked(False)
        window.settings_port_auto_toggle.setChecked(False)
        window.settings_port_interval_combo.setCurrentIndex(
            window.settings_port_interval_combo.findData(10000)
        )
        self.app.processEvents()
        self._close_window(window)

        # Reset the in-process globals to prove the new window reads settings.
        i18n.set_language("zh", retranslate=False)
        theme.apply_theme(self.app, "light", notify=False)

        second = app_module.MainWindow()
        self.addCleanup(self._close_window, second)
        self.app.processEvents()
        self.assertEqual(i18n.current_language(), "en")
        self.assertEqual(second.tabs.tabText(0), "AI Overview")
        self.assertEqual(second.settings_language_combo.currentData(), "en")
        self.assertEqual(second.settings_language_combo.currentText(), "English")
        self.assertEqual(theme.current_theme(), "dark")
        self.assertEqual(second.settings_theme_combo.currentData(), "dark")
        self.assertEqual(second._refresh_interval_ms, 5000)
        self.assertEqual(second.settings_refresh_combo.currentData(), 5000)
        self.assertTrue(second._paused)
        self.assertTrue(second.settings_pause_toggle.isChecked())
        self.assertFalse(second.timer.isActive())
        self.assertFalse(second.menubar.stay_on_close)
        self.assertFalse(second.settings_stay_toggle.isChecked())
        self.assertFalse(second.port_monitor.auto_toggle.isChecked())
        self.assertFalse(second.settings_port_auto_toggle.isChecked())
        self.assertEqual(second.port_monitor._interval_ms, 10000)
        self.assertEqual(second.settings_port_interval_combo.currentData(), 10000)


class StyledComboBoxPopupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        apply_theme(cls.app, "light")

    def tearDown(self) -> None:
        apply_theme(self.app, "light", notify=False)

    def _combo(self, items: list[str], *, width: int = 160, pos=(80, 80)):
        from ai_monitor.widgets import StyledComboBox

        combo = StyledComboBox()
        combo.addItems(items)
        combo.resize(width, 36)
        combo.move(*pos)
        combo.show()
        self.addCleanup(self._close_combo, combo)
        self.app.processEvents()
        return combo

    @staticmethod
    def _close_combo(combo) -> None:
        try:
            combo.hidePopup()
            combo.close()
        except RuntimeError:
            pass

    @staticmethod
    def _card_geometry(combo):
        container = combo.view().window()
        m = combo.POPUP_SHADOW
        return (
            container,
            container.mapToGlobal(QPoint(m, m)),
            combo.view().size(),
        )

    def test_popup_card_has_margins_and_fits_all_items_below_combo(self) -> None:
        combo = self._combo(["甲", "乙", "丙", "丁"])
        combo.showPopup()
        self.app.processEvents()
        self.app.processEvents()

        view = combo.view()
        container = view.window()
        self.assertIsNot(container, view)
        self.assertTrue(container.isVisible())
        self.assertEqual(container.objectName(), "comboPopup")
        self.assertTrue(
            container.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        )
        self.assertTrue(container.windowFlags() & Qt.WindowType.Popup)
        self.assertTrue(container.windowFlags() & Qt.WindowType.FramelessWindowHint)
        self.assertIsInstance(view.graphicsEffect(), QGraphicsDropShadowEffect)
        margins = container.layout().contentsMargins()
        self.assertEqual(
            (margins.left(), margins.top(), margins.right(), margins.bottom()),
            (combo.POPUP_SHADOW,) * 4,
        )
        # Four rows are fully visible: no clipped list and no scrollbar.
        self.assertFalse(view.verticalScrollBar().isVisible())
        self.assertGreaterEqual(view.viewport().height(), 4 * 32)

        card_tl, card_size = self._card_geometry(combo)[1:]
        combo_tl = combo.mapToGlobal(QPoint(0, 0))
        self.assertEqual(card_tl.x(), combo_tl.x())
        self.assertEqual(card_tl.y(), combo_tl.y() + combo.height() + combo.POPUP_GAP)
        self.assertEqual(card_size.width(), combo.width())
        combo.hidePopup()

    def test_popup_click_selects_item_and_closes(self) -> None:
        combo = self._combo(["甲", "乙", "丙"])
        combo.setCurrentIndex(0)
        combo.showPopup()
        self.app.processEvents()
        view = combo.view()
        rect = view.visualRect(view.model().index(2, 0))
        QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
        self.app.processEvents()
        self.assertEqual(combo.currentIndex(), 2)
        self.assertEqual(combo.currentText(), "丙")
        self.assertFalse(view.window().isVisible())

    def test_scrollable_popup_uses_slim_scrollbar_not_arrow_scrollers(self) -> None:
        combo = self._combo([f"选项 {i}" for i in range(30)])
        combo.setCurrentIndex(20)
        combo.showPopup()
        self.app.processEvents()
        self.app.processEvents()
        view = combo.view()
        container = view.window()
        scrollbar = view.verticalScrollBar()
        self.assertTrue(scrollbar.isVisible())
        self.assertEqual(
            view.verticalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.assertGreater(scrollbar.maximum(), 0)
        self.assertFalse(
            [
                child
                for child in container.findChildren(
                    QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly
                )
                if type(child) is QWidget and child.isVisible()
            ]
        )
        # First open already scrolls the current item into view.
        self.assertTrue(
            view.viewport().rect().contains(
                view.visualRect(view.currentIndex()).center()
            )
        )
        # Scrolling must not let Qt re-enable its arrow scrollers or hide the bar.
        for _ in range(6):
            scrollbar.setValue(scrollbar.value() + 24)
            self.app.processEvents()
        self.assertGreater(scrollbar.value(), 0)
        self.assertTrue(scrollbar.isVisible())
        self.assertEqual(
            view.verticalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.assertFalse(
            [
                child
                for child in container.findChildren(
                    QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly
                )
                if type(child) is QWidget and child.isVisible()
            ]
        )
        combo.hidePopup()

    def test_popup_opens_above_when_no_room_below(self) -> None:
        combo = self._combo(["甲", "乙", "丙"], pos=(80, 690))
        combo.showPopup()
        self.app.processEvents()
        self.app.processEvents()
        card_tl, _ = self._card_geometry(combo)[1:]
        view = combo.view()
        combo_top = combo.mapToGlobal(QPoint(0, 0)).y()
        self.assertEqual(card_tl.y() + view.height(), combo_top - combo.POPUP_GAP)
        combo.hidePopup()

    def test_disabled_or_empty_combo_does_not_open_popup(self) -> None:
        disabled = self._combo(["甲", "乙"])
        disabled.setEnabled(False)
        disabled.showPopup()
        self.app.processEvents()
        self.assertFalse(disabled.view().window().isVisible())

        empty = self._combo([])
        empty.showPopup()
        self.app.processEvents()
        self.assertFalse(empty.view().window().isVisible())

    def test_popup_shadow_color_follows_theme(self) -> None:
        combo = self._combo(["甲", "乙"])
        combo.showPopup()
        self.app.processEvents()
        effect = combo.view().graphicsEffect()
        light_color = effect.color()
        combo.hidePopup()
        apply_theme(self.app, "dark", notify=False)
        combo.showPopup()
        self.app.processEvents()
        dark_color = combo.view().graphicsEffect().color()
        self.assertNotEqual(light_color, dark_color)
        self.assertGreater(dark_color.alpha(), light_color.alpha())
        combo.hidePopup()


if __name__ == "__main__":
    unittest.main()
