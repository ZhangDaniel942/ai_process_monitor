"""Port Monitor tab: listening ports and their owning processes."""

from __future__ import annotations

import html
import time
from pathlib import Path

from PySide6.QtCore import (
    QObject, QRunnable, QSettings, QThreadPool, QTimer, QUrl, Qt, Signal, Slot,
)
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QFrame, QGridLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMenu, QPlainTextEdit, QPushButton,
    QScrollArea, QSplitter, QTableWidget, QVBoxLayout, QWidget,
)

from . import platform_support, theme
from .i18n import (
    combo_source_text, join_clauses, join_list, translate as tr,
)
from .menubar import create_settings
from .port_monitor import (
    PortEntry, PortSnapshot, collect_ports, empty_snapshot, group_by_process,
    lookup_port,
)
from .widgets import (
    ALIGN_CENTER, ALIGN_LEFT, ALIGN_RIGHT, SORT_ROLE, EmptyOverlay, MetricCard,
    PillDelegate, SortableTableItem, StyledComboBox, ToggleSwitch,
    configure_splitter, make_item, search_icon,
)

AUTO_REFRESH_KEY = "port_monitor/auto_refresh"
INTERVAL_KEY = "port_monitor/interval_ms"
DEFAULT_INTERVAL_MS = 5000
INTERVAL_OPTIONS = (
    ("2 秒", 2000),
    ("5 秒", 5000),
    ("10 秒", 10000),
    ("30 秒", 30000),
    ("60 秒", 60000),
)

PROTOCOL_ALL = "全部协议"
PROTOCOL_TCP = "TCP"
PROTOCOL_UDP = "UDP"

PROTOCOL_COLORS = {
    PROTOCOL_TCP: "BLUE",
    PROTOCOL_UDP: "VIOLET",
}


def _badge(text: str, fg_token: str = "SLATE") -> str:
    fg = theme.color(fg_token)
    return (
        f"<span style='color:{fg};background:{theme.SURFACE_ALT};"
        f"border:1px solid {theme.BORDER};"
        "border-radius:9px;padding:2px 8px;font-size:11px;font-weight:600;'>"
        f"{html.escape(text)}</span>"
    )


def _set_text(widget: QWidget, text: str) -> None:
    widget.setText(text)
    widget.setToolTip(text)


def _short_started(value: str) -> str:
    """Drop the year in the dense table; the detail panel keeps it."""
    text = (value or "").strip()
    if len(text) >= 19 and text[4] == "-" and text[7] == "-":
        return text[5:]
    return text or "—"


def _protocol_tooltip(protocol: str, state: str) -> str:
    state_text = tr(state) if state else tr("本地绑定")
    return f"{protocol} · {state_text}"


class _PortScanSignals(QObject):
    done = Signal(int, object)


class _PortScanTask(QRunnable):
    """Runs ``lsof`` off the UI thread."""

    def __init__(self, request_id: int):
        super().__init__()
        self.request_id = request_id
        self.signals = _PortScanSignals()

    def run(self) -> None:
        try:
            snapshot = collect_ports(include_udp=True)
        except Exception as exc:  # keep the tab usable
            snapshot = empty_snapshot(f"读取端口失败：{type(exc).__name__}: {exc}")
        self.signals.done.emit(self.request_id, snapshot)


