"""Platform system tray integration, modeled after cc-switch's tray.

On macOS this is the menu bar status item with a template icon; on Windows it
is the notification-area system tray icon rendered in full color.  Left-clicking
the icon opens the main window directly; right-clicking pops up the tray menu.
The tray menu mirrors the main features of the app:

* live summary line (status + AI process / tool group / memory / CPU totals)
* "打开主界面" / "立即刷新"
* an "AI 工具" submenu with one entry per running AI tool; clicking an entry
  opens the process tree filtered to that tool
* "暂停自动刷新"
* "轻量模式（仅菜单栏运行）": hides the main window and the Dock icon while
  monitoring keeps running; the menu bar icon stays visible
* "关闭窗口时驻留菜单栏": persisted setting (default on), like cc-switch's
  ``minimize_to_tray_on_close``. When off, closing the window quits the app.
* "退出"

macOS receives a template (mask) icon so it adapts to light/dark menu bars;
Windows receives a full-color brand icon.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import sys

from PySide6.QtCore import QObject, QRectF, QSettings, Qt
from PySide6.QtGui import (
    QColor, QCursor, QGuiApplication, QIcon, QImage, QPainter, QPainterPath,
    QPen, QPixmap,
)
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from . import i18n, platform_support, theme
from .widgets import draw_brand_mark

SETTINGS_ORG = "AIProcessMonitor"
SETTINGS_APP = "AIProcessMonitor"
STAY_ON_CLOSE_KEY = "menubar/stay_on_close"


# --------------------------------------------------------------------- icon
def _render_tray_mask(size: int) -> QPixmap:
    """Black rounded tile with the pulse line carved out (template mask)."""
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    inset = size * 0.06
    side = size - inset * 2
    radius = side * 0.28
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(0, 0, 0))
    painter.drawRoundedRect(QRectF(inset, inset, side, side), radius, radius)

    # Carve the pulse line out of the tile so the menu bar background shows through.
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
    scale = side / 38.0 * 0.94
    offset_x = inset + (side - 38.0 * scale) / 2.0
    offset_y = inset + (side - 38.0 * scale) / 2.0
    points = [(7, 20), (13, 20), (16, 12), (20, 27), (23, 17), (26, 20), (31, 20)]
    path = QPainterPath()
    path.moveTo(offset_x + points[0][0] * scale, offset_y + points[0][1] * scale)
    for px, py in points[1:]:
        path.lineTo(offset_x + px * scale, offset_y + py * scale)
    pen = QPen(QColor(0, 0, 0, 255), 2.9 * scale)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(path)
    painter.end()
    pixmap = QPixmap.fromImage(image)
    pixmap.setDevicePixelRatio(2.0)
    return pixmap


def _render_color_tray_icon(size: int) -> QPixmap:
    """Full-color brand tile used on Windows taskbar/tray backgrounds."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    inset = max(1.0, size * 0.06)
    draw_brand_mark(painter, size - inset * 2, inset, inset)
    painter.end()
    return pixmap


def make_tray_icon() -> QIcon:
    """macOS gets a template mask; Windows gets the colored brand mark."""
    icon = QIcon()
    if platform_support.is_windows():
        for size in (16, 20, 24, 32, 48, 64):
            icon.addPixmap(_render_color_tray_icon(size))
        return icon
    for size in (22, 44):
        icon.addPixmap(_render_tray_mask(size))
    icon.setIsMask(True)
    return icon


def _dot_icon(color: str) -> QIcon:
    icon = QIcon()
    for size in (12, 24):
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color))
        margin = size * 0.14
        painter.drawEllipse(QRectF(margin, margin, size - 2 * margin, size - 2 * margin))
        painter.end()
        if size == 24:
            pixmap.setDevicePixelRatio(2.0)
        icon.addPixmap(pixmap)
    return icon


# ------------------------------------------------------------- macOS helpers
def _load_objc():
    objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
    objc.objc_getClass.restype = ctypes.c_void_p
    objc.objc_getClass.argtypes = [ctypes.c_char_p]
    objc.sel_registerName.restype = ctypes.c_void_p
    objc.sel_registerName.argtypes = [ctypes.c_char_p]
    return objc


def _is_cocoa_app() -> bool:
    """True only for a real macOS (cocoa) GUI session, not offscreen tests."""
    if sys.platform != "darwin":
        return False
    app = QGuiApplication.instance()
    return app is not None and app.platformName() == "cocoa"


