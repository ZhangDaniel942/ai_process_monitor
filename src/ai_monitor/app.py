from __future__ import annotations

import os
import sys
import time
from dataclasses import replace
from datetime import datetime

from PySide6.QtCore import (
    QEvent, QObject, QRunnable, QSize, Qt, QThread, QThreadPool, QTimer, Signal,
    Slot,
)
from PySide6.QtGui import QColor, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QFrame, QGridLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox,
    QPushButton, QScrollArea, QTableWidget, QTabWidget, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .accessibility import install_safe_item_view_accessibility
from .chart import HistoryChart
from .collector import (
    collect_launch_services, collect_listening_ports, collect_process_row,
    collect_processes, collect_windows_services, enrich_ports,
    load_system_launch_services, load_system_launch_services_native,
    refresh_process_row_details, terminate_process,
)
from . import i18n, platform_support, theme
from .config_center_ui import ConfigCenterWidget
from .environment_center_ui import EnvironmentCenterWidget
from .hf_cache_ui import HFCacheMonitorWidget
from .ollama_cache_ui import OllamaCacheMonitorWidget
from .tool_guide_ui import ToolGuideWidget
from .port_monitor_ui import (
    INTERVAL_OPTIONS as PORT_INTERVAL_OPTIONS,
    PortMonitorWidget,
)
from .dialogs import (
    KillBatchConfirmDialog, KillConfirmDialog, PasswordDialog,
    ProcessDetailDialog,
)
from .menubar import MenuBarController, create_settings
from .logos import logo_key_for_category
from .self_profile import get_profiler
from .tracker import LifecycleTracker
from .widgets import (
    ALIGN_CENTER, ALIGN_LEFT, ALIGN_RIGHT, DOT_COLOR_ROLE, LOGO_KEY_ROLE,
    SORT_ROLE, BrandMark, DotDelegate, EmptyOverlay, LegendChip, LogoDelegate,
    MetricCard, PillDelegate, SortableTreeWidgetItem, StyledComboBox,
    ToggleSwitch, format_idle_duration, make_item, process_status_text,
    search_icon,
)


REFRESH_INTERVAL_KEY = "monitor/refresh_interval_ms"
AUTO_REFRESH_KEY = "monitor/auto_refresh"
DEFAULT_REFRESH_INTERVAL_MS = 2500
# While hidden to the menu bar / minimized, scan far less often so the app
# does not keep waking the CPU for a window nobody is looking at.
BACKGROUND_REFRESH_INTERVAL_MS = 15000
SEARCH_DEBOUNCE_MS = 200
SELF_PROFILE_FLUSH_MS = 60000
SCAN_AUTO_COALESCE_SECONDS = 0.3
PROCESS_ROW_HEIGHT = 40
# Category label used to identify the monitor's own process in the process tree.
SELF_PROCESS_CATEGORY = "监控自身"
REFRESH_INTERVAL_OPTIONS = (
    ("1 秒", 1000),
    ("2.5 秒", 2500),
    ("5 秒", 5000),
    ("10 秒", 10000),
    ("30 秒", 30000),
    ("60 秒", 60000),
)


def format_refresh_interval(ms: int) -> str:
    return f"{ms / 1000:g} 秒"


class ScanWorker(QObject):
    """Collects process data off the UI thread."""

    finished = Signal(int, object)
    failed = Signal(int, str)

    # Reuse the lsof port map briefly between process scans; listening ports
    # change far less often than CPU/memory and lsof is the expensive part.
    PORT_CACHE_TTL_SECONDS = 10.0

    def __init__(self):
        super().__init__()
        self._port_cache: dict[int, list[str]] | None = None
        self._port_cache_at = 0.0

    def _cached_ports(self) -> dict[int, list[str]]:
        now = time.monotonic()
        if (
            self._port_cache is None
            or now - self._port_cache_at >= self.PORT_CACHE_TTL_SECONDS
        ):
            self._port_cache = collect_listening_ports()
            self._port_cache_at = now
        return self._port_cache

    @Slot(int, bool)
    def scan(self, scan_id: int, include_ports: bool = True) -> None:
        profiler = get_profiler()
        started = time.perf_counter()
        try:
            collect_started = time.perf_counter()
            rows = collect_processes(ai_only=False)
            profiler.record_stage(
                "collector", (time.perf_counter() - collect_started) * 1000.0
            )
            if include_ports:
                ports_started = time.perf_counter()
                enrich_ports(rows, self._cached_ports())
                profiler.record_stage(
                    "ports", (time.perf_counter() - ports_started) * 1000.0
                )
        except Exception as exc:  # keep the UI alive if a scan fails
            profiler.record_scan(
                (time.perf_counter() - started) * 1000.0, 0, failed=True
            )
            self.failed.emit(scan_id, f"{type(exc).__name__}: {exc}")
            return
        profiler.record_scan(
            (time.perf_counter() - started) * 1000.0, len(rows)
        )
        self.finished.emit(scan_id, rows)


class LaunchSignals(QObject):
    done = Signal(int, object)


class LaunchTask(QRunnable):
    """Reads background services (launchd or Windows services)."""

    def __init__(self, request_id: int):
        super().__init__()
        self.request_id = request_id
        self.signals = LaunchSignals()

    def run(self) -> None:
        try:
            if platform_support.is_windows():
                data = collect_windows_services()
            else:
                data = collect_launch_services()
        except Exception as exc:
            data = {
                "user": [], "system": [],
                "user_note": f"读取失败：{exc}",
                "system_note": f"读取失败：{exc}",
            }
        self.signals.done.emit(self.request_id, data)


class SystemLaunchTask(QRunnable):
    """Reads system-level services using a password or the native prompt."""

    def __init__(self, request_id: int, *, password: str | None = None, native: bool = False):
        super().__init__()
        self.request_id = request_id
        self.password = password
        self.native = native
        self.signals = LaunchSignals()

    def run(self) -> None:
        try:
            if self.native:
                services, note = load_system_launch_services_native()
            else:
                services, note = load_system_launch_services(self.password)
        except Exception as exc:
            services, note = [], f"读取失败：{exc}"
        self.signals.done.emit(self.request_id, {"services": services, "note": note})


