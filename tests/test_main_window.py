"""Offscreen tests for tab ordering and power-aware scheduling."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QApplication

import ai_monitor.app as app_module
import ai_monitor.port_monitor_ui as port_ui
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
                {"AI_MONITOR_SETTINGS_INI": str(self.root / "settings.ini")},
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
            texts[:4],
            ["AI 总览", "进程监控", "HuggingFace 缓存", "端口监控"],
        )
        self.assertLess(texts.index("HuggingFace 缓存"), texts.index("端口监控"))
        self.assertIs(window.tabs.widget(2), window.hf_cache)
        self.assertIs(window.tabs.widget(3), window.port_monitor)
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
        )
        for widget, method_name in cases:
            window.tabs.setCurrentWidget(widget)
            self.app.processEvents()
            self._wait_idle()
            with mock.patch.object(widget, method_name) as refresh:
                window._refresh_visible(periodic=True)
                refresh.assert_not_called()
                window._refresh_visible()
                refresh.assert_called_once_with(manual=False)
            # Let any background port/HF work triggered by the tab switch drain.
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
                "AI 总览", "进程监控", "HuggingFace 缓存", "端口监控",
                "Agent 会话", "后台服务", "配置中心", "环境配置", "说明",
            ],
        )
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


if __name__ == "__main__":
    unittest.main()