def _macos_set_activation_policy(policy: int) -> None:
    """policy: 0 = Regular (Dock icon visible), 1 = Accessory (menu bar only)."""
    if not _is_cocoa_app():
        return
    objc = _load_objc()
    send_id = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(
        ("objc_msgSend", objc)
    )
    send_bool = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long)(
        ("objc_msgSend", objc)
    )
    ns_app_cls = objc.objc_getClass(b"NSApplication")
    shared = send_id(ns_app_cls, objc.sel_registerName(b"sharedApplication"))
    if not shared:
        return
    send_bool(shared, objc.sel_registerName(b"setActivationPolicy:"), policy)


def _macos_activate_app() -> None:
    if not _is_cocoa_app():
        return
    try:
        objc = _load_objc()
        send_id = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(
            ("objc_msgSend", objc)
        )
        send_void_bool = ctypes.CFUNCTYPE(
            None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_bool
        )(("objc_msgSend", objc))
        ns_app_cls = objc.objc_getClass(b"NSApplication")
        shared = send_id(ns_app_cls, objc.sel_registerName(b"sharedApplication"))
        if shared:
            send_void_bool(shared, objc.sel_registerName(b"activateIgnoringOtherApps:"), True)
    except Exception:
        pass


def set_dock_icon_visible(visible: bool) -> None:
    """Show/hide the Dock icon by switching the macOS activation policy."""
    if not _is_cocoa_app():
        return
    try:
        _macos_set_activation_policy(0 if visible else 1)
    except Exception:
        # Losing the Dock toggle must never break the app; the tray still works.
        pass


def create_settings() -> QSettings:
    """Native preferences normally; an INI override keeps tests off real prefs.

    Windows stores preferences as an INI file inside the per-user data
    directory so the uninstaller never needs to touch the registry settings
    and ``%LOCALAPPDATA%\\AIProcessMonitor`` remains the single place holding
    history, configuration backups and user settings.
    """
    override = os.environ.get("AI_MONITOR_SETTINGS_INI")
    if override:
        return QSettings(override, QSettings.Format.IniFormat)
    if platform_support.is_windows():
        path = platform_support.app_data_dir() / "settings.ini"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        return QSettings(str(path), QSettings.Format.IniFormat)
    return QSettings(SETTINGS_ORG, SETTINGS_APP)


_create_settings = create_settings


def _read_bool(settings: QSettings, key: str, default: bool) -> bool:
    value = settings.value(key, default)
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