class MainWindow(QMainWindow):
    scan_requested = Signal(int, bool)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("AI Process Monitor")
        self.resize(1600, 940)
        self.setMinimumSize(1120, 720)
        self.statusBar().setSizeGripEnabled(False)
        self._settings = create_settings()
        i18n.load_language_setting(self._settings)
        app = QApplication.instance()
        if app is not None:
            theme_name = theme.normalize_theme(
                self._settings.value(theme.THEME_KEY, theme.DEFAULT_THEME)
            )
            if theme.current_theme() != theme_name or not app.styleSheet():
                theme.apply_theme(app, theme_name, notify=True)
        self._refresh_interval_ms = self._load_refresh_interval()
        self.tracker = LifecycleTracker()
        self.all_rows = []
        self.last_rows = []
        self.root_rows = []
        self._scan_id = 0
        self._scan_in_flight = False
        self._rescan_pending = False
        self._closing = False
        self._launch_request_id = 0
        self._launch_tasks: dict[int, QRunnable] = {}
        self._user_services: list[dict] = []
        self._system_services: list[dict] = []
        self._system_note: str = ""
        self._force_quit = False
        self._paused = not self._load_auto_refresh_preference()
        self._status_dot_token = "STATUS_OK"
        self._last_updated_at = "--:--:--"
        self._last_error: str | None = None
        self._cleaned_up = False
        self._checked_pids: set[int] = set()
        self._shown_once = False
        self._was_minimized = False
        self._last_scan_started_at = 0.0
        self._last_scan_finished_at = 0.0
        self._last_scan_include_ports: bool | None = None

        central = QWidget()
        central.setObjectName("centralRoot")
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(24, 18, 24, 18)
        root.setSpacing(12)
        root.addLayout(self._build_header())

        # Debounced search: rebuilding a full process tree on every keystroke
        # (especially with "AI only" off) blocks the UI thread, so coalesce
        # rapid input into a single render after a short pause.
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(SEARCH_DEBOUNCE_MS)
        self._search_timer.timeout.connect(self._apply_search)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("mainTabs")
        root.addWidget(self.tabs, 1)
        self._build_overview_tab()
        self._build_process_tab()
        self._build_hf_cache_tab()
        self._build_ollama_cache_tab()
        self._build_port_tab()
        self._build_session_tab()
        self._build_launch_tab()
        self._build_config_tab()
        self._build_environment_tab()
        self._build_tool_guide_tab()
        self._build_settings_tab()
        self._build_about_tab()
        self.tabs.currentChanged.connect(self._on_tab_changed)

        # Platform system tray (menu bar on macOS), modeled after cc-switch.
        self.menubar = MenuBarController(self)
        self.hide_btn.setVisible(self.menubar.is_tray_available())
        self._sync_settings_controls()

        # Keep language / theme listeners so live switches update this window
        # even when triggered elsewhere (settings page, platform menu, tests).
        i18n.add_language_listener(self._on_language_changed)
        theme.add_theme_listener(self._on_theme_changed)

        # Keyboard shortcuts
        for sequence in ("Meta+R", "Ctrl+R", "F5"):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.activated.connect(self.refresh)
        for sequence in ("Meta+F", "Ctrl+F"):
            find_shortcut = QShortcut(QKeySequence(sequence), self)
            find_shortcut.activated.connect(self._focus_search)
        for sequence in ("Meta+W", "Ctrl+W"):
            close_shortcut = QShortcut(QKeySequence(sequence), self)
            close_shortcut.activated.connect(self.close)
        for sequence in ("Delete", "Backspace"):
            kill_shortcut = QShortcut(QKeySequence(sequence), self.tree)
            kill_shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            kill_shortcut.activated.connect(self._kill_selected_process)

        # Background process collection thread
        self._scan_thread = QThread(self)
        self._scan_worker = ScanWorker()
        self._scan_worker.moveToThread(self._scan_thread)
        self.scan_requested.connect(self._scan_worker.scan)
        self._scan_worker.finished.connect(self._on_scan_finished)
        self._scan_worker.failed.connect(self._on_scan_failed)
        self._scan_thread.start()

        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._cleanup)

        self.tabs.setFocus()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self._update_refresh_timer()
        # Self-profile snapshots are persisted in low-frequency batches; the
        # in-memory profiler handles every scan without touching SQLite.
        self._profile_flush_timer = QTimer(self)
        self._profile_flush_timer.setInterval(SELF_PROFILE_FLUSH_MS)
        self._profile_flush_timer.timeout.connect(self._persist_self_profile)
        self._profile_flush_timer.start()
        # The window is still hidden here, so this initial scan stays cheap
        # (no lsof pass / no UI rebuilds). Opening the process tab triggers a
        # scan with port enrichment through _on_tab_changed.
        self.refresh()
        self.refresh_launchctl()

    def _load_refresh_interval(self) -> int:
        raw = self._settings.value(REFRESH_INTERVAL_KEY, DEFAULT_REFRESH_INTERVAL_MS)
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return DEFAULT_REFRESH_INTERVAL_MS
        allowed = {ms for _, ms in REFRESH_INTERVAL_OPTIONS}
        return value if value in allowed else DEFAULT_REFRESH_INTERVAL_MS

    def _load_auto_refresh_preference(self) -> bool:
        raw = self._settings.value(AUTO_REFRESH_KEY, True)
        if isinstance(raw, bool):
            return raw
        return str(raw).strip().lower() in {"1", "true", "yes", "on"}

    # ------------------------------------------------------------------ layout
    def _build_header(self) -> QHBoxLayout:
        header = QHBoxLayout()
        header.setSpacing(10)
        header.addWidget(BrandMark(40))
        titles = QVBoxLayout()
        titles.setSpacing(1)
        title = QLabel("AI Process Monitor")
        title.setObjectName("appTitle")
        subtitle = QLabel(
            f"{platform_support.platform_name()} · AI 进程、资源占用与 Agent 会话实时监控"
        )
        subtitle.setObjectName("appSubtitle")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        header.addLayout(titles)
        header.addStretch(1)

        # The header is reserved for window-wide actions only.  Data and
        # refresh controls belong to the tab that owns them, so switching
        # tabs never moves the tab bar itself.
        self.hide_btn = QPushButton(f"隐藏到{platform_support.tray_name()}")
        self.hide_btn.setObjectName("compactButton")
        self.hide_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hide_btn.setToolTip(
            f"隐藏主窗口并驻留{platform_support.tray_name()}，监控继续在后台运行"
            f"（{platform_support.shortcut_modifier()}+W）"
        )
        self.hide_btn.clicked.connect(self._hide_to_menubar)
        header.addWidget(self.hide_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        pill = QFrame()
        pill.setObjectName("statusPill")
        pill_layout = QHBoxLayout(pill)
        pill_layout.setContentsMargins(13, 8, 14, 8)
        pill_layout.setSpacing(8)
        self.status_dot = QLabel()
        self.status_dot.setFixedSize(8, 8)
        self._set_status_dot("STATUS_OK")
        self.status_label = QLabel("正在初始化…")
        self.status_label.setObjectName("statusText")
        pill_layout.addWidget(self.status_dot)
        pill_layout.addWidget(self.status_label)
        header.addWidget(pill, 0, Qt.AlignmentFlag.AlignVCenter)
        return header

    def _build_overview_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 10, 0, 0)
        layout.setSpacing(12)

        cards = QHBoxLayout()
        cards.setSpacing(12)
        self.card_tools = MetricCard("AI 工具组", accent="BLUE", unit="组", caption="按工具分类汇总")
        self.card_processes = MetricCard("AI 相关进程", accent="VIOLET", unit="个", caption="含归属 AI 主进程的子进程")
        self.card_memory = MetricCard("AI 进程总内存", accent="AMBER", unit="MB", caption="各工具进程组内存合计")
        self.card_cpu = MetricCard("AI 进程组 CPU", accent="GREEN", unit="%", caption="各工具进程组 CPU 合计")
        for card in (self.card_tools, self.card_processes, self.card_memory, self.card_cpu):
            cards.addWidget(card, 1)
        layout.addLayout(cards)

        # Tool overview table
        table_panel = QFrame()
        table_panel.setObjectName("panel")
        tp_layout = QVBoxLayout(table_panel)
        tp_layout.setContentsMargins(16, 14, 16, 12)
        tp_layout.setSpacing(10)
        heading = QHBoxLayout()
        heading.setSpacing(8)
        t_title = QLabel("AI 工具资源总览")
        t_title.setObjectName("panelTitle")
        t_hint = QLabel("双击任意工具，在「进程监控」中查看对应进程树")
        t_hint.setObjectName("panelHint")
        heading.addWidget(t_title)
        heading.addSpacing(4)
        heading.addWidget(t_hint)
        heading.addStretch(1)
        tp_layout.addLayout(heading)

        self.overview_table = QTableWidget(0, 6)
        self.overview_table.setHorizontalHeaderLabels(["工具", "状态", "进程数", "CPU %", "内存 MB", "主进程 PID"])
        self._configure_table(self.overview_table, row_height=40)
        header = self.overview_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        for col, width in ((0, 240), (1, 140), (2, 110), (3, 120), (4, 140)):
            self.overview_table.setColumnWidth(col, width)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        for col, align in ((0, ALIGN_LEFT), (1, ALIGN_LEFT), (2, ALIGN_RIGHT), (3, ALIGN_RIGHT), (4, ALIGN_RIGHT), (5, ALIGN_RIGHT)):
            self.overview_table.horizontalHeaderItem(col).setData(
                Qt.ItemDataRole.TextAlignmentRole, align
            )
        self.overview_table.setItemDelegateForColumn(0, DotDelegate(self.overview_table))
        self.overview_table.setItemDelegateForColumn(1, PillDelegate(self.overview_table))
        self.overview_table.setSortingEnabled(True)
        header.setSortIndicator(0, Qt.SortOrder.AscendingOrder)
        self.overview_table.cellDoubleClicked.connect(self.open_tool_in_process_tab)
        tp_layout.addWidget(self.overview_table)
        self.overview_empty = EmptyOverlay(self.overview_table.viewport(), "当前没有检测到 AI 相关进程")
        layout.addWidget(table_panel)

        # History chart panel
        chart_panel = QFrame()
        chart_panel.setObjectName("panel")
        cp_layout = QVBoxLayout(chart_panel)
        cp_layout.setContentsMargins(16, 14, 16, 12)
        cp_layout.setSpacing(8)
        history_bar = QHBoxLayout()
        history_bar.setSpacing(8)
        c_title = QLabel("资源历史趋势")
        c_title.setObjectName("panelTitle")
        self.cpu_chip = LegendChip("CPU", "CPU_COLOR")
        self.mem_chip = LegendChip("内存", "MEMORY_COLOR")
        scale_hint = QLabel("各指标独立缩放 · 悬停查看具体数值")
        scale_hint.setObjectName("panelHint")
        history_bar.addWidget(c_title)
        history_bar.addSpacing(6)
        history_bar.addWidget(self.cpu_chip)
        history_bar.addWidget(self.mem_chip)
        history_bar.addSpacing(4)
        history_bar.addWidget(scale_hint)
        history_bar.addStretch(1)
        self.history_tool = StyledComboBox()
        self.history_tool.addItem("全部工具")
        self.history_tool.setMinimumWidth(124)
        self.history_tool.currentTextChanged.connect(self.refresh_history_chart)
        self.history_range = StyledComboBox()
        self.history_range.addItem("最近 1 小时", 1)
        self.history_range.addItem("最近 6 小时", 6)
        self.history_range.addItem("最近 24 小时", 24)
        self.history_range.setMinimumWidth(122)
        self.history_range.currentIndexChanged.connect(self.refresh_history_chart)
        history_bar.addWidget(self.history_tool)
        history_bar.addWidget(self.history_range)
        cp_layout.addLayout(history_bar)
        self.history_chart = HistoryChart()
        cp_layout.addWidget(self.history_chart, 1)
        self.history_note = QLabel("每 15 秒保存一次资源快照，历史数据保留 7 天。首次启动后需要积累数据。")
        self.history_note.setObjectName("mutedNote")
        cp_layout.addWidget(self.history_note)
        layout.addWidget(chart_panel, 1)
        self.overview_tab = tab
        self.tabs.addTab(tab, "AI 总览")

    @staticmethod
    def _configure_table(table: QTableWidget, row_height: int = 40) -> None:
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(row_height)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setAlternatingRowColors(True)
        table.setShowGrid(False)
        table.setMouseTracking(True)
        table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        header = table.horizontalHeader()
        header.setHighlightSections(False)
        header.setSectionsClickable(True)
        header.setMinimumSectionSize(56)

    def _build_process_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 10, 0, 0)
        layout.setSpacing(12)
        cards = QHBoxLayout()
        cards.setSpacing(12)
        self.card_shown = MetricCard(
            "当前显示进程", accent="BLUE", unit="个", caption="当前筛选条件下展示的进程数",
        )
        self.card_groups = MetricCard(
            "AI 工具组", accent="VIOLET", unit="组", caption="按工具分类汇总",
        )
        self.card_proc_mem = MetricCard(
            "可见进程内存合计", accent="AMBER", unit="MB", caption="当前显示进程的 RSS 内存合计",
        )
        self.card_refresh = MetricCard(
            "自动刷新", accent="GREEN", caption="双击查看详情 · 右键结束进程",
        )
        for card in (self.card_shown, self.card_groups, self.card_proc_mem, self.card_refresh):
            cards.addWidget(card, 1)
        layout.addLayout(cards)

        panel = QFrame()
        panel.setObjectName("panel")
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(16, 12, 16, 12)
        panel_layout.setSpacing(10)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        title = QLabel("进程列表")
        title.setObjectName("panelTitle")
        hint = QLabel("支持名称、命令、PID、端口、分类")
        hint.setObjectName("panelHint")
        bar.addWidget(title)
        bar.addSpacing(4)
        bar.addWidget(hint)
        bar.addStretch(1)

        self.refresh_interval_label = QLabel("刷新间隔")
        self.refresh_interval_label.setObjectName("toolbarLabel")
        bar.addWidget(self.refresh_interval_label)
        self.refresh_interval = StyledComboBox()
        for label, ms in REFRESH_INTERVAL_OPTIONS:
            self.refresh_interval.addItem(label, ms)
        current_index = self.refresh_interval.findData(self._refresh_interval_ms)
        if current_index >= 0:
            self.refresh_interval.setCurrentIndex(current_index)
        self.refresh_interval.setMinimumWidth(92)
        self.refresh_interval.setToolTip("设置自动刷新间隔，选择后立即生效并自动保存")
        self.refresh_interval.currentIndexChanged.connect(self._on_refresh_interval_changed)
        bar.addWidget(self.refresh_interval)

        self.refresh_btn = QPushButton("立即刷新")
        self.refresh_btn.setObjectName("primaryButton")
        self.refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_btn.setToolTip(
            f"立即重新采集进程信息（{platform_support.shortcut_modifier()}+R 或 F5）"
        )
        self.refresh_btn.clicked.connect(self.refresh)
        bar.addWidget(self.refresh_btn)
        panel_layout.addLayout(bar)

        filters = QHBoxLayout()
        filters.setSpacing(8)
        self.ai_only = ToggleSwitch("仅显示 AI 相关进程")
        self.ai_only.setChecked(True)
        self.ai_only.setToolTip("关闭后会在进程树中显示系统内所有进程")
        self.ai_only.toggled.connect(self._on_ai_only_toggled)
        filters.addWidget(self.ai_only)
        filters.addSpacing(8)

        self.search = QLineEdit()
        self.search.setObjectName("searchBox")
        self.search.setPlaceholderText("搜索进程名、命令、PID、端口、分类…")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(search_icon(), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setMinimumWidth(240)
        self.search.setMaximumWidth(340)
        self.search.textChanged.connect(self._on_search_changed)
        filters.addWidget(self.search)
        filters.addStretch(1)

        self.clear_check_btn = QPushButton("清除勾选")
        self.clear_check_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_check_btn.setEnabled(False)
        self.clear_check_btn.setToolTip("取消所有已勾选（准备结束）的进程")
        self.clear_check_btn.clicked.connect(self._clear_checked)
        filters.addWidget(self.clear_check_btn)

        self.kill_btn = QPushButton("结束勾选进程")
        self.kill_btn.setObjectName("dangerOutlineButton")
        self.kill_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.kill_btn.setEnabled(False)
        if platform_support.is_windows():
            kill_tooltip = (
                "结束「进程监控」中已勾选的进程（勾选多行可批量结束，Delete 快捷键；"
                "Windows 上为直接终止）；未勾选时会结束当前选中的进程；"
                "右键可选择强制结束或结束进程树"
            )
        else:
            kill_tooltip = (
                "结束「进程监控」中已勾选的进程（勾选多行可批量结束，发送 SIGTERM，Delete 快捷键）；"
                "未勾选时会结束当前选中的进程；右键可选择强制结束或结束进程树"
            )
        self.kill_btn.setToolTip(kill_tooltip)
        self.kill_btn.clicked.connect(self._kill_selected_process)
        filters.addWidget(self.kill_btn)
        panel_layout.addLayout(filters)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(15)
        self.tree.setHeaderLabels([
            "进程 / PID", "PPID", "品牌", "分类", "系统", "CPU %", "RSS MB",
            "VSZ MB", "空闲时长", "组 CPU %", "组内存 MB", "启动时间", "状态",
            "监听端口", "命令行",
        ])
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setSortingEnabled(True)
        self.tree.setMouseTracking(True)
        self.tree.setIndentation(18)
        header = self.tree.header()
        header.setObjectName("processTreeHeader")
        header.setHighlightSections(False)
        header.setSectionsClickable(True)
        header.setStretchLastSection(True)
        header.setMinimumSectionSize(44)
        widths = {
            0: 250, 1: 70, 2: 64, 3: 110, 4: 76, 5: 66, 6: 80, 7: 96,
            8: 106, 9: 84, 10: 94, 11: 160, 12: 86, 13: 84,
        }
        for col, width in widths.items():
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
            self.tree.setColumnWidth(col, width)
        header.setSectionResizeMode(14, QHeaderView.ResizeMode.Stretch)
        header.setSortIndicator(0, Qt.SortOrder.AscendingOrder)
        aligns = {
            0: ALIGN_LEFT, 1: ALIGN_RIGHT, 2: ALIGN_CENTER, 3: ALIGN_LEFT,
            4: ALIGN_LEFT, 5: ALIGN_RIGHT, 6: ALIGN_RIGHT, 7: ALIGN_RIGHT,
            8: ALIGN_RIGHT, 9: ALIGN_RIGHT, 10: ALIGN_RIGHT, 11: ALIGN_LEFT,
            12: ALIGN_LEFT, 13: ALIGN_RIGHT, 14: ALIGN_LEFT,
        }
        tree_model = self.tree.model()
        for col, align in aligns.items():
            tree_model.setHeaderData(col, Qt.Orientation.Horizontal, align, Qt.ItemDataRole.TextAlignmentRole)
        tree_model.setHeaderData(2, Qt.Orientation.Horizontal, "品牌：AI 工具所属公司 / 应用 Logo", Qt.ItemDataRole.ToolTipRole)
        tree_model.setHeaderData(4, Qt.Orientation.Horizontal, "是否系统进程（由 root 或系统账户运行）", Qt.ItemDataRole.ToolTipRole)
        tree_model.setHeaderData(6, Qt.Orientation.Horizontal, "RSS MB：实际驻留物理内存", Qt.ItemDataRole.ToolTipRole)
        tree_model.setHeaderData(7, Qt.Orientation.Horizontal, "VSZ MB：虚拟内存大小", Qt.ItemDataRole.ToolTipRole)
        tree_model.setHeaderData(8, Qt.Orientation.Horizontal, "空闲时长：连续未使用 CPU 的时长（CPU < 0.5% 视为空闲，按 PID + 启动时间持久化跟踪）", Qt.ItemDataRole.ToolTipRole)
        tree_model.setHeaderData(9, Qt.Orientation.Horizontal, "进程组 CPU %：AI 主进程及其所有子进程的 CPU 合计（仅主进程行显示）", Qt.ItemDataRole.ToolTipRole)
        tree_model.setHeaderData(10, Qt.Orientation.Horizontal, "进程组内存 MB：AI 主进程及其所有子进程的 RSS 内存合计（仅主进程行显示）", Qt.ItemDataRole.ToolTipRole)
        tree_model.setHeaderData(14, Qt.Orientation.Horizontal, "完整命令行，悬停可查看", Qt.ItemDataRole.ToolTipRole)
        self.tree.setItemDelegateForColumn(2, LogoDelegate(self.tree))
        self.tree.setItemDelegateForColumn(3, DotDelegate(self.tree))
        self.tree.setItemDelegateForColumn(4, PillDelegate(self.tree))
        self.tree.setItemDelegateForColumn(12, PillDelegate(self.tree))
        self.tree.itemDoubleClicked.connect(self.show_process_detail)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._show_process_context_menu)
        self.tree.currentItemChanged.connect(self._on_tree_selection_changed)
        self.tree.itemSelectionChanged.connect(self._update_kill_button)
        self.tree.itemChanged.connect(self._on_tree_item_changed)
        panel_layout.addWidget(self.tree)
        self.process_empty = EmptyOverlay(self.tree.viewport(), "没有符合条件的进程")
        layout.addWidget(panel, 1)
        self.process_tab = tab
        self.tabs.addTab(tab, "进程监控")

    def _build_port_tab(self):
        self.port_monitor = PortMonitorWidget()
        self.port_monitor.processDetailRequested.connect(self._show_process_by_pid)
        self.port_monitor.locateProcessRequested.connect(self._locate_process_by_pid)
        self.tabs.addTab(self.port_monitor, "端口监控")

    def _build_session_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 10, 0, 0)
        layout.setSpacing(12)
        cards = QHBoxLayout()
        cards.setSpacing(12)
        self.session_total = MetricCard("累计 Agent 会话", accent="BLUE", unit="个", caption="含运行中与已结束的会话")
        self.session_active = MetricCard("当前运行会话", accent="GREEN", unit="个", caption="正在实时跟踪的 Agent 会话")
        self.session_ended = MetricCard("已结束会话", accent="SLATE", unit="个", caption="结束时间取监控首次发现的时刻")
        for card in (self.session_total, self.session_active, self.session_ended):
            cards.addWidget(card, 1)
        layout.addLayout(cards)

        panel = QFrame()
        panel.setObjectName("panel")
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(16, 14, 16, 12)
        panel_layout.setSpacing(10)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        title = QLabel("运行会话记录")
        title.setObjectName("panelTitle")
        bar.addWidget(title)
        bar.addStretch(1)
        self.session_filter = StyledComboBox()
        self.session_filter.addItems(["全部", "运行中", "已结束"])
        self.session_filter.setMinimumWidth(96)
        self.session_filter.currentTextChanged.connect(self.refresh_sessions)
        refresh = QPushButton("刷新会话")
        refresh.clicked.connect(self.refresh_sessions)
        bar.addWidget(self.session_filter)
        bar.addWidget(refresh)
        panel_layout.addLayout(bar)

        self.session_table = QTableWidget(0, 10)
        self.session_table.setHorizontalHeaderLabels([
            "工具", "进程", "PID", "状态", "启动时间", "结束/当前",
            "运行时长", "峰值 CPU %", "峰值内存 MB", "峰值进程数",
        ])
        self._configure_table(self.session_table, row_height=40)
        header = self.session_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        for col, width in (
            (0, 120), (1, 200), (2, 96), (3, 100), (4, 176),
            (5, 196), (6, 110), (7, 112), (8, 120),
        ):
            self.session_table.setColumnWidth(col, width)
        header.setSectionResizeMode(9, QHeaderView.ResizeMode.Stretch)
        header.setMinimumSectionSize(56)
        self.session_table.setSortingEnabled(True)
        header.setSortIndicator(4, Qt.SortOrder.DescendingOrder)
        aligns = {
            0: ALIGN_LEFT, 1: ALIGN_LEFT, 2: ALIGN_RIGHT, 3: ALIGN_LEFT,
            4: ALIGN_LEFT, 5: ALIGN_LEFT, 6: ALIGN_RIGHT, 7: ALIGN_RIGHT,
            8: ALIGN_RIGHT, 9: ALIGN_RIGHT,
        }
        for col, align in aligns.items():
            self.session_table.horizontalHeaderItem(col).setData(
                Qt.ItemDataRole.TextAlignmentRole, align
            )
        self.session_table.setItemDelegateForColumn(0, DotDelegate(self.session_table))
        self.session_table.setItemDelegateForColumn(3, PillDelegate(self.session_table))
        panel_layout.addWidget(self.session_table, 1)
        self.session_note = QLabel(
            "会话按 AI 工具主进程 PID + 启动时间识别。峰值来自监控采样；"
            "如果进程在监控程序关闭期间退出，结束时间是下次发现时刻。"
        )
        self.session_note.setObjectName("mutedNote")
        self.session_note.setWordWrap(True)
        panel_layout.addWidget(self.session_note)
        layout.addWidget(panel, 1)
        self.session_empty = EmptyOverlay(self.session_table.viewport(), "当前筛选条件下没有会话记录")
        self.session_tab = tab
        self.tabs.addTab(tab, "Agent 会话")

    def _build_launch_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 10, 0, 0)
        layout.setSpacing(12)
        panel = QFrame()
        panel.setObjectName("panel")
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(16, 14, 16, 14)
        panel_layout.setSpacing(10)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self._windows_services = platform_support.is_windows()
        title = QLabel(platform_support.services_title())
        title.setObjectName("panelTitle")
        hint = QLabel(platform_support.services_hint())
        hint.setObjectName("panelHint")
        bar.addWidget(title)
        bar.addSpacing(4)
        bar.addWidget(hint)
        bar.addStretch(1)
        self.launch_filter = QLineEdit()
        self.launch_filter.setObjectName("filterBox")
        self.launch_filter.setPlaceholderText("筛选程序、服务名或 PID…")
        self.launch_filter.setClearButtonEnabled(True)
        self.launch_filter.setMinimumWidth(200)
        self.launch_filter.setMaximumWidth(260)
        self.launch_filter.textChanged.connect(self._apply_launch_filter)
        self.launch_button = QPushButton("刷新")
        self.launch_button.clicked.connect(self.refresh_launchctl)
        self.system_button = QPushButton("读取系统级")
        self.system_button.setToolTip("系统级服务需要管理员权限，点击后可按需输入密码")
        self.system_button.clicked.connect(self._read_system_services)
        self.system_button.setVisible(not self._windows_services)
        bar.addWidget(self.launch_filter)
        bar.addWidget(self.launch_button)
        bar.addWidget(self.system_button)
        panel_layout.addLayout(bar)

        self.launch_table = QTableWidget(0, 6)
        self.launch_table.setHorizontalHeaderLabels([
            "级别", "状态", "所属程序", "服务名", "PID",
            platform_support.services_last_header(),
        ])
        self._configure_table(self.launch_table, row_height=PROCESS_ROW_HEIGHT)
        header = self.launch_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        self.launch_table.setColumnWidth(0, 84)
        self.launch_table.setColumnWidth(1, 104)
        self.launch_table.setColumnWidth(2, 150)
        self.launch_table.setColumnWidth(3, 340)
        self.launch_table.setColumnWidth(4, 84)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        header.setMinimumSectionSize(56)
        self.launch_table.setSortingEnabled(True)
        header.setSortIndicator(0, Qt.SortOrder.AscendingOrder)
        aligns = {
            0: ALIGN_LEFT, 1: ALIGN_LEFT, 2: ALIGN_LEFT, 3: ALIGN_LEFT,
            4: ALIGN_RIGHT, 5: ALIGN_RIGHT,
        }
        for col, align in aligns.items():
            self.launch_table.horizontalHeaderItem(col).setData(
                Qt.ItemDataRole.TextAlignmentRole, align
            )
        self.launch_table.setItemDelegateForColumn(0, PillDelegate(self.launch_table))
        self.launch_table.setItemDelegateForColumn(1, PillDelegate(self.launch_table))
        panel_layout.addWidget(self.launch_table, 1)
        self.launch_note = QLabel(platform_support.services_loading_text())
        self.launch_note.setObjectName("mutedNote")
        self.launch_note.setWordWrap(True)
        panel_layout.addWidget(self.launch_note)
        layout.addWidget(panel, 1)
        self.launch_empty = EmptyOverlay(self.launch_table.viewport(), "没有符合条件的后台服务")
        self.tabs.addTab(tab, "后台服务")

    def _build_config_tab(self):
        self.config_center = ConfigCenterWidget()
        self.tabs.addTab(self.config_center, "配置中心")

    def _build_environment_tab(self):
        self.environment_center = EnvironmentCenterWidget()
        self.tabs.addTab(self.environment_center, "环境配置")

    def _build_hf_cache_tab(self):
        self.hf_cache = HFCacheMonitorWidget()
        self.tabs.addTab(self.hf_cache, "HuggingFace 缓存")

    def _build_ollama_cache_tab(self):
        self.ollama_cache = OllamaCacheMonitorWidget()
        self.tabs.addTab(self.ollama_cache, "Ollama 缓存")

    def _build_tool_guide_tab(self):
        self.tool_guide = ToolGuideWidget()
        self.tabs.addTab(self.tool_guide, "使用指南")

    def _build_settings_tab(self):
        tab = QWidget()
        self.settings_tab = tab
        outer = QVBoxLayout(tab)
        outer.setContentsMargins(0, 10, 0, 0)
        outer.setSpacing(0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        panel = QFrame()
        panel.setObjectName("panel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(26, 24, 26, 22)
        layout.setSpacing(14)

        title = QLabel("应用设置")
        title.setObjectName("dialogTitle")
        layout.addWidget(title)
        desc = QLabel("集中调整界面、监控刷新与托盘行为，修改后立即生效并自动保存。")
        desc.setObjectName("infoText")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        def add_section(heading: str) -> QVBoxLayout:
            label = QLabel(heading)
            label.setObjectName("sectionLabel")
            layout.addWidget(label)
            card = QFrame()
            card.setObjectName("infoCard")
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(16, 14, 16, 14)
            card_layout.setSpacing(12)
            layout.addWidget(card)
            return card_layout

        def add_row(card_layout: QVBoxLayout, label_text: str,
                    hint_text: str, control: QWidget) -> None:
            row = QHBoxLayout()
            row.setSpacing(16)
            text_col = QVBoxLayout()
            text_col.setSpacing(2)
            label = QLabel(label_text)
            label.setObjectName("toolbarLabel")
            text_col.addWidget(label)
            if hint_text:
                hint = QLabel(hint_text)
                hint.setObjectName("mutedNote")
                hint.setWordWrap(True)
                text_col.addWidget(hint)
            row.addLayout(text_col, 1)
            row.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
            card_layout.addLayout(row)

        interface = add_section("界面")
        self.settings_language_combo = StyledComboBox()
        for code, label in i18n.LANGUAGES:
            self.settings_language_combo.addItem(label, code)
        self.settings_language_combo.setMinimumWidth(170)
        self.settings_language_combo.currentIndexChanged.connect(
            self._on_settings_language_changed
        )
        add_row(
            interface, "语言", "切换界面显示语言，立即生效。",
            self.settings_language_combo,
        )

        self.settings_theme_combo = StyledComboBox()
        self.settings_theme_combo.addItem("浅色", theme.THEME_LIGHT)
        self.settings_theme_combo.addItem("深色", theme.THEME_DARK)
        self.settings_theme_combo.setMinimumWidth(170)
        self.settings_theme_combo.currentIndexChanged.connect(
            self._on_settings_theme_changed
        )
        add_row(
            interface, "主题", "切换应用配色主题，立即生效。",
            self.settings_theme_combo,
        )

        monitoring = add_section("监控")
        self.settings_refresh_combo = StyledComboBox()
        for label, ms in REFRESH_INTERVAL_OPTIONS:
            self.settings_refresh_combo.addItem(label, ms)
        self.settings_refresh_combo.setMinimumWidth(170)
        self.settings_refresh_combo.currentIndexChanged.connect(
            self._on_settings_refresh_interval_changed
        )
        add_row(
            monitoring, "进程刷新间隔",
            "设置自动刷新间隔，选择后立即生效并自动保存",
            self.settings_refresh_combo,
        )

        self.settings_pause_toggle = ToggleSwitch("")
        self.settings_pause_toggle.setToolTip(
            "暂停后台定时采集；仍可随时点击「立即刷新」手动刷新。"
        )
        self.settings_pause_toggle.toggled.connect(self._on_settings_pause_toggled)
        add_row(
            monitoring, "暂停自动刷新",
            "暂停后台定时采集；仍可随时点击「立即刷新」手动刷新。",
            self.settings_pause_toggle,
        )

        tray_name = platform_support.tray_name()
        stay_hint = (
            "关闭主窗口后继续在后台监控，可从托盘 / 菜单栏重新打开；关闭后退出应用。"
        )
        self.settings_stay_toggle = ToggleSwitch("")
        self.settings_stay_toggle.setToolTip(stay_hint)
        self.settings_stay_toggle.toggled.connect(self._on_settings_stay_toggled)
        add_row(
            monitoring, f"关闭窗口时驻留{tray_name}", stay_hint,
            self.settings_stay_toggle,
        )

        port_section = add_section("端口监控")
        self.settings_port_auto_toggle = ToggleSwitch("")
        port_auto_hint = "定时重新读取监听端口；仅在当前页面可见时执行"
        self.settings_port_auto_toggle.setToolTip(port_auto_hint)
        self.settings_port_auto_toggle.toggled.connect(
            self._on_settings_port_auto_toggled
        )
        add_row(
            port_section, "端口自动刷新", port_auto_hint,
            self.settings_port_auto_toggle,
        )

        self.settings_port_interval_combo = StyledComboBox()
        for label, ms in PORT_INTERVAL_OPTIONS:
            self.settings_port_interval_combo.addItem(label, ms)
        self.settings_port_interval_combo.setMinimumWidth(170)
        self.settings_port_interval_combo.currentIndexChanged.connect(
            self._on_settings_port_interval_changed
        )
        add_row(
            port_section, "端口刷新间隔", "选择自动刷新端口的间隔",
            self.settings_port_interval_combo,
        )

        if hasattr(self, "port_monitor"):
            self.port_monitor.autoRefreshChanged.connect(
                self._on_port_auto_refresh_changed
            )
            self.port_monitor.intervalChanged.connect(
                self._on_port_interval_changed
            )

        note = QLabel("设置保存在本机配置中，不会上传。")
        note.setObjectName("mutedNote")
        layout.addWidget(note)
        layout.addStretch(1)
        scroll.setWidget(panel)
        scroll.viewport().setAutoFillBackground(False)
        outer.addWidget(scroll, 1)
        self.tabs.addTab(tab, "设置")

    # ------------------------------------------------------------ settings
    @staticmethod
    def _set_combo_data_silently(combo, value) -> None:
        if combo is None:
            return
        index = combo.findData(value)
        if index >= 0 and combo.currentIndex() != index:
            combo.blockSignals(True)
            combo.setCurrentIndex(index)
            combo.blockSignals(False)

    def _sync_settings_controls(self) -> None:
        if not hasattr(self, "settings_language_combo"):
            return
        self._set_combo_data_silently(
            self.settings_language_combo, i18n.current_language()
        )
        self._set_combo_data_silently(
            self.settings_theme_combo, theme.current_theme()
        )
        self._set_combo_data_silently(
            self.settings_refresh_combo, self._refresh_interval_ms
        )
        self.settings_pause_toggle.set_checked_silently(bool(self._paused))
        menubar = getattr(self, "menubar", None)
        stay_on = (
            bool(getattr(menubar, "stay_on_close", False))
            if menubar is not None else False
        )
        self.settings_stay_toggle.set_checked_silently(stay_on)
        port = getattr(self, "port_monitor", None)
        if port is not None:
            self.settings_port_auto_toggle.set_checked_silently(
                bool(port.auto_toggle.isChecked())
            )
            self._set_combo_data_silently(
                self.settings_port_interval_combo,
                int(getattr(port, "_interval_ms", 0)),
            )

    def _sync_settings_theme_combo(self) -> None:
        if hasattr(self, "settings_theme_combo"):
            self._set_combo_data_silently(
                self.settings_theme_combo, theme.current_theme()
            )

    def _sync_settings_language_combo(self) -> None:
        if hasattr(self, "settings_language_combo"):
            self._set_combo_data_silently(
                self.settings_language_combo, i18n.current_language()
            )

    def _on_settings_language_changed(self, *_args) -> None:
        code = self.settings_language_combo.currentData()
        if code is None:
            return
        target = i18n.normalize_language(code)
        if target == i18n.current_language():
            return
        i18n.set_language(target)
        i18n.save_language_setting(self._settings, target)

    def _on_settings_theme_changed(self, *_args) -> None:
        name = self.settings_theme_combo.currentData()
        if name is None:
            return
        resolved = theme.normalize_theme(name)
        self._settings.setValue(theme.THEME_KEY, resolved)
        self._settings.sync()
        app = QApplication.instance()
        if app is not None:
            theme.set_theme(app, resolved)

    def _on_settings_refresh_interval_changed(self, *_args) -> None:
        ms = self.settings_refresh_combo.currentData()
        if ms is not None:
            self._apply_refresh_interval(int(ms))

    def _apply_refresh_interval(self, ms: int) -> None:
        ms = int(ms)
        changed = ms != self._refresh_interval_ms
        if changed:
            self._refresh_interval_ms = ms
            self._settings.setValue(REFRESH_INTERVAL_KEY, ms)
            self._settings.sync()
        self._set_combo_data_silently(
            getattr(self, "refresh_interval", None), ms
        )
        self._set_combo_data_silently(
            getattr(self, "settings_refresh_combo", None), ms
        )
        if changed:
            self._update_refresh_timer()
            self._update_summary_and_status()

    def _on_settings_pause_toggled(self, checked: bool) -> None:
        self.set_auto_refresh(not bool(checked))

    def _on_settings_stay_toggled(self, checked: bool) -> None:
        menubar = getattr(self, "menubar", None)
        if menubar is not None:
            menubar.set_stay_on_close(bool(checked))

    def _on_stay_on_close_changed(self, enabled: bool) -> None:
        toggle = getattr(self, "settings_stay_toggle", None)
        if toggle is not None:
            toggle.set_checked_silently(bool(enabled))

    def _on_settings_port_auto_toggled(self, checked: bool) -> None:
        port = getattr(self, "port_monitor", None)
        if port is not None:
            port.set_auto_refresh(bool(checked))

    def _on_settings_port_interval_changed(self, *_args) -> None:
        ms = self.settings_port_interval_combo.currentData()
        port = getattr(self, "port_monitor", None)
        if port is not None and ms is not None:
            port.set_interval_ms(int(ms))

    def _on_port_auto_refresh_changed(self, enabled: bool) -> None:
        toggle = getattr(self, "settings_port_auto_toggle", None)
        if toggle is not None:
            toggle.set_checked_silently(bool(enabled))

    def _on_port_interval_changed(self, ms: int) -> None:
        self._set_combo_data_silently(
            getattr(self, "settings_port_interval_combo", None), int(ms)
        )

    def _set_status_dot(self, token: str) -> None:
        self._status_dot_token = token
        dot = getattr(self, "status_dot", None)
        if dot is not None:
            dot.setStyleSheet(
                f"background: {theme.color(token)}; border-radius: 4px;"
            )

    def _apply_inline_theme(self) -> None:
        self._set_status_dot(getattr(self, "_status_dot_token", "STATUS_OK"))
        title = getattr(self, "about_title", None)
        if title is not None:
            title.setStyleSheet(
                f"font-size: 22px; font-weight: 700; color: {theme.TEXT};"
            )
        db_path = getattr(self, "about_db_path", None)
        if db_path is not None:
            db_path.setStyleSheet(
                f"color: {theme.TEXT_BODY}; background: transparent;"
            )
        stages = getattr(self, "self_profile_stages", None)
        if stages is not None:
            stages.setStyleSheet(
                f"font-size: 11px; color: {theme.TEXT_SOFT};"
            )

    def apply_app_theme(self) -> None:
        self._apply_inline_theme()
        if hasattr(self, "overview_table") and hasattr(self, "history_chart"):
            try:
                self.update_overview()
            except Exception:
                pass
        if hasattr(self, "session_table") and hasattr(self, "tracker"):
            try:
                self.refresh_sessions()
            except Exception:
                pass
        if hasattr(self, "tree") and getattr(self, "last_rows", None):
            try:
                self.render_processes()
            except Exception:
                pass
        if hasattr(self, "launch_table"):
            try:
                self._render_launch_table()
            except Exception:
                pass
        if hasattr(self, "self_profile_stages"):
            self.refresh_self_profile()
        if hasattr(self, "card_shown"):
            self._update_summary_and_status()
        menubar = getattr(self, "menubar", None)
        if menubar is not None:
            menubar.update_status(force_tools=True)

    def _on_theme_changed(self, _theme_name: str) -> None:
        theme.refresh_widget_theme(self)
        self._sync_settings_theme_combo()

    def _on_language_changed(self, _language: str) -> None:
        self._sync_settings_language_combo()
        for attr in (
            "config_center", "environment_center", "hf_cache",
            "ollama_cache", "tool_guide", "port_monitor",
        ):
            widget = getattr(self, attr, None)
            apply_language = getattr(widget, "apply_language", None)
            if callable(apply_language):
                try:
                    apply_language()
                except Exception:
                    pass
        if hasattr(self, "self_profile_stages"):
            self.refresh_self_profile()
        if hasattr(self, "launch_note"):
            try:
                self._refresh_launch_ui()
            except Exception:
                pass
        if hasattr(self, "history_chart"):
            try:
                self.refresh_history_chart()
            except Exception:
                pass
        if hasattr(self, "card_shown"):
            self._update_summary_and_status()
        menubar = getattr(self, "menubar", None)
        if menubar is not None:
            menubar.update_status(force_tools=True)

    def _build_about_tab(self):
        tab = QWidget()
        self.about_tab = tab
        outer = QVBoxLayout(tab)
        outer.setContentsMargins(0, 10, 0, 0)
        outer.setSpacing(0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        panel = QFrame()
        panel.setObjectName("panel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(26, 24, 26, 22)
        layout.setSpacing(16)

        head = QHBoxLayout()
        head.setSpacing(14)
        head.addWidget(BrandMark(48), 0, Qt.AlignmentFlag.AlignTop)
        head_text = QVBoxLayout()
        head_text.setSpacing(4)
        title_row = QHBoxLayout()
        title_row.setSpacing(10)
        title = QLabel("AI Process Monitor")
        self.about_title = title
        title.setStyleSheet(f"font-size: 22px; font-weight: 700; color: {theme.TEXT};")
        version = QLabel(f"v{platform_support.app_version()}")
        version.setObjectName("versionChip")
        title_row.addWidget(title)
        title_row.addWidget(version, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addStretch(1)
        head_text.addLayout(title_row)
        desc = QLabel(
            f"本地运行的 {platform_support.platform_name()} AI 进程监控工具，"
            "用于观察 AI 工具及其子进程的资源占用和 Agent 会话生命周期，并可按需结束进程。"
        )
        desc.setObjectName("infoText")
        desc.setWordWrap(True)
        head_text.addWidget(desc)
        head.addLayout(head_text, 1)
        layout.addLayout(head)

        is_windows = platform_support.is_windows()
        modifier = platform_support.shortcut_modifier()
        file_manager = platform_support.file_manager_name()
        termination_feature = (
            "支持对多个勾选进程批量结束（一次确认）；Windows 上结束进程为直接终止，"
            "操作前会再次确认，系统进程会额外警示；受 Windows 权限限制，部分系统进程无法结束。"
            if is_windows else
            "支持对多个勾选进程批量结束（一次确认）；支持发送 SIGTERM 或 SIGKILL 结束进程，"
            "操作前会再次确认，系统进程会额外警示；受 macOS 权限限制，部分系统进程无法结束。"
        )
        config_feature = (
            "自动发现并监控用户目录及 %APPDATA% 下的重要配置文件，支持查看、语法高亮、"
            "内置编辑、修改前自动备份、历史版本恢复、敏感信息脱敏、配置关联与异常 / 失效 / 重复配置分析；"
            "Windows 系统级配置文件仅只读展示。"
            if is_windows else
            "自动发现并监控用户目录下的重要配置文件，支持查看、语法高亮、内置编辑、"
            "修改前自动备份、历史版本恢复、敏感信息脱敏、配置关联与异常 / 失效 / 重复配置分析。"
        )
        services_feature = (
            "只读列出 Windows 服务（来自系统服务管理接口），显示运行状态、所属程序、"
            "服务名、PID 与启动类型；不提供启动、停止或修改服务操作。"
            if is_windows else
            "只读列出 macOS 用户级与系统级 launchd 服务，显示级别、状态、所属程序、"
            "服务名、PID 与退出状态。"
        )
        termination_safety = (
            "Windows 上结束进程为直接终止，不会执行应用层清理。"
            if is_windows else
            "向所选进程发送 SIGTERM / SIGKILL 信号。"
        )
        features = [
            ("AI 工具总览", "按工具汇总进程数、CPU、内存和运行状态，双击可跳转到对应进程树。"),
            ("资源历史趋势", "每 15 秒记录一次各 AI 工具组的 CPU 与内存，保留最近 7 天；图表中两项指标各自独立缩放以展示趋势。"),
            ("进程详情", "双击进程可查看完整命令行、可执行文件、工作目录、用户、监听端口、RSS/VSZ 与空闲时长，并可直接结束该进程。"),
            ("进程树", f"按 PID / PPID 展示父子关系，显示 CPU、RSS/VSZ、空闲时长与进程组资源汇总，并标注系统 / 用户进程；勾选复选框或 Shift/{modifier} 多选后，可一键批量结束所选进程；右键菜单可结束单个进程或整个进程树。"),
            ("端口监控" if not is_windows else "端口监控", "读取当前用户可见的 TCP LISTEN 与 UDP 本地端口，展示端口号、协议、监听地址、进程名、PID、完整路径和启动时间；支持端口 / 进程搜索、TCP / UDP 筛选、自动刷新、端口反向查询，并可直接打开进程详情或跳转到进程监控。"),
            ("Agent 会话", "按主进程 PID + 启动时间识别会话并持久化保存，记录时长、峰值 CPU、峰值内存与峰值进程数。"),
            ("结束进程", termination_feature),
            ("配置中心", config_feature),
            ("环境配置中心", "集中查看当前进程环境变量、代理、包镜像源与开发工具配置；扫描 Shell / PowerShell、pip、uv、npm、Git、Conda、Docker 等常见配置文件，标注生效状态、来源、重复与冲突，敏感信息默认脱敏，并支持打开配置文件 / 所在目录。"),
            ("HuggingFace 缓存", "查看本地 HuggingFace Hub 缓存仓库、修订、文件与占用空间，以及 datasets 库在 ~/.cache/huggingface/datasets 生成的 Arrow 缓存项、分片、文件与占用空间；支持搜索、按仓库 / 缓存项 / 文件删除缓存及清理未完成下载；可在线搜索模型与数据集并下载 / 更新到本地缓存，显示进度并支持取消，不会自动提权。"),
            ("Ollama 缓存", "查看本机 Ollama 模型缓存（默认 ~/.ollama/models，支持 OLLAMA_MODELS 环境变量），按模型展示标签、来源、占用空间、清单与各层分片状态，并列出 Blob 文件、孤立分片、未完成下载与缺失分片；支持搜索、状态筛选、复制路径、打开目录，以及经明确确认后删除所选模型清单及其独占 Blob（保留共享 Blob）。"),
            ("使用指南", "检测本机已安装的 AI 命令行工具与桌面应用（覆盖 Claude Code、Codex、Gemini CLI、OpenCode、OpenClaw、Ollama、LM Studio、Cursor、Windsurf、Aider 等 20 种工具），通过下拉框切换查看安装位置、配置 / 模型目录、模型下载或安装更新命令与其他常用命令；支持重新检测、复制路径与命令、打开目录；全程只读，不会自动执行命令或修改配置和模型。"),
            ("后台服务", services_feature),
        ]
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(12)
        for i, (name, text) in enumerate(features):
            card = QFrame()
            card.setObjectName("infoCard")
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(14, 11, 14, 12)
            card_layout.setSpacing(4)
            card_title = QLabel(name)
            card_title.setObjectName("infoTitle")
            card_text = QLabel(text)
            card_text.setObjectName("infoText")
            card_text.setWordWrap(True)
            card_layout.addWidget(card_title)
            card_layout.addWidget(card_text)
            grid.addWidget(card, i // 2, i % 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)

        db_title = QLabel("数据存储")
        db_title.setObjectName("sectionLabel")
        layout.addWidget(db_title)
        code = QFrame()
        code.setObjectName("codeBox")
        code_layout = QHBoxLayout(code)
        code_layout.setContentsMargins(12, 10, 12, 10)
        db_path = QLabel(platform_support.shorten_home(platform_support.app_db_path()))
        self.about_db_path = db_path
        db_path.setFont(theme.mono_font(12))
        db_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        db_path.setStyleSheet(
            f"color: {theme.TEXT_BODY}; background: transparent;"
        )
        code_layout.addWidget(db_path)
        code_layout.addStretch(1)
        layout.addWidget(code)

        profile_title = QLabel("自身性能（Monitor Self-Profile）")
        profile_title.setObjectName("sectionLabel")
        layout.addWidget(profile_title)
        profile_card = QFrame()
        profile_card.setObjectName("infoCard")
        profile_layout = QVBoxLayout(profile_card)
        profile_layout.setContentsMargins(14, 12, 14, 12)
        profile_layout.setSpacing(10)
        profile_grid = QGridLayout()
        profile_grid.setHorizontalSpacing(24)
        profile_grid.setVerticalSpacing(8)

        def add_profile_metric(row_idx: int, col_idx: int, title: str, attr: str) -> None:
            cell = QVBoxLayout()
            cell.setSpacing(2)
            caption = QLabel(title)
            caption.setObjectName("fieldLabel")
            value = QLabel("—")
            value.setObjectName("fieldValue")
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            cell.addWidget(caption)
            cell.addWidget(value)
            profile_grid.addLayout(cell, row_idx, col_idx)
            setattr(self, attr, value)

        add_profile_metric(0, 0, "自身 CPU", "self_profile_cpu")
        add_profile_metric(0, 1, "自身 RSS 内存", "self_profile_rss")
        add_profile_metric(0, 2, "线程（总数 / 后台）", "self_profile_threads")
        add_profile_metric(0, 3, "最近扫描进程数", "self_profile_processes")
        add_profile_metric(1, 0, "最近扫描耗时", "self_profile_scan_last")
        add_profile_metric(1, 1, "平均扫描耗时", "self_profile_scan_avg")
        add_profile_metric(1, 2, "P95 扫描耗时", "self_profile_scan_p95")
        add_profile_metric(1, 3, "SQLite 写入（次数 / 耗时）", "self_profile_sqlite")
        for col_idx in range(4):
            profile_grid.setColumnStretch(col_idx, 1)

        stages_caption = QLabel("各模块耗时（最近 / 平均 / P95）")
        stages_caption.setObjectName("fieldLabel")
        profile_layout.addLayout(profile_grid)
        profile_layout.addWidget(stages_caption)
        self.self_profile_stages = QLabel("暂无模块耗时数据")
        self.self_profile_stages.setWordWrap(True)
        self.self_profile_stages.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.self_profile_stages.setStyleSheet(
            f"font-size: 11px; color: {theme.TEXT_SOFT};"
        )
        self.self_profile_stages.setFont(theme.mono_font(11))
        profile_layout.addWidget(self.self_profile_stages)
        profile_note = QLabel(
            "自身性能仅保存在内存环形缓冲中，约每 60 秒批量写入 history.sqlite3 的独立表 "
            "self_profile_samples（保留 7 天），不会在每次扫描时落库。"
        )
        profile_note.setObjectName("infoText")
        profile_note.setWordWrap(True)
        profile_layout.addWidget(profile_note)
        layout.addWidget(profile_card)

        safety_text = (
            "默认只读取本机信息，不会修改 Windows 服务；仅在点击 HuggingFace "
            "搜索 / 下载时访问网络。使用指南中的命令仅供复制参考，不会自动执行。"
            "只有在你明确确认后，才会删除 Ollama 模型清单"
            "及其独占 Blob（保留共享 Blob）、删除 HuggingFace 本地缓存（含 Hub 与 "
            f"datasets 库缓存），或{termination_safety}"
            if is_windows else
            "默认只读取本机信息，不会修改 launchd 服务；仅在点击 HuggingFace "
            "搜索 / 下载时访问网络。使用指南中的命令仅供复制参考，不会自动执行。"
            "只有在你明确确认后，才会删除 Ollama 模型清单"
            "及其独占 Blob（保留共享 Blob）、删除 HuggingFace 本地缓存（含 Hub 与 "
            "datasets 库缓存），或向所选进程发送 SIGTERM / SIGKILL 信号。"
        )
        safety = QLabel(safety_text)
        safety.setObjectName("infoText")
        safety.setWordWrap(True)
        layout.addWidget(safety)
        layout.addStretch(1)
        scroll.setWidget(panel)
        scroll.viewport().setAutoFillBackground(False)
        outer.addWidget(scroll, 1)
        self.tabs.addTab(tab, "说明")

    # ------------------------------------------------------------- refreshing
    def _focus_search(self) -> None:
        if self.tabs.currentWidget() is not self.process_tab:
            self.tabs.setCurrentWidget(self.process_tab)
        self.search.setFocus()
        self.search.selectAll()

    def _on_search_changed(self, *_args) -> None:
        # Debounce: coalesce rapid typing into a single tree rebuild so the UI
        # never blocks while the user types (especially with "AI only" off).
        if hasattr(self, "_search_timer"):
            self._search_timer.start()

    def _apply_search(self) -> None:
        if not hasattr(self, "tree"):
            return
        if self.tabs.currentWidget() is self.process_tab:
            self.render_processes()

    def _include_ports_for_current_tab(self) -> bool:
        """Ports are only shown on the process tab and while visible."""
        return bool(
            not self._is_background_mode()
            and self.tabs.currentWidget() is getattr(self, "process_tab", None)
        )

    def refresh(self, *_args):
        """Request a fresh background scan (timer, button and shortcuts)."""
        if self._closing:
            return
        if self._scan_in_flight:
            self._rescan_pending = True
            return
        self._scan_in_flight = True
        self._rescan_pending = False
        self._scan_id += 1
        # Ports are only shown on the process tab; skip the lsof pass when
        # another tab is visible (and always while hidden/minimized).
        include_ports = self._include_ports_for_current_tab()
        self._last_scan_include_ports = include_ports
        self._last_scan_started_at = time.monotonic()
        self.scan_requested.emit(self._scan_id, include_ports)

    def _request_auto_refresh(self) -> None:
        """Coalesce automatic refresh triggers while always honoring port need.

        Window restore / tab switch / menu open can arrive back-to-back. A
        same-mode request within the coalesce window is skipped so one visual
        transition never queues two identical scans. Manual ``refresh()`` is
        never coalesced.
        """
        if self._closing:
            return
        include_ports = self._include_ports_for_current_tab()
        if self._scan_in_flight:
            if include_ports != getattr(self, "_last_scan_include_ports", None):
                self._rescan_pending = True
            return
        now = time.monotonic()
        same_mode = include_ports == getattr(self, "_last_scan_include_ports", None)
        if (
            same_mode
            and (
                now - self._last_scan_started_at < SCAN_AUTO_COALESCE_SECONDS
                or now - self._last_scan_finished_at < SCAN_AUTO_COALESCE_SECONDS
            )
        ):
            return
        self.refresh()

    def _on_scan_finished(self, scan_id: int, rows) -> None:
        if scan_id != self._scan_id or self._closing:
            return
        self._scan_in_flight = False
        self._last_scan_finished_at = time.monotonic()
        profiler = get_profiler()
        try:
            self.all_rows = list(rows)
            tracker_started = time.perf_counter()
            self.tracker.update(self.all_rows)
            profiler.record_stage(
                "tracker.update", (time.perf_counter() - tracker_started) * 1000.0
            )
            sample_started = time.perf_counter()
            self.tracker.sample_resources(self.all_rows)
            profiler.record_stage(
                "tracker.sample", (time.perf_counter() - sample_started) * 1000.0
            )
            checked = self.ai_only.isChecked()
            self.last_rows = self._rows_for_display(checked)
            background = self._is_background_mode()
            if background:
                # Keep monitoring/session tracking running, but skip hidden
                # card/status/menu rebuilds. The menu flushes its full status
                # on open via MenuBarController.update_status().
                self._last_updated_at = datetime.now().strftime("%H:%M:%S")
                self._last_error = None
            else:
                self._update_summary_and_status(stamp=True)
            # Do not rebuild hidden tabs while the window is in the menu bar.
            # Visible tabs that own an independent timer/cache (ports, config,
            # environment, HF cache) are not rescanned on every process tick.
            if not background:
                self._refresh_visible(periodic=True)
        except Exception as exc:
            self._show_status_error(f"刷新失败：{type(exc).__name__}: {exc}")
        finally:
            if self._rescan_pending and not self._closing:
                self.refresh()

    def _on_scan_failed(self, scan_id: int, message: str) -> None:
        if scan_id != self._scan_id or self._closing:
            return
        self._scan_in_flight = False
        self._show_status_error(f"采集失败：{message}")
        if self._rescan_pending and not self._closing:
            self.refresh()

    def _show_status_error(self, message: str) -> None:
        self._last_error = message
        self._set_status_dot("STATUS_ERROR")
        self.status_label.setText(message)
        self.status_label.setToolTip(message)
        menubar = getattr(self, "menubar", None)
        if menubar is not None:
            menubar.update_status()

    def _update_summary_and_status(self, *, stamp: bool = False) -> None:
        ai_rows = [r for r in self.all_rows if r.ai_related]
        roots = [r for r in ai_rows if r.pid == r.root_pid]
        groups = {(r.category or r.name) for r in roots}
        total_mem = sum(r.memory_mb for r in self.last_rows)
        shown = len(self.last_rows)
        interval_text = format_refresh_interval(self._refresh_interval_ms)
        self.card_shown.set_value(str(shown))
        self.card_groups.set_value(str(len(groups)))
        self.card_proc_mem.set_value(f"{total_mem:,.0f}")
        self.card_refresh.set_value("已暂停" if self._paused else interval_text)
        if stamp:
            self._last_updated_at = datetime.now().strftime("%H:%M:%S")
            self._last_error = None
        last_updated = self._last_updated_at
        if self._paused:
            self._set_status_dot("STATUS_WARN")
            self.status_label.setText(f"自动刷新已暂停 · 最后刷新 {last_updated} · {shown} 个进程")
        else:
            self._set_status_dot("STATUS_OK")
            self.status_label.setText(f"实时监控中 · 最后刷新 {last_updated} · {shown} 个进程")
        self.status_label.setToolTip("")
        menubar = getattr(self, "menubar", None)
        if menubar is not None:
            menubar.update_status()

    def _on_refresh_interval_changed(self, *_args) -> None:
        ms = self.refresh_interval.currentData()
        if ms is not None:
            self._apply_refresh_interval(int(ms))

    @staticmethod
    def _display_process_row(row):
        """Label the monitor's own process so it is recognizable in the list."""
        if row.pid == os.getpid():
            return replace(
                row,
                category=SELF_PROCESS_CATEGORY,
                ai_related=False,
                root_pid=row.pid,
                is_root=True,
                total_cpu=row.cpu,
                total_memory_mb=row.memory_mb,
            )
        return row

    def _rows_for_display(self, ai_only: bool) -> list:
        rows = [r for r in self.all_rows if r.ai_related] if ai_only else list(self.all_rows)
        self_pid = os.getpid()
        self_row = next((r for r in self.all_rows if r.pid == self_pid), None)
        if self_row is None:
            return rows
        display_row = self._display_process_row(self_row)
        if any(r.pid == self_pid for r in rows):
            return [display_row if r.pid == self_pid else r for r in rows]
        if ai_only:
            # Keep the monitor itself visible in the list even when the
            # AI-only filter hides other non-AI processes.
            rows.append(display_row)
        return rows

    def _on_ai_only_toggled(self, checked: bool) -> None:
        if not self.all_rows:
            return
        self.last_rows = self._rows_for_display(checked)
        self._update_summary_and_status()
        if self.tabs.currentWidget() is self.process_tab:
            self.render_processes()

    def _on_tab_changed(self, *_args) -> None:
        if self._closing or self._is_background_mode():
            return
        self._refresh_visible()
        if self.tabs.currentWidget() is getattr(self, "process_tab", None):
            # Trigger a scan so the newly visible process tab gets fresh rows
            # with listening-port enrichment.
            self._request_auto_refresh()

    def refresh_self_profile(self) -> None:
        """Render the in-memory self-profile snapshot into the About tab."""
        snapshot = get_profiler().snapshot()
        self.self_profile_cpu.setText(f"{snapshot.cpu_percent:.1f}%")
        self.self_profile_rss.setText(f"{snapshot.rss_mb:,.1f} MB")
        self.self_profile_threads.setText(
            f"{snapshot.process_threads} / {snapshot.background_threads}"
        )
        self.self_profile_processes.setText(str(snapshot.last_process_count))
        self.self_profile_scan_last.setText(f"{snapshot.last_scan_ms:.1f} ms")
        self.self_profile_scan_avg.setText(
            f"{snapshot.avg_scan_ms:.1f} ms（{snapshot.scan_count} 次）"
        )
        self.self_profile_scan_p95.setText(f"{snapshot.p95_scan_ms:.1f} ms")
        self.self_profile_sqlite.setText(
            f"{snapshot.sqlite_writes:,} 次 / {snapshot.sqlite_ms:.1f} ms"
        )
        labels = {
            "collector": "进程采集",
            "ports": "端口查询",
            "tracker.update": "Tracker 更新",
            "tracker.sample": "资源采样",
            "ui.refresh": "UI 刷新",
            "ui.overview": "总览刷新",
            "ui.process_tree": "进程树渲染",
            "ui.sessions": "会话刷新",
        }
        if not snapshot.stages:
            self.self_profile_stages.setText("暂无模块耗时数据")
            return
        parts = []
        for stage in snapshot.stages:
            label = i18n.translate(labels.get(stage.name, stage.name))
            parts.append(
                f"{label} {stage.last_ms:.1f} / {stage.avg_ms:.1f} / "
                f"{stage.p95_ms:.1f} ms"
            )
        self.self_profile_stages.setText(" · ".join(parts))

    def _persist_self_profile(self) -> None:
        try:
            self.tracker.record_self_profile()
        except Exception:
            # Self-profiling must never interrupt monitoring.
            pass

    def _refresh_visible(self, *, periodic: bool = False) -> None:
        # Compare widgets rather than hard-coded tab indices so reordering
        # tabs can never refresh the wrong page.
        profiler = get_profiler()
        started = time.perf_counter()
        try:
            current = self.tabs.currentWidget()
            if current is getattr(self, "overview_tab", None):
                stage_started = time.perf_counter()
                self.update_overview()
                self.refresh_history_chart()
                profiler.record_stage(
                    "ui.overview", (time.perf_counter() - stage_started) * 1000.0
                )
            elif current is getattr(self, "process_tab", None):
                stage_started = time.perf_counter()
                self.render_processes()
                profiler.record_stage(
                    "ui.process_tree", (time.perf_counter() - stage_started) * 1000.0
                )
            elif current is getattr(self, "session_tab", None):
                stage_started = time.perf_counter()
                self.refresh_sessions()
                profiler.record_stage(
                    "ui.sessions", (time.perf_counter() - stage_started) * 1000.0
                )
            elif current is getattr(self, "about_tab", None):
                self.refresh_self_profile()
            elif periodic:
                # Data-driven tabs above are cheap to re-render from the scan we
                # just received. The remaining tabs do their own I/O and already
                # run visibility-gated timers, so a process tick must not trigger
                # another lsof / config / env / HF-cache scan.
                return
            elif current is getattr(self, "port_monitor", None):
                self.port_monitor.refresh_ports(manual=False)
            elif current is getattr(self, "config_center", None):
                self.config_center.refresh_scan(manual=False)
            elif current is getattr(self, "environment_center", None):
                self.environment_center.refresh_scan(manual=False)
            elif current is getattr(self, "hf_cache", None):
                self.hf_cache.refresh_cache(manual=False)
            elif current is getattr(self, "ollama_cache", None):
                self.ollama_cache.refresh_cache(manual=False)
            elif current is getattr(self, "tool_guide", None):
                self.tool_guide.refresh_guides(manual=False)
        finally:
            profiler.record_stage(
                "ui.refresh", (time.perf_counter() - started) * 1000.0
            )

    # ----------------------------------------------------------------- overview
    def update_overview(self):
        ai_rows = [r for r in self.all_rows if r.ai_related]
        roots = [r for r in ai_rows if r.pid == r.root_pid]
        self.root_rows = roots
        grouped: dict[str, dict] = {}
        for root in roots:
            key = root.category or root.name
            bucket = grouped.setdefault(
                key, {"cpu": 0.0, "memory": 0.0, "count": 0, "pids": [], "running": False}
            )
            bucket["cpu"] += float(root.total_cpu)
            bucket["memory"] += float(root.total_memory_mb)
            bucket["pids"].append(str(root.pid))
            if root.status == "running":
                bucket["running"] = True
        for row in ai_rows:
            bucket = grouped.get(row.category or row.name)
            if bucket is None:
                continue
            bucket["count"] += 1
            if row.status == "running":
                bucket["running"] = True

        total_mem = sum(b["memory"] for b in grouped.values())
        total_cpu = sum(b["cpu"] for b in grouped.values())
        self.card_tools.set_value(str(len(grouped)))
        self.card_processes.set_value(str(len(ai_rows)))
        self.card_memory.set_value(f"{total_mem:,.0f}")
        self.card_cpu.set_value(f"{total_cpu:.1f}")

        names = sorted(grouped)
        self._sync_history_tools(names)

        table = self.overview_table
        selected_tool = None
        current_row = table.currentRow()
        if current_row >= 0 and table.item(current_row, 0) is not None:
            selected_tool = table.item(current_row, 0).data(Qt.ItemDataRole.UserRole)
        header = table.horizontalHeader()
        sort_section = header.sortIndicatorSection() if header.isSortIndicatorShown() else -1
        sort_order = header.sortIndicatorOrder()

        table.blockSignals(True)
        table.setSortingEnabled(False)
        table.setRowCount(0)
        table.setRowCount(len(names))
        for row_idx, name in enumerate(names):
            data = grouped[name]
            status = "运行中" if data["running"] else "休眠/后台"
            pids = ", ".join(data["pids"])
            pid_key = min((int(pid) for pid in data["pids"]), default=0)
            values = [
                (name, name.lower()),
                (status, 1 if data["running"] else 0),
                (str(data["count"]), int(data["count"])),
                (f"{data['cpu']:.1f}", float(data["cpu"])),
                (f"{data['memory']:,.1f}", float(data["memory"])),
                (pids, pid_key),
            ]
            for col, (text, sort_key) in enumerate(values):
                align = ALIGN_LEFT if col < 2 else ALIGN_RIGHT
                tooltip = pids if col == 5 else None
                item = make_item(text, sort_value=sort_key, align=align, tooltip=tooltip)
                item.setData(Qt.ItemDataRole.UserRole, name)
                if col == 0:
                    item.setData(DOT_COLOR_ROLE, theme.category_color(name))
                table.setItem(row_idx, col, item)
        table.setSortingEnabled(True)
        if sort_section >= 0:
            table.sortItems(sort_section, sort_order)
        if selected_tool is not None:
            for row_idx in range(table.rowCount()):
                item = table.item(row_idx, 0)
                if item is not None and item.data(Qt.ItemDataRole.UserRole) == selected_tool:
                    table.selectRow(row_idx)
                    break
        table.blockSignals(False)
        header_height = table.horizontalHeader().sizeHint().height()
        table.setFixedHeight(header_height + max(1, len(names)) * 40 + 6)
        self.overview_empty.set_shown(len(names) == 0)

    def _sync_history_tools(self, names: list[str]) -> None:
        existing = [
            self.history_tool.itemData(i, i18n.RAW_ROLE)
            for i in range(1, self.history_tool.count())
        ]
        if existing == names:
            return
        self.history_tool.blockSignals(True)
        selected = i18n.combo_source_text(self.history_tool)
        self.history_tool.clear()
        self.history_tool.addItem("全部工具")
        self.history_tool.addItems(names)
        index = self.history_tool.findData(selected, i18n.RAW_ROLE)
        self.history_tool.setCurrentIndex(index if index >= 0 else 0)
        self.history_tool.blockSignals(False)
        self.refresh_history_chart()

    def refresh_history_chart(self, *_):
        if not hasattr(self, "history_chart"):
            return
        hours = self.history_range.currentData() or 1
        tool = i18n.combo_source_text(self.history_tool) or "全部工具"
        rows = self.tracker.get_resource_history(hours=hours, tool=tool)
        self.history_chart.set_data(rows)
        tool_display = (
            i18n.translate("全部工具") if tool == "全部工具" else tool
        )
        if rows:
            latest = rows[-1]
            cpu_values = [float(r[1] or 0) for r in rows]
            mem_values = [float(r[2] or 0) for r in rows]
            latest_cpu = float(latest[1] or 0)
            latest_mem = float(latest[2] or 0)
            self.cpu_chip.set_value(
                f"{latest_cpu:.1f}%",
                i18n.translate(
                    "最新 {0}% · 区间峰值 {1}% · 区间最低 {2}%"
                ).format(
                    f"{latest_cpu:.1f}", f"{max(cpu_values):.1f}",
                    f"{min(cpu_values):.1f}",
                ),
            )
            self.mem_chip.set_value(
                f"{latest_mem:,.1f} MB",
                i18n.translate(
                    "最新 {0} MB · 区间峰值 {1} MB · 区间最低 {2} MB"
                ).format(
                    f"{latest_mem:,.1f}", f"{max(mem_values):,.1f}",
                    f"{min(mem_values):,.1f}",
                ),
            )
            latest_time = str(latest[0]).replace("T", " ")
            self.history_note.setText(
                i18n.translate(
                    "最近采样 {0}  ·  当前筛选：{1}  ·  共 {2} 个时间点  ·  "
                    "每 15 秒采样，历史保留 7 天"
                ).format(latest_time, tool_display, len(rows))
            )
        else:
            self.cpu_chip.set_value(
                "—", i18n.translate("当前时间范围内暂无 CPU 采样")
            )
            self.mem_chip.set_value(
                "—", i18n.translate("当前时间范围内暂无内存采样")
            )
            self.history_note.setText(
                i18n.translate(
                    "每 15 秒保存一次资源快照，历史数据保留 7 天。"
                    "首次启动后需要积累数据。"
                )
            )

    # ----------------------------------------------------------------- sessions
    @staticmethod
    def _format_duration(seconds):
        if seconds is None:
            return "—"
        seconds = max(0, int(seconds))
        days, rem = divmod(seconds, 86400)
        hours, rem = divmod(rem, 3600)
        minutes, secs = divmod(rem, 60)
        if days:
            return f"{days}天 {hours:02d}:{minutes:02d}:{secs:02d}"
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"

    def refresh_sessions(self, *_):
        if not hasattr(self, "session_table"):
            return
        counts = self.tracker.get_session_counts()
        total = int(counts["total"] or 0)
        active = int(counts["active"] or 0)
        ended = int(counts["ended"] or 0)
        self.session_total.set_value(str(total))
        self.session_active.set_value(str(active))
        self.session_ended.set_value(str(ended))

        status = i18n.combo_source_text(self.session_filter)
        sessions = self.tracker.get_sessions(status=status)
        table = self.session_table
        header = table.horizontalHeader()
        selected_ids = {
            item.data(Qt.ItemDataRole.UserRole) for item in table.selectedItems()
        } if table.selectedItems() else set()
        sort_section = header.sortIndicatorSection() if header.isSortIndicatorShown() else -1
        sort_order = header.sortIndicatorOrder()
        vscroll = table.verticalScrollBar().value()
        hscroll = table.horizontalScrollBar().value()

        table.blockSignals(True)
        table.setSortingEnabled(False)
        table.setRowCount(0)
        table.setRowCount(len(sessions))
        now = datetime.now()
        for i, session in enumerate(sessions):
            ended_at = session["ended_at"]
            started_text = str(session["started_at"])
            if ended_at:
                end_text = str(ended_at)
                duration = session["duration_seconds"]
                state = "已结束"
                end_key = str(ended_at)
                state_key = 0
            else:
                end_text = "运行中"
                try:
                    started = datetime.fromisoformat(started_text)
                    duration = (now - started).total_seconds()
                except ValueError:
                    duration = None
                state = "运行中"
                end_key = "9999"
                state_key = 1
            duration_value = float(duration) if duration is not None else 0.0
            tool = str(session["tool"])
            peak_cpu = float(session["peak_cpu"])
            peak_mem = float(session["peak_memory_mb"])
            peak_count = int(session["peak_process_count"])
            session_id = int(session["id"])

            items = [
                make_item(tool, sort_value=tool, align=ALIGN_LEFT),
                make_item(str(session["process_name"]), sort_value=str(session["process_name"]), align=ALIGN_LEFT),
                make_item(str(session["root_pid"]), sort_value=int(session["root_pid"]), align=ALIGN_RIGHT),
                make_item(state, sort_value=state_key, align=ALIGN_LEFT),
                make_item(started_text, sort_value=started_text, align=ALIGN_LEFT),
                make_item(end_text, sort_value=end_key, align=ALIGN_LEFT),
                make_item(self._format_duration(duration), sort_value=duration_value, align=ALIGN_RIGHT),
                make_item(f"{peak_cpu:.1f}", sort_value=peak_cpu, align=ALIGN_RIGHT),
                make_item(f"{peak_mem:,.1f}", sort_value=peak_mem, align=ALIGN_RIGHT),
                make_item(str(peak_count), sort_value=peak_count, align=ALIGN_RIGHT),
            ]
            items[0].setData(DOT_COLOR_ROLE, theme.category_color(tool))
            items[1].setToolTip(str(session["process_name"]))
            items[5].setToolTip(str(session["end_reason"] or ""))
            for col, item in enumerate(items):
                item.setData(Qt.ItemDataRole.UserRole, session_id)
                table.setItem(i, col, item)

        table.setSortingEnabled(True)
        table.blockSignals(False)
        if sort_section >= 0:
            table.sortItems(sort_section, sort_order)
        if selected_ids:
            table.clearSelection()
            for row in range(table.rowCount()):
                item = table.item(row, 0)
                if item is not None and item.data(Qt.ItemDataRole.UserRole) in selected_ids:
                    table.selectRow(row)
                    break
        table.verticalScrollBar().setValue(min(vscroll, table.verticalScrollBar().maximum()))
        table.horizontalScrollBar().setValue(min(hscroll, table.horizontalScrollBar().maximum()))
        self.session_empty.set_shown(len(sessions) == 0)

    # ---------------------------------------------------------------- processes
    def render_processes(self, *_):
        if not hasattr(self, "tree"):
            return
        query = self.search.text().strip().lower()
        rows = self.last_rows
        self_pid = os.getpid()
        # Drop checked PIDs that no longer exist so batch-kill never targets a
        # stale/reused PID.
        visible_pids = {row.pid for row in rows}
        self._checked_pids &= visible_pids
        rows_by_pid = {row.pid: row for row in rows}
        children: dict[int, list] = {}
        for row in rows:
            # The monitor's own row always stays a top-level entry so it is
            # visible even when its parent process is filtered out.
            if row.pid == self_pid:
                continue
            children.setdefault(row.ppid, []).append(row)
        for values in children.values():
            values.sort(key=lambda r: (not r.ai_related, r.name.lower(), r.pid))

        matched: set[int] = set()
        if query:
            for row in rows:
                haystack = (
                    f"{row.pid} {row.ppid} {row.name} {row.parent_name} {row.command} "
                    f"{row.ports} {row.category} {process_status_text(row.status)}"
                ).lower()
                if query in haystack:
                    matched.add(row.pid)
            for pid in list(matched):
                if pid == self_pid:
                    continue
                parent = rows_by_pid.get(pid)
                while parent is not None:
                    parent = rows_by_pid.get(parent.ppid)
                    # Guard against parent cycles (e.g. kernel_task PID 0 is
                    # its own parent); without this the loop never terminates.
                    if parent is None or parent.pid in matched:
                        break
                    matched.add(parent.pid)

        tree = self.tree

        # Default-expanded nodes: AI-related rows and their ancestors, plus any
        # search matches. Everything else stays collapsed so an "all processes"
        # tree (1000+ nodes) never paints thousands of rows on every refresh.
        expand_pids: set[int] = set()
        for row in rows:
            if not row.ai_related or row.pid == self_pid:
                continue
            pid = row.pid
            while pid not in expand_pids:
                expand_pids.add(pid)
                parent = rows_by_pid.get(pid)
                if parent is None:
                    break
                pid = parent.ppid
        if query:
            expand_pids |= matched

        # Remember interaction state so the periodic rebuild does not jump.
        collapsed: set[int] = set()
        expanded: set[int] = set()

        def collect_state(item: QTreeWidgetItem) -> None:
            for i in range(item.childCount()):
                child = item.child(i)
                if child.childCount():
                    pid = child.data(0, Qt.ItemDataRole.UserRole)
                    (collapsed if not child.isExpanded() else expanded).add(pid)
                collect_state(child)

        for i in range(tree.topLevelItemCount()):
            top = tree.topLevelItem(i)
            if top.childCount():
                pid = top.data(0, Qt.ItemDataRole.UserRole)
                (collapsed if not top.isExpanded() else expanded).add(pid)
            collect_state(top)
        current = tree.currentItem()
        selected_pids: set[int] = set()
        if current is not None:
            current_pid = current.data(0, Qt.ItemDataRole.UserRole)
            if current_pid is not None:
                selected_pids.add(current_pid)
        for item in tree.selectedItems():
            pid = item.data(0, Qt.ItemDataRole.UserRole)
            if pid is not None:
                selected_pids.add(pid)
        vscroll = tree.verticalScrollBar().value()
        hscroll = tree.horizontalScrollBar().value()
        header = tree.header()
        sort_section = header.sortIndicatorSection() if header.isSortIndicatorShown() else -1
        sort_order = header.sortIndicatorOrder()

        command_font = theme.mono_font(12)
        tree.blockSignals(True)
        tree.setUpdatesEnabled(False)
        tree.setSortingEnabled(False)
        tree.clear()
        visited: set[int] = set()
        selected_items: dict[int, QTreeWidgetItem] = {}

        def add_node(row, parent_item: QTreeWidgetItem | None = None) -> None:
            if row.pid in visited:
                return
            visited.add(row.pid)
            is_root = row.pid == row.root_pid and row.ai_related
            is_self = row.pid == self_pid
            is_group_root = row.pid == row.root_pid
            is_system = getattr(row, "is_system", False)
            idle_seconds = getattr(row, "idle_seconds", None)
            try:
                port_key = int(row.ports.split(",")[0].strip()) if row.ports else -1
            except ValueError:
                port_key = -1
            cells = [
                (f"{row.name}  [{row.pid}]", ALIGN_LEFT, (row.name.lower(), int(row.pid))),
                (str(row.ppid), ALIGN_RIGHT, int(row.ppid)),
                (row.category or "", ALIGN_CENTER, (row.category or "").lower()),
                (row.category or "—", ALIGN_LEFT, (row.category or "").lower()),
                ("系统" if is_system else "用户", ALIGN_LEFT, int(is_system)),
                (f"{row.cpu:.1f}", ALIGN_RIGHT, float(row.cpu)),
                (f"{row.memory_mb:,.1f}", ALIGN_RIGHT, float(row.memory_mb)),
                (f"{getattr(row, 'vsz_mb', 0.0):,.1f}", ALIGN_RIGHT, float(getattr(row, "vsz_mb", 0.0))),
                (format_idle_duration(idle_seconds), ALIGN_RIGHT, float(idle_seconds) if idle_seconds is not None else -1.0),
                (f"{row.total_cpu:.1f}" if is_group_root else "—", ALIGN_RIGHT, float(row.total_cpu) if is_group_root else -1.0),
                (f"{row.total_memory_mb:,.1f}" if is_group_root else "—", ALIGN_RIGHT, float(row.total_memory_mb) if is_group_root else -1.0),
                (row.started, ALIGN_LEFT, str(row.started)),
                (process_status_text(row.status), ALIGN_LEFT, str(row.status or "").lower()),
                (row.ports or "—", ALIGN_RIGHT, port_key),
                (row.command or "—", ALIGN_LEFT, (row.command or "").lower()),
            ]
            item = SortableTreeWidgetItem([text for text, _, _ in cells])
            item.setSizeHint(0, QSize(0, PROCESS_ROW_HEIGHT))
            for col, (_, align, sort_key) in enumerate(cells):
                item.setData(col, Qt.ItemDataRole.TextAlignmentRole, align)
                item.setData(col, SORT_ROLE, sort_key)
            item.setData(0, Qt.ItemDataRole.UserRole, row.pid)
            item.setData(2, LOGO_KEY_ROLE, logo_key_for_category(row.category) or "")
            item.setData(3, DOT_COLOR_ROLE, theme.category_color(row.category))
            # Checkbox marks processes for batch termination (survives refreshes).
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Checked if row.pid in self._checked_pids else Qt.CheckState.Unchecked)
            item.setToolTip(0, row.command or row.name)
            item.setToolTip(2, row.category or "")
            item.setToolTip(4, "系统进程：由 root 或系统账户运行，结束前请谨慎" if is_system else "用户进程")
            if is_self:
                item.setToolTip(3, "监控自身：当前运行的 AI Process Monitor 进程")
            item.setToolTip(14, row.command or "")
            item.setFont(14, QFont(command_font))
            item.setForeground(14, QColor(theme.TEXT_SECONDARY))
            for col in (1, 5, 6, 7, 8, 9, 10, 13):
                item.setForeground(col, QColor(theme.TEXT_SOFT))
            if is_root:
                name_font = item.font(0)
                name_font.setBold(True)
                item.setFont(0, name_font)
                item.setForeground(0, QColor(theme.ACCENT_HOVER))
            elif is_self:
                name_font = item.font(0)
                name_font.setBold(True)
                item.setFont(0, name_font)
            if parent_item is None:
                tree.addTopLevelItem(item)
            else:
                parent_item.addChild(item)
            if row.pid in selected_pids:
                selected_items[row.pid] = item
            for child in children.get(row.pid, []):
                if not query or child.pid in matched:
                    add_node(child, item)
            if item.childCount():
                item.setExpanded(
                    row.pid not in collapsed
                    and (row.pid in expanded or row.pid in expand_pids)
                )

        for row in sorted(rows, key=lambda r: (r.ppid, r.pid)):
            if (
                row.pid not in visited
                and (row.pid == self_pid or row.ppid not in rows_by_pid)
                and (not query or row.pid in matched)
            ):
                add_node(row)
        for row in rows:
            if row.pid not in visited and (not query or row.pid in matched):
                add_node(row)

        tree.setSortingEnabled(True)
        if sort_section >= 0:
            tree.sortItems(sort_section, sort_order)
        tree.setUpdatesEnabled(True)
        tree.blockSignals(False)
        if selected_items:
            tree.setCurrentItem(next(iter(selected_items.values())))
            for item in selected_items.values():
                item.setSelected(True)
        tree.verticalScrollBar().setValue(min(vscroll, tree.verticalScrollBar().maximum()))
        tree.horizontalScrollBar().setValue(min(hscroll, tree.horizontalScrollBar().maximum()))
        self.process_empty.set_shown(tree.topLevelItemCount() == 0)
        self._update_kill_button()

    # ------------------------------------------------------------- process kill
    def _selected_process_rows(self) -> list:
        """Collect rows for the currently selected (highlighted) process items."""
        tree = getattr(self, "tree", None)
        if tree is None:
            return []
        rows: list = []
        seen: set[int] = set()
        for item in tree.selectedItems():
            pid = item.data(0, Qt.ItemDataRole.UserRole)
            if pid is None or pid in seen:
                continue
            seen.add(pid)
            row = next((r for r in self.last_rows if r.pid == pid), None)
            if row is not None:
                rows.append(row)
        return rows

    def _kill_target_rows(self) -> list:
        """Rows to terminate: explicitly checked rows, else selected rows."""
        rows: list = []
        if self._checked_pids:
            rows_by_pid = {r.pid: r for r in self.last_rows}
            for pid in sorted(self._checked_pids):
                row = rows_by_pid.get(pid)
                if row is not None:
                    rows.append(row)
        return rows or self._selected_process_rows()

    def _on_tree_selection_changed(self, *_args) -> None:
        self._update_kill_button()

    def _on_tree_item_changed(self, item, column) -> None:
        """Track checkbox toggles so batch-kill marks survive refresh rebuilds."""
        if column != 0:
            return
        pid = item.data(0, Qt.ItemDataRole.UserRole)
        if pid is None:
            return
        if item.checkState(0) == Qt.CheckState.Checked:
            self._checked_pids.add(pid)
        else:
            self._checked_pids.discard(pid)
        self._update_kill_button()

    def _clear_checked(self) -> None:
        self._checked_pids.clear()
        tree = getattr(self, "tree", None)
        if tree is not None:
            tree.blockSignals(True)
            for i in range(tree.topLevelItemCount()):
                self._uncheck_item_recursive(tree.topLevelItem(i))
            tree.blockSignals(False)
        self._update_kill_button()

    def _uncheck_item_recursive(self, item) -> None:
        item.setCheckState(0, Qt.CheckState.Unchecked)
        for i in range(item.childCount()):
            self._uncheck_item_recursive(item.child(i))

    def _update_kill_button(self) -> None:
        button = getattr(self, "kill_btn", None)
        clear_button = getattr(self, "clear_check_btn", None)
        has_target = bool(self._kill_target_rows())
        if button is not None:
            button.setEnabled(has_target)
        if clear_button is not None:
            clear_button.setEnabled(bool(self._checked_pids))

    def _descendant_pids(self, pid: int) -> list[int]:
        children: dict[int, list[int]] = {}
        for row in self.all_rows:
            children.setdefault(row.ppid, []).append(row.pid)
        result: list[int] = []
        seen = {pid}
        stack = list(children.get(pid, []))
        while stack:
            child = stack.pop()
            if child in seen:
                continue
            seen.add(child)
            result.append(child)
            stack.extend(children.get(child, []))
        return result

    def _kill_selected_process(self) -> None:
        rows = self._kill_target_rows()
        if rows:
            self._kill_processes(rows, force=False, include_children=False)

    def _kill_process(self, row, *, force: bool, include_children: bool) -> bool:
        return self._kill_processes([row], force=force, include_children=include_children)

    def _kill_processes(self, rows, *, force: bool, include_children: bool) -> bool:
        rows = list(rows)
        if not rows:
            return False
        child_count = sum(len(self._descendant_pids(r.pid)) for r in rows) if include_children else 0
        host = QApplication.activeModalWidget() or self
        if len(rows) == 1:
            confirm = KillConfirmDialog(
                rows[0],
                force=force,
                include_children=include_children,
                child_count=child_count,
                parent=host,
            )
        else:
            confirm = KillBatchConfirmDialog(
                rows,
                force=force,
                include_children=include_children,
                child_count=child_count,
                parent=host,
            )
        if confirm.exec() != QDialog.DialogCode.Accepted:
            return False
        all_ok = True
        for row in rows:
            ok, message = terminate_process(
                row.pid,
                force=force,
                include_children=include_children,
                expected_create_time=getattr(row, "create_time", None),
            )
            self.statusBar().showMessage(message, 6000)
            if not ok:
                all_ok = False
                QMessageBox.warning(host, "结束进程失败", message)
        if all_ok:
            QTimer.singleShot(250, self.refresh)
            QTimer.singleShot(1200, self.refresh)
        return all_ok

    def _show_process_context_menu(self, pos) -> None:
        tree = self.tree
        item = tree.itemAt(pos)
        if item is None:
            return
        tree.setCurrentItem(item)
        pid = item.data(0, Qt.ItemDataRole.UserRole)
        row = next((r for r in self.last_rows if r.pid == pid), None)
        if row is None:
            return
        child_count = len(self._descendant_pids(row.pid))
        menu = QMenu(tree)
        detail_action = menu.addAction("查看进程详情")
        detail_action.setData("detail")
        menu.addSeparator()
        term_action = menu.addAction(
            platform_support.terminate_action_label(False, False)
        )
        term_action.setData("term")
        kill_action = menu.addAction(
            platform_support.terminate_action_label(True, False)
        )
        kill_action.setData("kill")
        if child_count:
            menu.addSeparator()
            tree_term_action = menu.addAction(
                i18n.translate("{0}，含 {1} 个子进程").format(
                    platform_support.terminate_action_label(False, True),
                    child_count,
                )
            )
            tree_term_action.setData("tree-term")
            tree_kill_action = menu.addAction(
                i18n.translate("{0}，含 {1} 个子进程").format(
                    platform_support.terminate_action_label(True, True),
                    child_count,
                )
            )
            tree_kill_action.setData("tree-kill")
        chosen = menu.exec(tree.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        choice = chosen.data()
        if choice == "detail":
            self._show_process_detail(row)
        elif choice == "term":
            self._kill_process(row, force=False, include_children=False)
        elif choice == "kill":
            self._kill_process(row, force=True, include_children=False)
        elif choice == "tree-term":
            self._kill_process(row, force=False, include_children=True)
        elif choice == "tree-kill":
            self._kill_process(row, force=True, include_children=True)

    def _show_process_detail(self, row) -> None:
        refresh_process_row_details(row)
        if row.pid == os.getpid():
            row.category = SELF_PROCESS_CATEGORY
        child_count = len(self._descendant_pids(row.pid))
        dialog = ProcessDetailDialog(
            row,
            self,
            on_kill=lambda force, include_children: self._kill_process(
                row, force=force, include_children=include_children
            ),
            child_count=child_count,
            refresh_interval_text=format_refresh_interval(self._refresh_interval_ms),
        )
        dialog.exec()

    def show_process_detail(self, item, column):
        pid = item.data(0, Qt.ItemDataRole.UserRole)
        row = next((r for r in self.last_rows if r.pid == pid), None)
        if row:
            self._show_process_detail(row)

    def _show_process_by_pid(self, pid: int) -> None:
        """Open process details from the Port Monitor tab."""
        row = next((r for r in self.all_rows if r.pid == pid), None)
        if row is None:
            row = next((r for r in self.last_rows if r.pid == pid), None)
        if row is None:
            row = collect_process_row(pid)
        if row is None:
            QMessageBox.information(
                self, "无法查看进程",
                f"无法读取 PID {pid} 的进程信息。\n"
                "进程可能已退出，或当前权限不足。",
            )
            return
        row = self._display_process_row(row)
        labels: list[str] = []
        for entry in getattr(self.port_monitor, "_entries", []):
            if entry.pid != pid:
                continue
            label = f"{entry.port}/{entry.protocol}"
            if label not in labels:
                labels.append(label)
        if labels:
            row.ports = ", ".join(labels)
        self._show_process_detail(row)

    def _locate_process_by_pid(self, pid: int) -> None:
        """Jump from Port Monitor to the matching row in the process tab."""
        # Ports are opened by all kinds of processes, not only AI tools, so
        # make sure the process tab is showing the full process list.
        if self.ai_only.isChecked():
            self.ai_only.setChecked(False)
        self.search.setText(str(pid))
        self.tabs.setCurrentWidget(self.process_tab)
        self.refresh()

    def open_tool_in_process_tab(self, row, column):
        name_item = self.overview_table.item(row, 0)
        if not name_item:
            return
        name = name_item.text()
        self.search.setText(name)
        self.tabs.setCurrentWidget(self.process_tab)

    # ------------------------------------------------------------------ launchd
    @staticmethod
    def _service_state(service: dict) -> tuple[str, int]:
        """Map a service record to a display state + sort key."""
        if service.get("state_label"):
            return str(service["state_label"]), int(service.get("state_sort", 1))
        if service["running"]:
            return "运行中", 0
        try:
            code = int(service["exit_status"])
        except (TypeError, ValueError):
            code = 0
        return ("已退出", 2) if code != 0 else ("已注册", 1)

    def refresh_launchctl(self):
        self._launch_request_id += 1
        request_id = self._launch_request_id
        self.launch_button.setEnabled(False)
        self.launch_button.setText("读取中…")
        task = LaunchTask(request_id)
        task.signals.done.connect(self._on_launch_loaded)
        self._launch_tasks[request_id] = task
        QThreadPool.globalInstance().start(task)

    def _on_launch_loaded(self, request_id: int, data: dict) -> None:
        self._launch_tasks.pop(request_id, None)
        if self._closing or request_id != self._launch_request_id:
            return
        self._user_services = list(data.get("user", []))
        self._system_services = list(data.get("system", []))
        self._system_note = data.get("system_note", "") or data.get("user_note", "")
        self.launch_button.setEnabled(True)
        self.launch_button.setText("刷新")
        self._refresh_launch_ui()

    def _read_system_services(self) -> None:
        """Prompt for admin credentials, then read system-level services."""
        if self._windows_services:
            return
        dialog = PasswordDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        mode, secret = dialog.result()
        self._launch_request_id += 1
        request_id = self._launch_request_id
        self.system_button.setEnabled(False)
        self.system_button.setText("读取中…")
        task = SystemLaunchTask(
            request_id,
            password=secret if mode == "password" else None,
            native=mode == "native",
        )
        task.signals.done.connect(self._on_system_launch_loaded)
        self._launch_tasks[request_id] = task
        QThreadPool.globalInstance().start(task)

    def _on_system_launch_loaded(self, request_id: int, data: dict) -> None:
        self._launch_tasks.pop(request_id, None)
        if self._closing or request_id != self._launch_request_id:
            return
        services = list(data.get("services", []))
        note = data.get("note", "")
        if note:
            self._system_note = note
        else:
            self._system_note = ""
            self._system_services = services
        self._refresh_launch_ui()

    def _launch_summary(self) -> str:
        if self._windows_services:
            services = self._system_services
            running = sum(1 for service in services if service.get("running"))
            note = self._system_note or ""
            if note:
                return i18n.translate(note)
            return i18n.translate(
                "Windows 服务 {0} 个 · 运行中 {1} 个 · 只读"
            ).format(len(services), running)
        parts = [
            i18n.translate("用户级服务 {0} 个").format(len(self._user_services))
        ]
        if self._system_note:
            parts.append(
                i18n.translate("系统级：{0}").format(
                    i18n.translate(self._system_note)
                )
            )
        else:
            parts.append(
                i18n.translate("系统级服务 {0} 个").format(
                    len(self._system_services)
                )
            )
        return " · ".join(parts)

    def _refresh_launch_ui(self) -> None:
        self._render_launch_table()
        self.launch_note.setText(self._launch_summary())
        if self._windows_services:
            self.system_button.setVisible(False)
            return
        self.system_button.setEnabled(True)
        needs_password = self._system_note == "需要管理员密码"
        self.system_button.setText("读取系统级（需密码）" if needs_password else "读取系统级")

    def _render_launch_table(self) -> None:
        if not hasattr(self, "launch_table"):
            return
        query = self.launch_filter.text().strip().lower()
        combined: list[tuple[str, dict]] = []
        for service in self._user_services:
            combined.append(("用户级", service))
        for service in self._system_services:
            combined.append(("系统级", service))

        if query:
            combined = [
                (level, service) for level, service in combined
                if query in service["label"].lower()
                or query in service.get("service_name", "").lower()
                or query in service.get("program", "").lower()
                or query in service.get("binpath", "").lower()
                or (service["pid"] is not None and query in str(service["pid"]))
            ]

        table = self.launch_table
        header = table.horizontalHeader()
        sort_section = header.sortIndicatorSection() if header.isSortIndicatorShown() else -1
        sort_order = header.sortIndicatorOrder()

        table.blockSignals(True)
        table.setSortingEnabled(False)
        table.setRowCount(0)
        table.setRowCount(len(combined))
        for i, (level, service) in enumerate(combined):
            state, state_key = self._service_state(service)
            pid_text = str(service["pid"]) if service["pid"] is not None else "—"
            if self._windows_services:
                exit_text = service.get("start_type") or "—"
                exit_key = exit_text.lower()
                level_text = "系统级"
            else:
                exit_text = "—" if service["running"] else service["exit_status"]
                try:
                    exit_key = int(service["exit_status"])
                except (TypeError, ValueError):
                    exit_key = -1
                level_text = level
            program = service.get("program") or "—"
            values = [
                (level_text, level_text),
                (state, state_key),
                (program, program.lower()),
                (service["label"], service["label"].lower()),
                (pid_text, int(service["pid"]) if service["pid"] is not None else -1),
                (exit_text, exit_key),
            ]
            for col, (text, sort_key) in enumerate(values):
                align = ALIGN_LEFT if col < 4 else ALIGN_RIGHT
                table.setItem(i, col, make_item(text, sort_value=sort_key, align=align))
        table.setSortingEnabled(True)
        if sort_section >= 0:
            table.sortItems(sort_section, sort_order)
        table.blockSignals(False)
        self.launch_empty.set_shown(len(combined) == 0)

    def _apply_launch_filter(self, *_):
        self._render_launch_table()

    # ------------------------------------------------------------ window / tray
    def _is_background_mode(self) -> bool:
        """True when the window is hidden to the menu bar or minimized."""
        return self.isMinimized() or not self.isVisible()

    def _effective_refresh_interval(self) -> int:
        if self._is_background_mode():
            return max(self._refresh_interval_ms, BACKGROUND_REFRESH_INTERVAL_MS)
        return self._refresh_interval_ms

    def _update_refresh_timer(self) -> None:
        timer = getattr(self, "timer", None)
        if timer is None:
            return
        if self._closing or self._paused:
            timer.stop()
            return
        interval = self._effective_refresh_interval()
        if not timer.isActive() or timer.interval() != interval:
            timer.start(interval)

    def _sync_child_activity(self) -> None:
        for attr in (
            "port_monitor", "config_center", "environment_center", "hf_cache",
            "ollama_cache",
        ):
            widget = getattr(self, attr, None)
            sync = getattr(widget, "sync_activity", None)
            if callable(sync):
                sync()

    def showEvent(self, event):
        super().showEvent(event)
        first = not self._shown_once
        self._shown_once = True
        self._was_minimized = self.isMinimized()
        self._update_refresh_timer()
        self._sync_child_activity()
        if not first:
            # Hidden ticks skip card/menu rebuilds; make sure the restored
            # window immediately reflects the latest collected rows.
            self._update_summary_and_status()
            self._request_auto_refresh()
        self._refresh_visible()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._was_minimized = self.isMinimized()
        self._update_refresh_timer()
        self._sync_child_activity()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange:
            # Focus can return from another app without any window state
            # change (Cmd-Tab / Dock click). Treat that as a foreground return
            # and request a coalesced scan so the visible data is refreshed.
            if (
                self.isActiveWindow()
                and self.isVisible()
                and not self._closing
                and hasattr(self, "timer")
            ):
                self._request_auto_refresh()
            return
        if event.type() != QEvent.Type.WindowStateChange:
            return
        if not hasattr(self, "timer"):
            return
        minimized = self.isMinimized()
        was_minimized = getattr(self, "_was_minimized", False)
        self._was_minimized = minimized
        self._update_refresh_timer()
        self._sync_child_activity()
        if (
            was_minimized
            and not minimized
            and self.isVisible()
            and not self._closing
        ):
            self._update_summary_and_status()
            self._request_auto_refresh()
            self._refresh_visible()

    def _hide_to_menubar(self) -> None:
        menubar = getattr(self, "menubar", None)
        if menubar is not None and menubar.is_tray_available():
            menubar.minimize_to_menubar()

    def show_window(self, tab_index: int | None = None, search: str | None = None) -> None:
        """Show/restore the main window (called from the menu bar)."""
        if tab_index is not None and 0 <= tab_index < self.tabs.count():
            self.tabs.setCurrentIndex(tab_index)
        if search is not None:
            self.search.setText(search)
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()

    def set_auto_refresh(self, enabled: bool) -> None:
        enabled = bool(enabled)
        self._paused = not enabled
        self._settings.setValue(AUTO_REFRESH_KEY, enabled)
        self._settings.sync()
        toggle = getattr(self, "settings_pause_toggle", None)
        if toggle is not None:
            toggle.set_checked_silently(self._paused)
        if not self._closing:
            if enabled:
                self._update_refresh_timer()
            else:
                self.timer.stop()
        self._update_summary_and_status()

    def quit_app(self) -> None:
        """Really quit the app (menu bar "退出" / Cmd+Q)."""
        self._force_quit = True
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _cleanup(self) -> None:
        if self._cleaned_up:
            return
        self._cleaned_up = True
        self._closing = True
        try:
            i18n.remove_language_listener(self._on_language_changed)
            theme.remove_theme_listener(self._on_theme_changed)
        except Exception:
            pass
        if hasattr(self, "timer"):
            self.timer.stop()
        if hasattr(self, "_profile_flush_timer"):
            self._profile_flush_timer.stop()
        self._persist_self_profile()
        for attr in ("hf_cache", "ollama_cache"):
            cache_widget = getattr(self, attr, None)
            if cache_widget is not None:
                try:
                    cache_widget.shutdown()
                except Exception:
                    pass
        menubar = getattr(self, "menubar", None)
        if menubar is not None:
            menubar.hide()
        thread = getattr(self, "_scan_thread", None)
        if thread is not None and thread.isRunning():
            thread.quit()
            if not thread.wait(4000):
                thread.requestInterruption()
                thread.quit()
                thread.wait(1000)
        try:
            self.tracker.close()
        except Exception:
            pass

    def closeEvent(self, event):
        menubar = getattr(self, "menubar", None)
        if (
            not self._force_quit
            and menubar is not None
            and menubar.is_tray_available()
            and menubar.stay_on_close
        ):
            # Close button / Cmd+W: stay alive in the menu bar like cc-switch.
            event.ignore()
            menubar.minimize_to_menubar()
            return
        self._cleanup()
        event.accept()
        app = QApplication.instance()
        if app is not None:
            app.quit()


def main():
    smoke_test = "--smoke-test" in sys.argv[1:]
    app = QApplication(sys.argv)
    if platform_support.is_macos():
        # Work around the Qt Cocoa accessibility crash only where it applies;
        # Windows keeps Qt's native item-view accessibility.
        install_safe_item_view_accessibility()
    app.setApplicationName("AI Process Monitor")
    app.setQuitOnLastWindowClosed(False)
    settings = create_settings()
    i18n.load_language_setting(settings)
    theme.apply_theme(
        app,
        theme.normalize_theme(settings.value(theme.THEME_KEY, theme.DEFAULT_THEME)),
    )
    window = MainWindow()
    window.show()
    if smoke_test:
        # Used by packaging CI to verify that a frozen build can start its UI
        # offscreen and shut down cleanly without leaving a running app.
        QTimer.singleShot(350, window.quit_app)
        code = app.exec()
        QThreadPool.globalInstance().waitForDone(3000)
        sys.exit(code)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