class PortMonitorWidget(QWidget):
    """Read-only port -> process inspector with a TCP / UDP filter."""

    processDetailRequested = Signal(int)
    locateProcessRequested = Signal(int)
    autoRefreshChanged = Signal(bool)
    intervalChanged = Signal(int)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        settings: QSettings | None = None,
        autostart: bool = True,
    ):
        super().__init__(parent)
        self.setObjectName("portMonitor")
        self._settings = settings or create_settings()
        self._snapshot: PortSnapshot | None = None
        self._entries: list[PortEntry] = []
        self._selected_key: str | None = None
        self._process_entries: list[PortEntry] = []
        self._request_id = 0
        self._in_flight = False
        self._pending = False
        self._base_summary = ""
        self._tasks: dict[int, _PortScanTask] = {}
        self._autostart = autostart
        self._last_scan_at = 0.0

        self._build_ui()
        self._load_preferences()
        self._timer = QTimer(self)
        self._timer.setInterval(self._interval_ms)
        self._timer.timeout.connect(self._on_auto_timer)
        # Never spawn lsof/scan while the tab is hidden or window minimized.
        self._show_refresh_timer = QTimer(self)
        self._show_refresh_timer.setSingleShot(True)
        self._show_refresh_timer.setInterval(350)
        self._show_refresh_timer.timeout.connect(self._maybe_initial_refresh)

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 10, 0, 0)
        layout.setSpacing(12)

        cards = QHBoxLayout()
        cards.setSpacing(12)
        self.card_rows = MetricCard(
            "监听端口", accent="BLUE", unit="项",
            caption="TCP LISTEN + UDP 本地绑定",
        )
        self.card_processes = MetricCard(
            "关联进程", accent="VIOLET", unit="个",
            caption="当前端口对应的进程数",
        )
        self.card_tcp = MetricCard(
            "TCP", accent="GREEN", unit="项",
            caption="TCP 监听套接字",
        )
        self.card_udp = MetricCard(
            "UDP", accent="AMBER", unit="项",
            caption="UDP 本地套接字（可能包含已连接端口）",
        )
        for card in (self.card_rows, self.card_processes, self.card_tcp, self.card_udp):
            card.setMinimumHeight(86)
            card.layout().setContentsMargins(16, 10, 16, 9)
            card.value.setStyleSheet("font-size: 24px;")
            cards.addWidget(card, 1)
        layout.addLayout(cards)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        # ---- left: port table
        left = QFrame()
        left.setObjectName("panel")
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(14, 12, 14, 12)
        left_layout.setSpacing(9)

        header = QHBoxLayout()
        header.setSpacing(8)
        title = QLabel("端口与进程")
        title.setObjectName("panelTitle")
        hint = QLabel("TCP LISTEN / UDP")
        hint.setObjectName("panelHint")
        header.addWidget(title)
        header.addSpacing(2)
        header.addWidget(hint)
        header.addStretch(1)

        self.auto_toggle = ToggleSwitch("自动刷新")
        self.auto_toggle.setToolTip("定时重新读取监听端口；仅在当前页面可见时执行")
        self.auto_toggle.toggled.connect(self._on_auto_toggled)
        header.addWidget(self.auto_toggle)

        self.interval_combo = StyledComboBox()
        for label, ms in INTERVAL_OPTIONS:
            self.interval_combo.addItem(label, ms)
        self.interval_combo.setMinimumWidth(78)
        self.interval_combo.setToolTip("自动刷新间隔")
        self.interval_combo.currentIndexChanged.connect(self._on_interval_changed)
        header.addWidget(self.interval_combo)

        self.refresh_btn = QPushButton("刷新")
        self.refresh_btn.setObjectName("primaryButton")
        self.refresh_btn.setToolTip(
            "立即重新读取监听端口（不会请求管理员提权）"
            if platform_support.is_windows() else
            "立即重新读取监听端口（不会使用 sudo）"
        )
        self.refresh_btn.clicked.connect(lambda: self.refresh_ports(manual=True))
        header.addWidget(self.refresh_btn)
        left_layout.addLayout(header)

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.search = QLineEdit()
        self.search.setObjectName("searchBox")
        self.search.setPlaceholderText("搜索端口、进程名、PID 或路径…")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(search_icon(), QLineEdit.ActionPosition.LeadingPosition)
        self.search.textChanged.connect(self._on_search_changed)
        controls.addWidget(self.search, 1)

        self.protocol_filter = StyledComboBox()
        self.protocol_filter.addItems([PROTOCOL_ALL, PROTOCOL_TCP, PROTOCOL_UDP])
        self.protocol_filter.setToolTip("按 TCP / UDP 筛选")
        self.protocol_filter.setMinimumWidth(108)
        self.protocol_filter.currentIndexChanged.connect(self._rebuild_table)
        controls.addWidget(self.protocol_filter)

        self.reset_btn = QPushButton("清空")
        self.reset_btn.setObjectName("compactButton")
        self.reset_btn.setToolTip("清空搜索与协议筛选")
        self.reset_btn.clicked.connect(self._reset_filters)
        controls.addWidget(self.reset_btn)
        left_layout.addLayout(controls)

        self.reverse_note = QLabel("")
        self.reverse_note.setObjectName("mutedNote")
        self.reverse_note.setWordWrap(True)
        self.reverse_note.hide()
        left_layout.addWidget(self.reverse_note)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels([
            "端口", "协议", "本地地址", "进程", "PID", "启动时间", "可执行文件",
        ])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setMouseTracking(True)
        self.table.setSortingEnabled(True)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        header_view = self.table.horizontalHeader()
        header_view.setHighlightSections(False)
        header_view.setSectionsClickable(True)
        header_view.setStretchLastSection(False)
        header_view.setMinimumSectionSize(48)
        widths = {0: 76, 1: 58, 2: 108, 3: 145, 4: 58, 5: 124, 6: 140}
        for column, width in widths.items():
            header_view.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
            self.table.setColumnWidth(column, width)
        header_view.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        header_view.setSortIndicator(0, Qt.SortOrder.AscendingOrder)
        aligns = {
            0: ALIGN_RIGHT, 1: ALIGN_CENTER, 2: ALIGN_LEFT,
            3: ALIGN_LEFT, 4: ALIGN_RIGHT, 5: ALIGN_LEFT, 6: ALIGN_LEFT,
        }
        for column, align in aligns.items():
            item = self.table.horizontalHeaderItem(column)
            if item is not None:
                item.setData(Qt.ItemDataRole.TextAlignmentRole, align)
        self.table.setItemDelegateForColumn(1, PillDelegate(self.table))
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        self.table.cellDoubleClicked.connect(self._on_double_clicked)
        left_layout.addWidget(self.table, 1)
        self.table_empty = EmptyOverlay(
            self.table.viewport(), "没有匹配的监听端口"
        )
        self.list_note = QLabel("正在读取监听端口…")
        self.list_note.setObjectName("mutedNote")
        self.list_note.setWordWrap(True)
        left_layout.addWidget(self.list_note)
        self.scan_note = QLabel("")
        self.scan_note.setObjectName("mutedNote")
        self.scan_note.setWordWrap(True)
        self.scan_note.hide()
        left_layout.addWidget(self.scan_note)

        # ---- right: detail
        right = QFrame()
        right.setObjectName("panel")
        right.setMinimumWidth(400)
        right_outer = QVBoxLayout(right)
        right_outer.setContentsMargins(0, 0, 0, 0)
        right_outer.setSpacing(0)

        self.detail_scroll = QScrollArea()
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.detail_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.detail_scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
        )
        detail_content = QWidget()
        detail_content.setObjectName("portDetailContent")
        detail_content.setStyleSheet(
            "QWidget#portDetailContent { background: transparent; }"
        )
        right_layout = QVBoxLayout(detail_content)
        right_layout.setContentsMargins(18, 16, 18, 16)
        right_layout.setSpacing(11)
        self.detail_scroll.setWidget(detail_content)
        self.detail_scroll.viewport().setAutoFillBackground(False)
        right_outer.addWidget(self.detail_scroll)

        identity = QHBoxLayout()
        identity.setSpacing(10)
        self.identity_avatar = QLabel("?")
        self.identity_avatar.setFixedSize(38, 38)
        self.identity_avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._muted_value_labels = []
        identity.addWidget(self.identity_avatar, 0, Qt.AlignmentFlag.AlignTop)

        identity_text = QVBoxLayout()
        identity_text.setSpacing(2)
        self.detail_title = QLabel("选择一个端口")
        self.detail_title.setObjectName("panelTitle")
        self.detail_title.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.detail_subtitle = QLabel("从左侧列表选择端口查看详情")
        self.detail_subtitle.setObjectName("panelHint")
        self.detail_subtitle.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        identity_text.addWidget(self.detail_title)
        identity_text.addWidget(self.detail_subtitle)
        identity.addLayout(identity_text, 1)

        self.detail_badges = QLabel("")
        self.detail_badges.setTextFormat(Qt.TextFormat.RichText)
        identity.addWidget(self.detail_badges, 0, Qt.AlignmentFlag.AlignTop)
        right_layout.addLayout(identity)

        endpoint = QFrame()
        endpoint.setObjectName("infoCard")
        endpoint_grid = QGridLayout(endpoint)
        endpoint_grid.setContentsMargins(14, 10, 14, 11)
        endpoint_grid.setHorizontalSpacing(22)
        endpoint_grid.setVerticalSpacing(2)
        self.meta_labels: dict[str, QWidget] = {}

        def add_endpoint(column: int, row: int, key: str, caption: str,
                         value_style: str = "") -> QWidget:
            cap = QLabel(caption)
            cap.setObjectName("fieldLabel")
            value = QLabel("—")
            value.setObjectName("fieldValue")
            value.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
            )
            if value_style == "mono-muted":
                self._muted_value_labels.append(value)
            elif value_style:
                value.setStyleSheet(value_style)
            endpoint_grid.addWidget(cap, row * 2, column)
            endpoint_grid.addWidget(value, row * 2 + 1, column)
            self.meta_labels[key] = value
            return value

        self.endpoint_port = add_endpoint(
            0, 0, "端口", "端口", "font-size: 19px; font-weight: 700;"
        )
        self.endpoint_protocol = add_endpoint(1, 0, "协议", "协议")
        self.endpoint_address = add_endpoint(
            0, 1, "本地地址", "本地地址", "mono-muted",
        )
        self.endpoint_started = add_endpoint(
            1, 1, "启动时间", "启动时间", "mono-muted",
        )
        endpoint_grid.setColumnStretch(0, 1)
        endpoint_grid.setColumnStretch(1, 1)
        right_layout.addWidget(endpoint)

        path_head = QHBoxLayout()
        path_head.setSpacing(8)
        path_title = QLabel("可执行文件")
        path_title.setObjectName("sectionLabel")
        path_head.addWidget(path_title)
        path_head.addStretch(1)
        self.path_copy_btn = QPushButton("复制路径")
        self.path_copy_btn.setObjectName("compactButton")
        self.path_copy_btn.setToolTip("复制完整可执行文件路径")
        self.path_copy_btn.clicked.connect(self._copy_path)
        path_head.addWidget(self.path_copy_btn)
        right_layout.addLayout(path_head)

        self.path_box = QLineEdit()
        self.path_box.setReadOnly(True)
        self.path_box.setObjectName("valueBox")
        self.path_box.setFont(theme.mono_font(11))
        self.path_box.setCursorPosition(0)
        self.meta_labels["可执行文件"] = self.path_box
        right_layout.addWidget(self.path_box)

        command_title = QLabel("完整命令行")
        command_title.setObjectName("sectionLabel")
        right_layout.addWidget(command_title)
        self.command_box = QPlainTextEdit("—")
        self.command_box.setReadOnly(True)
        self.command_box.setFont(theme.mono_font(11))
        self.command_box.setFixedHeight(62)
        self.command_box.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        right_layout.addWidget(self.command_box)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.detail_btn = QPushButton("查看进程详情")
        self.detail_btn.setObjectName("primaryButton")
        self.detail_btn.setToolTip("打开现有进程监控的进程详情")
        self.detail_btn.clicked.connect(self._request_process_detail)
        self.locate_btn = QPushButton("定位到进程监控")
        self.locate_btn.setToolTip("切换到进程监控并按 PID 搜索该进程")
        self.locate_btn.clicked.connect(self._request_locate_process)
        self.folder_btn = QPushButton("打开目录")
        self.folder_btn.setObjectName("compactButton")
        self.folder_btn.setToolTip(
            f"{platform_support.open_folder_phrase()}打开可执行文件所在目录"
        )
        self.folder_btn.clicked.connect(self._open_program_folder)
        self.copy_btn = QPushButton("复制")
        self.copy_btn.setObjectName("compactButton")
        self.copy_btn.setToolTip("复制端口、协议、进程与 PID")
        self.copy_btn.clicked.connect(self._copy_summary)
        actions.addWidget(self.detail_btn)
        actions.addWidget(self.locate_btn)
        actions.addStretch(1)
        actions.addWidget(self.folder_btn)
        actions.addWidget(self.copy_btn)
        right_layout.addLayout(actions)

        ports_head = QHBoxLayout()
        ports_head.setSpacing(8)
        ports_title = QLabel("该进程的监听端口")
        ports_title.setObjectName("sectionLabel")
        ports_head.addWidget(ports_title)
        self.ports_count = QLabel("0")
        ports_head.addWidget(self.ports_count)
        ports_head.addStretch(1)
        ports_hint = QLabel("双击定位")
        ports_hint.setObjectName("panelHint")
        ports_head.addWidget(ports_hint)
        right_layout.addLayout(ports_head)

        self.process_ports = QTableWidget(0, 3)
        self.process_ports.setHorizontalHeaderLabels(["端口", "协议", "本地地址"])
        self.process_ports.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.process_ports.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.process_ports.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.process_ports.setAlternatingRowColors(True)
        self.process_ports.setShowGrid(False)
        self.process_ports.setWordWrap(False)
        self.process_ports.verticalHeader().setVisible(False)
        self.process_ports.verticalHeader().setDefaultSectionSize(32)
        process_header = self.process_ports.horizontalHeader()
        process_header.setHighlightSections(False)
        process_header.setStretchLastSection(True)
        process_header.setMinimumSectionSize(48)
        self.process_ports.setColumnWidth(0, 88)
        self.process_ports.setColumnWidth(1, 76)
        self.process_ports.setItemDelegateForColumn(1, PillDelegate(self.process_ports))
        self.process_ports.cellDoubleClicked.connect(self._select_process_port)
        self.process_ports.hide()
        right_layout.addWidget(self.process_ports)

        self.detail_note = QLabel("")
        self.detail_note.setObjectName("mutedNote")
        self.detail_note.setWordWrap(True)
        self.detail_note.hide()
        right_layout.addWidget(self.detail_note)
        right_layout.addStretch(1)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 0)
        splitter.setSizes([1040, 460])
        configure_splitter(splitter)
        layout.addWidget(splitter, 1)
        self.apply_app_theme()

    def apply_app_theme(self) -> None:
        self.identity_avatar.setStyleSheet(
            f"background: {theme.ACCENT_SOFT}; color: {theme.ACCENT_HOVER};"
            f"border: 1px solid {theme.ACCENT_SOFT_BORDER};"
            "border-radius: 11px; font-size: 16px; font-weight: 700;"
        )
        muted_style = (
            f"font-family: Menlo; font-size: 11px; color: {theme.TEXT_SOFT};"
        )
        for label in getattr(self, "_muted_value_labels", []):
            label.setStyleSheet(muted_style)
        self.path_box.setStyleSheet(
            f"background: {theme.SURFACE_ALT}; border: 1px solid {theme.BORDER_CARD};"
            "border-radius: 8px; padding: 7px 9px;"
        )
        fg, bg, border = theme.tone("blue")
        self.ports_count.setStyleSheet(
            f"background: {bg}; color: {fg}; border: 1px solid {border};"
            "border-radius: 9px; padding: 1px 7px; font-size: 10px; font-weight: 700;"
        )
        if hasattr(self, "table") and self._entries:
            self._rebuild_table(preferred_key=self._selected_key)
        if getattr(self, "_snapshot", None) is not None:
            self._update_scan_note(self._snapshot)
            self._update_reverse_note()

    # ---------------------------------------------------------------- prefs
    def _load_preferences(self) -> None:
        auto = self._settings.value(AUTO_REFRESH_KEY, True)
        if isinstance(auto, str):
            auto = auto.lower() in ("1", "true", "yes", "on")
        self.auto_toggle.set_checked_silently(bool(auto))
        try:
            interval = int(self._settings.value(INTERVAL_KEY, DEFAULT_INTERVAL_MS))
        except (TypeError, ValueError):
            interval = DEFAULT_INTERVAL_MS
        index = self.interval_combo.findData(interval)
        if index < 0:
            index = self.interval_combo.findData(DEFAULT_INTERVAL_MS)
        self.interval_combo.blockSignals(True)
        self.interval_combo.setCurrentIndex(max(0, index))
        self.interval_combo.blockSignals(False)
        self._interval_ms = int(self.interval_combo.currentData() or DEFAULT_INTERVAL_MS)
        self.interval_combo.setEnabled(self.auto_toggle.isChecked())

    def set_auto_refresh(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if self.auto_toggle.isChecked() != enabled:
            self.auto_toggle.setChecked(enabled)
        else:
            self.interval_combo.setEnabled(enabled)
            if not enabled:
                self._timer.stop()
            elif self._is_active():
                self._timer.start(self._interval_ms)

    def set_interval_ms(self, ms: int) -> None:
        index = self.interval_combo.findData(int(ms))
        if index >= 0 and index != self.interval_combo.currentIndex():
            self.interval_combo.setCurrentIndex(index)

    def _is_active(self) -> bool:
        return bool(self.isVisible() and not self.window().isMinimized())

    def sync_activity(self) -> None:
        if self._is_active() and self.auto_toggle.isChecked():
            if not self._timer.isActive() or self._timer.interval() != self._interval_ms:
                self._timer.start(self._interval_ms)
        else:
            self._timer.stop()
        if self._is_active() and self._autostart:
            if (
                not self._show_refresh_timer.isActive()
                and not self._in_flight
                and (self._snapshot is None or time.monotonic() - self._last_scan_at >= 1.0)
            ):
                self._show_refresh_timer.start()
        else:
            self._show_refresh_timer.stop()

    def showEvent(self, event):
        super().showEvent(event)
        self.sync_activity()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.sync_activity()

    def _on_auto_toggled(self, checked: bool) -> None:
        self.interval_combo.setEnabled(bool(checked))
        self._settings.setValue(AUTO_REFRESH_KEY, bool(checked))
        self._settings.sync()
        if checked:
            if self._is_active():
                self._timer.start(self._interval_ms)
                if not self._in_flight:
                    self.refresh_ports(manual=False)
        else:
            self._timer.stop()
        self.autoRefreshChanged.emit(bool(checked))

    def _on_interval_changed(self, *_args) -> None:
        self._interval_ms = int(self.interval_combo.currentData() or DEFAULT_INTERVAL_MS)
        self._settings.setValue(INTERVAL_KEY, self._interval_ms)
        self._settings.sync()
        if self.auto_toggle.isChecked() and self._is_active():
            self._timer.start(self._interval_ms)
        self.intervalChanged.emit(self._interval_ms)

    def _maybe_initial_refresh(self) -> None:
        if not self._is_active() or self._in_flight:
            return
        if self._snapshot is None or time.monotonic() - self._last_scan_at >= 1.0:
            self.refresh_ports(manual=False)

    def _on_auto_timer(self) -> None:
        if self._is_active() and self.auto_toggle.isChecked() and not self._in_flight:
            self.refresh_ports(manual=False)

    # ------------------------------------------------------------- scanning
    def refresh_ports(self, manual: bool = False) -> None:
        if self._in_flight:
            self._pending = True
            return
        self._in_flight = True
        self._last_scan_at = time.monotonic()
        self._request_id += 1
        request_id = self._request_id
        if manual:
            # Automatic scans must not touch the toolbar: changing the label
            # width (or the disabled color) every interval makes the whole
            # button row visibly flicker. Only a user-initiated scan briefly
            # disables the button, and its label never changes.
            self.refresh_btn.setEnabled(False)
        task = _PortScanTask(request_id)
        task.signals.done.connect(self._on_scan_done)
        self._tasks[request_id] = task
        QThreadPool.globalInstance().start(task)

    @Slot(int, object)
    def _on_scan_done(self, request_id: int, snapshot: object) -> None:
        self._tasks.pop(request_id, None)
        if request_id != self._request_id:
            return
        self._in_flight = False
        self.refresh_btn.setEnabled(True)
        if isinstance(snapshot, PortSnapshot):
            self.apply_snapshot(snapshot)
        else:
            self.apply_snapshot(empty_snapshot("读取端口失败：返回了未知数据"))
        if self._pending:
            self._pending = False
            if self._is_active():
                self.refresh_ports(manual=False)

    def apply_snapshot(self, snapshot: PortSnapshot) -> None:
        """Apply a scan result (also used by offscreen tests)."""
        self._snapshot = snapshot
        self._entries = list(snapshot.entries)
        selected = self._selected_key
        self.card_rows.set_value(str(snapshot.row_count))
        self.card_processes.set_value(str(snapshot.process_count))
        self.card_tcp.set_value(str(snapshot.tcp_count))
        self.card_udp.set_value(str(snapshot.udp_count))
        self._base_summary = tr(
            "共 {0} 项 · {1} 个进程 · TCP {2} / UDP {3} · {4} · {5} ms · {6} 更新"
        ).format(
            snapshot.row_count, snapshot.process_count,
            snapshot.tcp_count, snapshot.udp_count, snapshot.source,
            snapshot.elapsed_ms, self._time_text(snapshot.scanned_at),
        )
        self._rebuild_table(preferred_key=selected)
        self._update_scan_note(snapshot)
        self._update_reverse_note()

    @staticmethod
    def _time_text(timestamp: float) -> str:
        from datetime import datetime
        try:
            return datetime.fromtimestamp(timestamp).strftime("%H:%M:%S")
        except (OverflowError, OSError, ValueError):
            return "--:--:--"

    def apply_language(self) -> None:
        """Re-render data-driven texts in the newly selected language."""
        if self._snapshot is not None:
            self.apply_snapshot(self._snapshot)
        else:
            self._update_reverse_note()

    def _update_scan_note(self, snapshot: PortSnapshot) -> None:
        notes = [note for note in snapshot.notes if note]
        if notes:
            joined = join_clauses([tr(note) for note in notes[:3]])
            self.scan_note.setText(tr("提示：{0}").format(joined))
            self.scan_note.show()
            self.scan_note.setStyleSheet(
                f"color: {theme.AMBER}; font-size: 11px;"
            )
        else:
            self.scan_note.hide()

    # --------------------------------------------------------------- filters
    def _visible_entries(self) -> list[PortEntry]:
        protocol = combo_source_text(self.protocol_filter)
        query = self.search.text().strip().lower()
        entries: list[PortEntry] = []
        for entry in self._entries:
            if protocol != PROTOCOL_ALL and entry.protocol != protocol:
                continue
            if query:
                haystack = " ".join((
                    str(entry.port), entry.protocol, entry.address_display,
                    entry.process_name, str(entry.pid or ""), entry.exe,
                    entry.started, entry.username, entry.command,
                )).lower()
                if query not in haystack:
                    continue
            entries.append(entry)
        return entries

    def _on_search_changed(self, *_args) -> None:
        self._update_reverse_note()
        self._rebuild_table()

    def _update_reverse_note(self) -> None:
        query = self.search.text().strip()
        if not query.isdigit() or not self._entries:
            self.reverse_note.hide()
            return
        port = int(query)
        owners = lookup_port(self._entries, port)
        if not owners:
            self.reverse_note.setText(
                tr(
                    "没有发现占用端口 {0} 的进程；若系统进程使用该端口，"
                    "可能因权限限制不可见。"
                ).format(port)
            )
            self.reverse_note.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 11px;")
            self.reverse_note.show()
            return
        groups = group_by_process(owners)
        names = join_list(
            f"{group.process_name or tr('未知进程')} (PID {group.pid})"
            for group in groups[:3]
        )
        if len(groups) > 3:
            names += tr(" 等 {0} 个进程").format(len(groups))
        self.reverse_note.setText(
            tr("端口 {0} 被 {1} 占用 · 共 {2} 个监听项").format(
                port, names, len(owners)
            )
        )
        self.reverse_note.setStyleSheet(f"color: {theme.BLUE}; font-size: 11px;")
        self.reverse_note.show()

    def _reset_filters(self) -> None:
        widgets = (self.search, self.protocol_filter)
        for widget in widgets:
            widget.blockSignals(True)
        self.search.clear()
        self.protocol_filter.setCurrentIndex(0)
        for widget in widgets:
            widget.blockSignals(False)
        self._update_reverse_note()
        self._rebuild_table(preferred_key=self._selected_key)

    def _rebuild_table(self, *_args, preferred_key: str | None = None) -> None:
        if preferred_key is None:
            preferred_key = self._selected_key
        visible = self._visible_entries()
        table = self.table
        table.blockSignals(True)
        try:
            table.setSortingEnabled(False)
            table.setRowCount(0)
            table.setRowCount(len(visible))
            for row, entry in enumerate(visible):
                self._fill_row(row, entry)
            table.setSortingEnabled(True)
        finally:
            table.blockSignals(False)
        self.table_empty.set_shown(not visible)
        target = preferred_key if any(entry.key == preferred_key for entry in visible) else None
        if target is None and visible:
            target = visible[0].key
        if target is not None:
            self._select_key(target)
        else:
            self._selected_key = None
            table.clearSelection()
            self._clear_detail()
        if self._base_summary:
            if len(visible) == len(self._entries):
                self.list_note.setText(self._base_summary)
            else:
                self.list_note.setText(
                    tr("当前显示 {0} 项 · {1}").format(
                        len(visible), self._base_summary
                    )
                )

    def _fill_row(self, row: int, entry: PortEntry) -> None:
        port_item = SortableTableItem(str(entry.port))
        port_item.setData(SORT_ROLE, entry.port)
        port_item.setData(Qt.ItemDataRole.TextAlignmentRole, ALIGN_RIGHT)
        port_item.setFont(theme.mono_font(11))
        font = port_item.font()
        font.setBold(True)
        port_item.setFont(font)

        protocol_item = make_item(
            entry.protocol, sort_value=entry.protocol, align=ALIGN_CENTER,
            tooltip=_protocol_tooltip(entry.protocol, entry.state),
        )
        address_item = make_item(
            entry.address_display, sort_value=entry.address_display,
            align=ALIGN_LEFT, tooltip=entry.address_display,
            color=theme.TEXT_SECONDARY,
        )
        process_item = make_item(
            entry.process_name or "—", sort_value=entry.process_name.lower(),
            align=ALIGN_LEFT,
            tooltip=f"{entry.process_name}\nPID {entry.pid or '—'}",
        )
        process_font = process_item.font()
        process_font.setBold(True)
        process_item.setFont(process_font)
        pid_item = make_item(
            str(entry.pid) if entry.pid else "—", sort_value=entry.pid or 0,
            align=ALIGN_RIGHT, color=theme.TEXT_SECONDARY,
        )
        started_item = make_item(
            _short_started(entry.started), sort_value=entry.started or "",
            align=ALIGN_LEFT, tooltip=entry.started or "启动时间不可用",
            color=theme.TEXT_SECONDARY,
        )
        exe_item = make_item(
            entry.exe or "—", sort_value=entry.exe or "",
            align=ALIGN_LEFT, tooltip=entry.exe or "权限不足或进程已退出",
            color=theme.TEXT_SECONDARY,
        )
        for item in (address_item, pid_item, started_item, exe_item):
            item.setFont(theme.mono_font(11))
        exe_item.setData(Qt.ItemDataRole.UserRole, entry.key)
        self.table.setItem(row, 0, port_item)
        self.table.setItem(row, 1, protocol_item)
        self.table.setItem(row, 2, address_item)
        self.table.setItem(row, 3, process_item)
        self.table.setItem(row, 4, pid_item)
        self.table.setItem(row, 5, started_item)
        self.table.setItem(row, 6, exe_item)

    def _select_key(self, key: str) -> None:
        for row in range(self.table.rowCount()):
            cell = self.table.item(row, 6)
            if cell is not None and cell.data(Qt.ItemDataRole.UserRole) == key:
                self.table.selectRow(row)
                return

    def _selected_entry(self) -> PortEntry | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        cell = self.table.item(row, 6)
        if cell is None:
            return None
        key = cell.data(Qt.ItemDataRole.UserRole)
        return next((entry for entry in self._entries if entry.key == key), None)

    def _on_selection_changed(self) -> None:
        entry = self._selected_entry()
        if entry is None:
            self._selected_key = None
            self._clear_detail()
            return
        self._selected_key = entry.key
        self._render_detail(entry)

    def _clear_detail(self) -> None:
        self.detail_title.setText("选择一个端口")
        self.detail_subtitle.setText("从左侧列表选择端口查看详情")
        self.identity_avatar.setText("?")
        self.detail_badges.setText("")
        for widget in self.meta_labels.values():
            if isinstance(widget, QLineEdit):
                widget.clear()
            else:
                widget.setText("—")
        self.command_box.setPlainText("—")
        self.process_ports.setRowCount(0)
        self.process_ports.hide()
        self.ports_count.setText("0")
        self._process_entries = []
        self.detail_btn.setEnabled(False)
        self.locate_btn.setEnabled(False)
        self.folder_btn.setEnabled(False)
        self.copy_btn.setEnabled(False)
        self.path_copy_btn.setEnabled(False)
        self.detail_note.hide()

    def _resize_process_ports(self) -> None:
        rows = self.process_ports.rowCount()
        if rows <= 0:
            self.process_ports.hide()
            return
        header_height = self.process_ports.horizontalHeader().sizeHint().height()
        height = header_height + rows * 32 + 4
        self.process_ports.setFixedHeight(min(max(height, 70), 188))
        self.process_ports.show()

    # --------------------------------------------------------------- details
    def _render_detail(self, entry: PortEntry) -> None:
        raw_name = entry.process_name or tr("未知进程")
        self.detail_title.setText(raw_name)
        self.identity_avatar.setText((raw_name[:1] or "?").upper())
        subtitle: list[str] = []
        if entry.pid:
            subtitle.append(f"PID {entry.pid}")
        if entry.username:
            subtitle.append(entry.username)
        self.detail_subtitle.setText(
            " · ".join(subtitle) or tr("进程信息不可用")
        )

        state = entry.state or ("本地绑定" if entry.protocol == "UDP" else "LISTEN")
        self.detail_badges.setText(" ".join((
            _badge(entry.protocol, PROTOCOL_COLORS.get(entry.protocol, "SLATE")),
            _badge(tr(state)),
        )))

        values = {
            "端口": str(entry.port),
            "协议": entry.protocol,
            "本地地址": entry.address_display,
            "启动时间": entry.started or "—",
        }
        for key, text in values.items():
            _set_text(self.meta_labels[key], text)

        path_text = entry.exe or "未读取到可执行文件路径（可能因权限不足或进程已退出）"
        _set_text(self.path_box, path_text)
        self.path_box.setCursorPosition(0)
        self.path_copy_btn.setEnabled(bool(entry.exe))
        self.command_box.setPlainText(entry.command or "—")

        group = next(
            (g for g in group_by_process(self._entries)
             if g.pid is not None and g.pid == entry.pid),
            None,
        )
        self._process_entries = list(group.entries) if group else [entry]
        self.process_ports.setRowCount(0)
        self.process_ports.setRowCount(len(self._process_entries))
        for row, item in enumerate(self._process_entries):
            port_cell = make_item(
                str(item.port), sort_value=item.port, align=ALIGN_RIGHT,
            )
            port_cell.setFont(theme.mono_font(11))
            port_cell.setData(Qt.ItemDataRole.UserRole, item.key)
            self.process_ports.setItem(row, 0, port_cell)
            self.process_ports.setItem(
                row, 1,
                make_item(item.protocol, align=ALIGN_CENTER,
                          tooltip=_protocol_tooltip(item.protocol, item.state)),
            )
            self.process_ports.setItem(
                row, 2,
                make_item(item.address_display, align=ALIGN_LEFT),
            )
        self.ports_count.setText(str(len(self._process_entries)))
        self._resize_process_ports()

        notes: list[str] = []
        if not entry.exe:
            notes.append(tr("可执行文件路径不可用：可能需要更高权限，或进程已退出。"))
        if entry.protocol == "UDP":
            notes.append(tr("UDP 没有 TCP 的 LISTEN 状态，这里展示本机绑定的 UDP 套接字。"))
        if notes:
            self.detail_note.setText(" ".join(notes))
            self.detail_note.show()
        else:
            self.detail_note.hide()
        self.detail_btn.setEnabled(bool(entry.pid))
        self.locate_btn.setEnabled(bool(entry.pid))
        self.folder_btn.setEnabled(bool(entry.exe and Path(entry.exe).parent.is_dir()))
        self.copy_btn.setEnabled(True)

    def _select_process_port(self, row: int, _column: int) -> None:
        if not 0 <= row < len(self._process_entries):
            return
        entry = self._process_entries[row]
        self._selected_key = entry.key
        # The requested row may be hidden by the current search / protocol
        # filter; clear filters before locating it.
        if not any(item.key == entry.key for item in self._visible_entries()):
            self._reset_filters()
        self._select_key(entry.key)

    # -------------------------------------------------------------- actions
    def _request_process_detail(self) -> None:
        entry = self._selected_entry()
        if entry is None or not entry.pid:
            return
        self.processDetailRequested.emit(int(entry.pid))

    def _request_locate_process(self) -> None:
        entry = self._selected_entry()
        if entry is None or not entry.pid:
            return
        self.locateProcessRequested.emit(int(entry.pid))

    def _on_double_clicked(self, _row: int, _column: int) -> None:
        self._request_process_detail()

    def _open_program_folder(self) -> None:
        entry = self._selected_entry()
        if entry is None or not entry.exe:
            return
        folder = Path(entry.exe).parent
        if folder.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _copy_path(self) -> None:
        entry = self._selected_entry()
        if entry is None or not entry.exe:
            return
        QApplication.clipboard().setText(entry.exe)

    def _copy_summary(self) -> None:
        entry = self._selected_entry()
        if entry is None:
            return
        text = (
            f"{entry.port}/{entry.protocol}  {entry.address_display}  "
            f"{entry.process_name or tr('未知进程')}  PID {entry.pid or '—'}\n"
            f"{entry.exe or ''}"
        ).strip()
        QApplication.clipboard().setText(text)

    def _show_context_menu(self, position) -> None:
        entry = self._selected_entry()
        if entry is None:
            return
        menu = QMenu(self)
        detail_action = menu.addAction("查看进程详情")
        detail_action.setEnabled(bool(entry.pid))
        detail_action.triggered.connect(self._request_process_detail)
        locate_action = menu.addAction("在进程监控中定位")
        locate_action.setEnabled(bool(entry.pid))
        locate_action.triggered.connect(self._request_locate_process)
        menu.addSeparator()
        copy_port = menu.addAction("复制端口号")
        copy_port.triggered.connect(
            lambda: QApplication.clipboard().setText(str(entry.port))
        )
        copy_path = menu.addAction("复制可执行文件路径")
        copy_path.setEnabled(bool(entry.exe))
        copy_path.triggered.connect(
            lambda: QApplication.clipboard().setText(entry.exe)
        )
        open_folder = menu.addAction("打开程序目录")
        open_folder.setEnabled(bool(entry.exe and Path(entry.exe).parent.is_dir()))
        open_folder.triggered.connect(self._open_program_folder)
        menu.exec(self.table.viewport().mapToGlobal(position))