# ---------------------------------------------------------------- controller
class MenuBarController(QObject):
    """Owns the status item and its dynamic menu."""

    def __init__(self, window, parent: QObject | None = None):
        super().__init__(parent or window)
        self.window = window
        self._settings = create_settings()
        self._stay_on_close = _read_bool(self._settings, STAY_ON_CLOSE_KEY, True)
        self._syncing = False
        self._pending_tools = False
        self._pending_tools_data: list[dict] = []
        self._tools_signature: tuple | None = None
        self._hide_notified = False

        self._tray = QSystemTrayIcon(self)
        self._tray.setIcon(make_tray_icon())
        self._tray.setToolTip("AI Process Monitor")

        self._menu = QMenu()
        self._build_menu()
        # Do not install a QSystemTrayIcon context menu: on macOS it swallows
        # left clicks and shows the menu instead of letting the app restore the
        # main window.  Handle activation reasons explicitly instead.
        self._tray.activated.connect(self._on_tray_activated)

        self._available = bool(QSystemTrayIcon.isSystemTrayAvailable())
        if self._available:
            self._tray.show()
        self._menu.aboutToShow.connect(self._on_menu_about_to_show)
        self._menu.aboutToHide.connect(self._on_menu_about_to_hide)
        self.update_status()

    # -------------------------------------------------------------- building
    def _build_menu(self) -> None:
        menu = self._menu
        self._a_status = menu.addAction("正在初始化…")
        self._a_status.setEnabled(False)
        self._a_summary = menu.addAction("正在采集 AI 进程…")
        self._a_summary.setEnabled(False)
        menu.addSeparator()

        self._a_open = menu.addAction("打开主界面")
        self._a_open.triggered.connect(self.show_main)
        self._a_refresh = menu.addAction("立即刷新")
        self._a_refresh.triggered.connect(self._on_refresh_triggered)
        self._tools_menu = menu.addMenu("AI 工具")
        menu.addSeparator()

        self._a_pause = menu.addAction("暂停自动刷新")
        self._a_pause.setCheckable(True)
        self._a_pause.toggled.connect(self._on_pause_toggled)

        tray_name = platform_support.tray_name()
        self._a_light = menu.addAction(f"轻量模式（仅{tray_name}运行）")
        self._a_light.setCheckable(True)
        self._a_light.toggled.connect(self._on_lightweight_toggled)

        self._a_stay = menu.addAction(f"关闭窗口时驻留{tray_name}")
        self._a_stay.setCheckable(True)
        self._a_stay.setChecked(self._stay_on_close)
        self._a_stay.toggled.connect(self._on_stay_toggled)

        menu.addSeparator()
        self._a_quit = menu.addAction("退出")
        self._a_quit.triggered.connect(self.window.quit_app)

        self._rebuild_tools_menu([])

    # ------------------------------------------------------------ public API
    def is_tray_available(self) -> bool:
        return self._available

    @property
    def stay_on_close(self) -> bool:
        return self._stay_on_close

    def show_main(self, tab_index: int | None = None, search: str | None = None) -> None:
        """Bring the main window back and restore the Dock icon."""
        self._set_light_checked(False)
        set_dock_icon_visible(True)
        self.window.show_window(tab_index=tab_index, search=search)
        _macos_activate_app()

    def minimize_to_menubar(self, *, notify: bool = True) -> None:
        """Hide the window and Dock icon; keep monitoring from the menu bar."""
        self.window.hide()
        set_dock_icon_visible(False)
        self._set_light_checked(True)
        if notify and not self._hide_notified:
            self._hide_notified = True
            try:
                if self._available:
                    tray_display = i18n.translate(platform_support.tray_name())
                    self._tray.showMessage(
                        "AI Process Monitor",
                        i18n.translate(
                            "已驻留{0}，监控仍在后台运行。点击{1}图标可重新打开主界面。"
                        ).format(tray_display, tray_display),
                        QSystemTrayIcon.MessageIcon.Information,
                        3000,
                    )
            except Exception:
                pass

    def update_status(self, *, force_tools: bool = False) -> None:
        """Refresh the status/summary lines and the AI tools submenu."""
        window = self.window
        paused = bool(getattr(window, "_paused", False))
        last_updated = getattr(window, "_last_updated_at", "--:--:--")
        error = getattr(window, "_last_error", None)

        interval_ms = int(getattr(window, "_refresh_interval_ms", 2500) or 2500)
        interval_text = i18n.translate("{0} 秒").format(f"{interval_ms / 1000:g}")
        if error:
            short = error if len(error) <= 64 else error[:61] + "…"
            status_text = i18n.translate("采集异常：{0}").format(short)
        elif paused:
            status_text = i18n.translate(
                "已暂停自动刷新 · 最后刷新 {0}"
            ).format(last_updated)
        else:
            status_text = i18n.translate(
                "实时监控中（每 {0}） · 最后刷新 {1}"
            ).format(interval_text, last_updated)
        self._a_status.setText(status_text)
        self._a_status.setToolTip(status_text)

        rows = list(getattr(window, "all_rows", []) or [])
        tools = self._compute_tools(rows)
        ai_rows = [r for r in rows if r.ai_related]
        total_mem = sum(t["memory"] for t in tools)
        total_cpu = sum(t["cpu"] for t in tools)
        if rows:
            summary_text = i18n.translate(
                "AI 进程 {0} · 工具组 {1} · 内存 {2} MB · CPU {3}%"
            ).format(len(ai_rows), len(tools), f"{total_mem:,.0f}", f"{total_cpu:.1f}")
        else:
            summary_text = i18n.translate("正在采集 AI 进程…")
        self._a_summary.setText(summary_text)
        self._a_summary.setToolTip(summary_text)

        if self._a_pause.isChecked() != paused:
            self._syncing = True
            self._a_pause.setChecked(paused)
            self._syncing = False

        self._tray.setToolTip(
            "AI Process Monitor\n" + status_text + "\n" + summary_text
        )
        self._update_tools(tools, force=force_tools)

    def hide(self) -> None:
        """Remove the status item (used on real quit)."""
        try:
            self._tray.hide()
        except Exception:
            pass

    # --------------------------------------------------------------- helpers
    @staticmethod
    def _compute_tools(rows) -> list[dict]:
        grouped: dict[str, dict] = {}
        for row in rows:
            if not row.ai_related:
                continue
            key = row.category or row.name
            bucket = grouped.setdefault(
                key, {"name": key, "count": 0, "cpu": 0.0, "memory": 0.0, "running": False}
            )
            bucket["count"] += 1
            if row.pid == row.root_pid:
                bucket["cpu"] += float(row.total_cpu)
                bucket["memory"] += float(row.total_memory_mb)
            if row.status == "running":
                bucket["running"] = True
        return [grouped[name] for name in sorted(grouped)]

    @staticmethod
    def _tools_signature_of(tools: list[dict]) -> tuple:
        return tuple(
            (
                t["name"],
                t["count"],
                round(t["cpu"], 1),
                round(t["memory"], 1),
                t["running"],
            )
            for t in tools
        )

    def _update_tools(self, tools: list[dict], *, force: bool = False) -> None:
        signature = self._tools_signature_of(tools)
        if not force and signature == self._tools_signature:
            return
        if not force and self._menu.isVisible():
            # Rebuilding a QMenu while it is open closes/disrupts it; defer.
            self._pending_tools = True
            self._pending_tools_data = tools
            return
        self._apply_tools(tools)

    def _apply_tools(self, tools: list[dict]) -> None:
        self._tools_signature = self._tools_signature_of(tools)
        self._pending_tools = False
        self._rebuild_tools_menu(tools)

    def _rebuild_tools_menu(self, tools: list[dict]) -> None:
        self._tools_menu.clear()
        self._tools_menu.setTitle(
            i18n.translate("AI 工具（{0}）").format(len(tools))
            if tools else i18n.translate("AI 工具")
        )
        if not tools:
            empty = self._tools_menu.addAction(
                i18n.translate("当前没有检测到 AI 相关进程")
            )
            empty.setEnabled(False)
            return
        for tool in tools:
            name = tool["name"]
            state = i18n.translate("运行中") if tool["running"] else i18n.translate("后台")
            text = i18n.translate(
                "{0}  ·  {1} 个进程  ·  CPU {2}%  ·  {3} MB  ·  {4}"
            ).format(
                name, tool["count"], f"{tool['cpu']:.1f}",
                f"{tool['memory']:,.1f}", state,
            )
            action = self._tools_menu.addAction(_dot_icon(theme.category_color(name)), text)
            action.triggered.connect(
                lambda checked=False, tool_name=name: self._activate_tool(tool_name)
            )

    def _set_light_checked(self, checked: bool) -> None:
        if self._a_light.isChecked() == checked:
            return
        self._syncing = True
        self._a_light.setChecked(checked)
        self._syncing = False

    # ---------------------------------------------------------------- events
    def _on_tray_activated(self, reason) -> None:
        """Left click restores the main window; right click opens the menu."""
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.show_main()
        elif reason == QSystemTrayIcon.ActivationReason.Context:
            self._menu.popup(QCursor.pos())

    def _on_refresh_triggered(self) -> None:
        self.window.refresh()

    def _activate_tool(self, tool_name: str) -> None:
        self.show_main(tab_index=1, search=tool_name)

    def _on_pause_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        self.window.set_auto_refresh(not checked)
        self.update_status()

    def _on_lightweight_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        if checked:
            self.minimize_to_menubar()
        else:
            self.show_main()

    def set_stay_on_close(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if self._a_stay.isChecked() != enabled:
            self._a_stay.setChecked(enabled)
            return
        self._on_stay_toggled(enabled)

    def _on_stay_toggled(self, checked: bool) -> None:
        self._stay_on_close = bool(checked)
        self._settings.setValue(STAY_ON_CLOSE_KEY, self._stay_on_close)
        self._settings.sync()
        window = getattr(self, "window", None)
        notify = getattr(window, "_on_stay_on_close_changed", None)
        if callable(notify):
            try:
                notify(self._stay_on_close)
            except Exception:
                pass

    def _on_menu_about_to_show(self) -> None:
        # Ask for a fresh background sample right as the menu opens so the
        # lightweight menu-bar mode can scan slowly between menu opens.
        window = getattr(self, "window", None)
        if window is not None and not getattr(window, "_closing", False):
            try:
                request_refresh = getattr(window, "_request_auto_refresh", None)
                if callable(request_refresh):
                    request_refresh()
                else:
                    window.refresh()
            except Exception:
                pass
        # Force-apply the latest tool list right as the menu opens.
        self.update_status(force_tools=True)

    def _on_menu_about_to_hide(self) -> None:
        if self._pending_tools:
            self._apply_tools(self._pending_tools_data)
