"""Offscreen tests for tab ordering and power-aware scheduling."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

import ai_monitor.app as app_module
import ai_monitor.port_monitor_ui as port_ui
import ai_monitor.tracker as tracker_module
from ai_monitor.port_monitor import empty_snapshot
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


if __name__ == "__main__":
    unittest.main()
