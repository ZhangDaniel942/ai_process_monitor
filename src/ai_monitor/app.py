from __future__ import annotations

import sys
from datetime import datetime

from PySide6.QtCore import (
    QObject, QRunnable, Qt, QThread, QThreadPool, QTimer, Signal, Slot,
)
from PySide6.QtGui import QColor, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QFrame, QGridLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox,
    QPlainTextEdit, QPushButton, QTableWidget, QTabWidget, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .chart import HistoryChart
from .collector import (
    collect_launch_agents, collect_processes, enrich_ports, terminate_process,
)
from .dialogs import KillConfirmDialog, ProcessDetailDialog
from .menubar import MenuBarController, create_settings
from .theme import (
    ACCENT_HOVER, AMBER, BLUE, CPU_COLOR, GREEN, MEMORY_COLOR, SLATE, VIOLET,
    apply_theme, category_color, mono_font,
)
from .tracker import LifecycleTracker
from .widgets import (
    ALIGN_LEFT, ALIGN_RIGHT, DOT_COLOR_ROLE, SORT_ROLE, BrandMark, DotDelegate,
    EmptyOverlay, LegendChip, MetricCard, PillDelegate, SortableTreeWidgetItem,
    StyledComboBox, ToggleSwitch, format_idle_duration, make_item,
    process_status_text, search_icon,
)


REFRESH_INTERVAL_KEY = "monitor/refresh_interval_ms"
DEFAULT_REFRESH_INTERVAL_MS = 2500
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

    @Slot(int)
    def scan(self, scan_id: int) -> None:
        try:
            rows = collect_processes(ai_only=False)
            enrich_ports(rows)
        except Exception as exc:  # keep the UI alive if a scan fails
            self.failed.emit(scan_id, f"{type(exc).__name__}: {exc}")
            return
        self.finished.emit(scan_id, rows)


class LaunchSignals(QObject):
    done = Signal(int, str, str)


class LaunchTask(QRunnable):
    """Reads launchctl output in the global thread pool."""

    def __init__(self, request_id: int):
        super().__init__()
        self.request_id = request_id
        self.signals = LaunchSignals()

    def run(self) -> None:
        try:
            output, note = collect_launch_agents()
        except Exception as exc:
            output, note = f"读取失败：{exc}", ""
        self.signals.done.emit(self.request_id, output, note)


class MainWindow(QMainWindow):
    scan_requested = Signal(int)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("AI Process Monitor")
        self.resize(1600, 940)
        self.setMinimumSize(1120, 720)
        self.statusBar().setSizeGripEnabled(False)
        self._settings = create_settings()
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
        self._launch_tasks: dict[int, LaunchTask] = {}
        self._launch_full_text = ""
        self._force_quit = False
        self._paused = False
        self._last_updated_at = "--:--:--"
        self._last_error: str | None = None
        self._cleaned_up = False

        central = QWidget()
        central.setObjectName("centralRoot")
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(24, 18, 24, 18)
        root.setSpacing(12)
        root.addLayout(self._build_header())
        root.addLayout(self._build_toolbar())

        self.tabs = QTabWidget()
        self.tabs.setObjectName("mainTabs")
        root.addWidget(self.tabs, 1)
        self._build_overview_tab()
        self._build_process_tab()
        self._build_session_tab()
        self._build_launch_tab()
        self._build_about_tab()
        self.tabs.currentChanged.connect(self._on_tab_changed)

        # macOS menu bar (status item), modeled after cc-switch's tray.
        self.menubar = MenuBarController(self)
        self.hide_btn.setVisible(self.menubar.is_tray_available())

        # Keyboard shortcuts
        for sequence in ("Meta+R", "Ctrl+R", "F5"):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.activated.connect(self.refresh)
        find_shortcut = QShortcut(QKeySequence("Meta+F"), self)
        find_shortcut.activated.connect(self._focus_search)
        close_shortcut = QShortcut(QKeySequence("Meta+W"), self)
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
        self.timer.start(self._refresh_interval_ms)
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

    # ------------------------------------------------------------------ layout
    def _build_header(self) -> QHBoxLayout:
        header = QHBoxLayout()
        header.setSpacing(12)
        header.addWidget(BrandMark(40))
        titles = QVBoxLayout()
        titles.setSpacing(1)
        title = QLabel("AI Process Monitor")
        title.setObjectName("appTitle")
        subtitle = QLabel("macOS · AI 进程、资源占用与 Agent 会话实时监控")
        subtitle.setObjectName("appSubtitle")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        header.addLayout(titles)
        header.addStretch(1)

        pill = QFrame()
        pill.setObjectName("statusPill")
        pill_layout = QHBoxLayout(pill)
        pill_layout.setContentsMargins(13, 8, 14, 8)
        pill_layout.setSpacing(8)
        self.status_dot = QLabel()
        self.status_dot.setFixedSize(8, 8)
        self.status_dot.setStyleSheet("background: #10B981; border-radius: 4px;")
        self.status_label = QLabel("正在初始化…")
        self.status_label.setObjectName("statusText")
        pill_layout.addWidget(self.status_dot)
        pill_layout.addWidget(self.status_label)
        header.addWidget(pill, 0, Qt.AlignmentFlag.AlignVCenter)
        return header

    def _build_toolbar(self) -> QHBoxLayout:
        bar = QHBoxLayout()
        bar.setSpacing(12)
        self.search = QLineEdit()
        self.search.setObjectName("searchBox")
        self.search.setPlaceholderText("搜索进程名、命令、PID、端口、分类…")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(search_icon(), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setMinimumWidth(260)
        self.search.setMaximumWidth(560)
        self.search.textChanged.connect(self.render_processes)
        bar.addWidget(self.search, 1)

        self.ai_only = ToggleSwitch("仅显示 AI 相关进程")
        self.ai_only.setChecked(True)
        self.ai_only.setToolTip("关闭后会在进程树中显示系统内所有进程")
        self.ai_only.toggled.connect(self._on_ai_only_toggled)
        bar.addWidget(self.ai_only)
        bar.addStretch(1)

        interval_label = QLabel("刷新间隔")
        interval_label.setObjectName("toolbarLabel")
        bar.addWidget(interval_label)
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

        self.kill_btn = QPushButton("结束选中进程")
        self.kill_btn.setObjectName("dangerOutlineButton")
        self.kill_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.kill_btn.setEnabled(False)
        self.kill_btn.setToolTip(
            "结束「进程监控」中选中的进程（发送 SIGTERM，Delete 快捷键）；"
            "右键可选择强制结束或结束进程树"
        )
        self.kill_btn.clicked.connect(self._kill_selected_process)
        bar.addWidget(self.kill_btn)

        self.hide_btn = QPushButton("隐藏到菜单栏")
        self.hide_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hide_btn.setToolTip("隐藏主窗口并驻留菜单栏，监控继续在后台运行（⌘W）")
        self.hide_btn.clicked.connect(self._hide_to_menubar)
        bar.addWidget(self.hide_btn)

        self.refresh_btn = QPushButton("立即刷新")
        self.refresh_btn.setObjectName("primaryButton")
        self.refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_btn.setToolTip("立即重新采集进程信息（⌘R 或 F5）")
        self.refresh_btn.clicked.connect(self.refresh)
        bar.addWidget(self.refresh_btn)
        return bar

    def _build_overview_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 10, 0, 0)
        layout.setSpacing(12)

        cards = QHBoxLayout()
        cards.setSpacing(12)
        self.card_tools = MetricCard("AI 工具组", accent=BLUE, unit="组", caption="按工具分类汇总")
        self.card_processes = MetricCard("AI 相关进程", accent=VIOLET, unit="个", caption="含归属 AI 主进程的子进程")
        self.card_memory = MetricCard("AI 进程总内存", accent=AMBER, unit="MB", caption="各工具进程组内存合计")
        self.card_cpu = MetricCard("AI 进程组 CPU", accent=GREEN, unit="%", caption="各工具进程组 CPU 合计")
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
            self.overview_table.horizontalHeaderItem(col).setTextAlignment(align)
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
        self.cpu_chip = LegendChip("CPU", CPU_COLOR)
        self.mem_chip = LegendChip("内存", MEMORY_COLOR)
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
        self.summary = QLabel("正在采集进程信息…")
        self.summary.setObjectName("summaryBar")
        layout.addWidget(self.summary)

        panel = QFrame()
        panel.setObjectName("panel")
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(16, 12, 16, 12)
        panel_layout.setSpacing(0)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(13)
        self.tree.setHeaderLabels([
            "进程 / PID", "PPID", "分类", "CPU %", "RSS MB", "VSZ MB",
            "空闲时长", "组 CPU %", "组内存 MB", "启动时间", "状态",
            "监听端口", "命令行",
        ])
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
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
            0: 236, 1: 70, 2: 110, 3: 66, 4: 80, 5: 96, 6: 106,
            7: 84, 8: 94, 9: 160, 10: 86, 11: 84,
        }
        for col, width in widths.items():
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
            self.tree.setColumnWidth(col, width)
        header.setSectionResizeMode(12, QHeaderView.ResizeMode.Stretch)
        header.setSortIndicator(0, Qt.SortOrder.AscendingOrder)
        aligns = {
            0: ALIGN_LEFT, 1: ALIGN_RIGHT, 2: ALIGN_LEFT, 3: ALIGN_RIGHT,
            4: ALIGN_RIGHT, 5: ALIGN_RIGHT, 6: ALIGN_RIGHT, 7: ALIGN_RIGHT,
            8: ALIGN_RIGHT, 9: ALIGN_LEFT, 10: ALIGN_LEFT, 11: ALIGN_RIGHT,
            12: ALIGN_LEFT,
        }
        tree_model = self.tree.model()
        for col, align in aligns.items():
            tree_model.setHeaderData(col, Qt.Orientation.Horizontal, align, Qt.ItemDataRole.TextAlignmentRole)
        tree_model.setHeaderData(4, Qt.Orientation.Horizontal, "RSS MB：实际驻留物理内存", Qt.ItemDataRole.ToolTipRole)
        tree_model.setHeaderData(5, Qt.Orientation.Horizontal, "VSZ MB：虚拟内存大小", Qt.ItemDataRole.ToolTipRole)
        tree_model.setHeaderData(6, Qt.Orientation.Horizontal, "空闲时长：连续未使用 CPU 的时长（CPU < 0.5% 视为空闲，按 PID + 启动时间持久化跟踪）", Qt.ItemDataRole.ToolTipRole)
        tree_model.setHeaderData(7, Qt.Orientation.Horizontal, "进程组 CPU %：AI 主进程及其所有子进程的 CPU 合计（仅主进程行显示）", Qt.ItemDataRole.ToolTipRole)
        tree_model.setHeaderData(8, Qt.Orientation.Horizontal, "进程组内存 MB：AI 主进程及其所有子进程的 RSS 内存合计（仅主进程行显示）", Qt.ItemDataRole.ToolTipRole)
        tree_model.setHeaderData(12, Qt.Orientation.Horizontal, "完整命令行，悬停可查看", Qt.ItemDataRole.ToolTipRole)
        self.tree.setItemDelegateForColumn(2, DotDelegate(self.tree))
        self.tree.setItemDelegateForColumn(10, PillDelegate(self.tree))
        self.tree.itemDoubleClicked.connect(self.show_process_detail)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._show_process_context_menu)
        self.tree.currentItemChanged.connect(self._on_tree_selection_changed)
        panel_layout.addWidget(self.tree)
        self.process_empty = EmptyOverlay(self.tree.viewport(), "没有符合条件的进程")
        layout.addWidget(panel, 1)
        self.tabs.addTab(tab, "进程监控")

    def _build_session_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 10, 0, 0)
        layout.setSpacing(12)
        cards = QHBoxLayout()
        cards.setSpacing(12)
        self.session_total = MetricCard("累计 Agent 会话", accent=BLUE, unit="个", caption="含运行中与已结束的会话")
        self.session_active = MetricCard("当前运行会话", accent=GREEN, unit="个", caption="正在实时跟踪的 Agent 会话")
        self.session_ended = MetricCard("已结束会话", accent=SLATE, unit="个", caption="结束时间取监控首次发现的时刻")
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
            self.session_table.horizontalHeaderItem(col).setTextAlignment(align)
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
        title = QLabel("macOS launchd 后台任务")
        title.setObjectName("panelTitle")
        hint = QLabel("用户级 LaunchAgents 与系统级 LaunchDaemons")
        hint.setObjectName("panelHint")
        bar.addWidget(title)
        bar.addSpacing(4)
        bar.addWidget(hint)
        bar.addStretch(1)
        self.launch_filter = QLineEdit()
        self.launch_filter.setObjectName("filterBox")
        self.launch_filter.setPlaceholderText("筛选服务名称或 PID…")
        self.launch_filter.setClearButtonEnabled(True)
        self.launch_filter.setMinimumWidth(200)
        self.launch_filter.setMaximumWidth(260)
        self.launch_filter.textChanged.connect(self._apply_launch_filter)
        self.launch_button = QPushButton("读取 launchctl")
        self.launch_button.clicked.connect(self.refresh_launchctl)
        bar.addWidget(self.launch_filter)
        bar.addWidget(self.launch_button)
        panel_layout.addLayout(bar)

        self.launch_text = QPlainTextEdit()
        self.launch_text.setReadOnly(True)
        self.launch_text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.launch_text.setFont(mono_font(12))
        self.launch_text.setPlaceholderText("正在读取 launchctl，请稍候…")
        panel_layout.addWidget(self.launch_text, 1)
        self.launch_note = QLabel("提示：系统级列表使用 sudo -n；未授权时可能显示权限错误。")
        self.launch_note.setObjectName("mutedNote")
        panel_layout.addWidget(self.launch_note)
        layout.addWidget(panel, 1)
        self.tabs.addTab(tab, "后台服务")

    def _build_about_tab(self):
        tab = QWidget()
        outer = QVBoxLayout(tab)
        outer.setContentsMargins(0, 10, 0, 0)
        outer.setSpacing(0)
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
        title.setStyleSheet("font-size: 22px; font-weight: 700; color: #0F172A;")
        version = QLabel("v0.4.0")
        version.setObjectName("versionChip")
        title_row.addWidget(title)
        title_row.addWidget(version, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addStretch(1)
        head_text.addLayout(title_row)
        desc = QLabel("本地运行的 macOS AI 进程监控工具，用于观察 AI 工具及其子进程的资源占用和 Agent 会话生命周期，并可按需结束进程。")
        desc.setObjectName("infoText")
        desc.setWordWrap(True)
        head_text.addWidget(desc)
        head.addLayout(head_text, 1)
        layout.addLayout(head)

        features = [
            ("AI 工具总览", "按工具汇总进程数、CPU、内存和运行状态，双击可跳转到对应进程树。"),
            ("资源历史趋势", "每 15 秒记录一次各 AI 工具组的 CPU 与内存，保留最近 7 天；图表中两项指标各自独立缩放以展示趋势。"),
            ("进程详情", "双击进程可查看完整命令行、可执行文件、工作目录、用户、监听端口、RSS/VSZ 与空闲时长，并可直接结束该进程。"),
            ("进程树", "按 PID / PPID 展示父子关系，显示 CPU、RSS/VSZ、空闲时长与进程组资源汇总；右键菜单可结束单个进程或整个进程树。"),
            ("Agent 会话", "按主进程 PID + 启动时间识别会话并持久化保存，记录时长、峰值 CPU、峰值内存与峰值进程数。"),
            ("结束进程", "支持发送 SIGTERM 或 SIGKILL 结束进程，操作前会再次确认；受 macOS 权限限制，部分系统进程无法结束。"),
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
        db_path = QLabel("~/Library/Application Support/AIProcessMonitor/history.sqlite3")
        db_path.setFont(mono_font(12))
        db_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        db_path.setStyleSheet("color: #334155; background: transparent;")
        code_layout.addWidget(db_path)
        code_layout.addStretch(1)
        layout.addWidget(code)

        safety = QLabel(
            "默认只读取系统信息，不会修改 launchd 服务或发送任何网络请求；"
            "仅当你明确确认「结束进程」时，才会向所选进程发送 SIGTERM / SIGKILL 信号。"
        )
        safety.setObjectName("infoText")
        safety.setWordWrap(True)
        layout.addWidget(safety)
        layout.addStretch(1)
        outer.addWidget(panel, 1)
        self.tabs.addTab(tab, "说明")

    # ------------------------------------------------------------- refreshing
    def _focus_search(self) -> None:
        self.search.setFocus()
        self.search.selectAll()

    def refresh(self, *_):
        """Request a fresh background scan (timer, button and shortcuts)."""
        if self._closing:
            return
        if self._scan_in_flight:
            self._rescan_pending = True
            return
        self._scan_in_flight = True
        self._rescan_pending = False
        self._scan_id += 1
        self.scan_requested.emit(self._scan_id)

    def _on_scan_finished(self, scan_id: int, rows) -> None:
        if scan_id != self._scan_id or self._closing:
            return
        self._scan_in_flight = False
        try:
            self.all_rows = list(rows)
            self.tracker.update(self.all_rows)
            self.tracker.sample_resources(self.all_rows)
            checked = self.ai_only.isChecked()
            self.last_rows = [r for r in self.all_rows if r.ai_related] if checked else list(self.all_rows)
            self._update_summary_and_status(stamp=True)
            self._refresh_visible()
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
        self.status_dot.setStyleSheet("background: #DC2626; border-radius: 4px;")
        self.status_label.setText(message)
        self.status_label.setToolTip(message)
        menubar = getattr(self, "menubar", None)
        if menubar is not None:
            menubar.update_status()

    def _update_summary_and_status(self, *, stamp: bool = False) -> None:
        ai_rows = [r for r in self.all_rows if r.ai_related]
        roots = [r for r in ai_rows if r.pid == r.root_pid]
        groups = {(r.category or r.name) for r in roots}
        total_mem = sum(r.memory_mb for r in ai_rows)
        shown = len(self.last_rows)
        interval_text = format_refresh_interval(self._refresh_interval_ms)
        refresh_note = (
            "已暂停自动刷新" if self._paused else f"自动刷新 {interval_text}"
        )
        self.summary.setText(
            f"当前显示 {shown} 个进程   ·   AI 工具组 {len(groups)} 个   ·   "
            f"可见进程内存合计 {total_mem:,.0f} MB   ·   {refresh_note}   ·   双击查看详情 · 右键结束进程"
        )
        if stamp:
            self._last_updated_at = datetime.now().strftime("%H:%M:%S")
            self._last_error = None
        last_updated = self._last_updated_at
        if self._paused:
            self.status_dot.setStyleSheet("background: #F59E0B; border-radius: 4px;")
            self.status_label.setText(f"自动刷新已暂停 · 最后刷新 {last_updated} · {shown} 个进程")
        else:
            self.status_dot.setStyleSheet("background: #10B981; border-radius: 4px;")
            self.status_label.setText(f"实时监控中 · 最后刷新 {last_updated} · {shown} 个进程")
        self.status_label.setToolTip("")
        menubar = getattr(self, "menubar", None)
        if menubar is not None:
            menubar.update_status()

    def _on_refresh_interval_changed(self, *_args) -> None:
        ms = self.refresh_interval.currentData()
        if ms is None:
            return
        ms = int(ms)
        if ms == self._refresh_interval_ms:
            return
        self._refresh_interval_ms = ms
        self._settings.setValue(REFRESH_INTERVAL_KEY, ms)
        self._settings.sync()
        if self.timer.isActive():
            self.timer.start(ms)
        self._update_summary_and_status()

    def _on_ai_only_toggled(self, checked: bool) -> None:
        if not self.all_rows:
            return
        self.last_rows = [r for r in self.all_rows if r.ai_related] if checked else list(self.all_rows)
        self._update_summary_and_status()
        if self.tabs.currentIndex() == 1:
            self.render_processes()

    def _on_tab_changed(self, *_args) -> None:
        if self._closing:
            return
        self._refresh_visible()

    def _refresh_visible(self) -> None:
        index = self.tabs.currentIndex()
        if index == 0:
            self.update_overview()
            self.refresh_history_chart()
        elif index == 1:
            self.render_processes()
        elif index == 2:
            self.refresh_sessions()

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
                    item.setData(DOT_COLOR_ROLE, category_color(name))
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
        existing = [self.history_tool.itemText(i) for i in range(1, self.history_tool.count())]
        if existing == names:
            return
        self.history_tool.blockSignals(True)
        selected = self.history_tool.currentText()
        self.history_tool.clear()
        self.history_tool.addItem("全部工具")
        self.history_tool.addItems(names)
        index = self.history_tool.findText(selected)
        self.history_tool.setCurrentIndex(index if index >= 0 else 0)
        self.history_tool.blockSignals(False)
        self.refresh_history_chart()

    def refresh_history_chart(self, *_):
        if not hasattr(self, "history_chart"):
            return
        hours = self.history_range.currentData() or 1
        tool = self.history_tool.currentText() or "全部工具"
        rows = self.tracker.get_resource_history(hours=hours, tool=tool)
        self.history_chart.set_data(rows)
        if rows:
            latest = rows[-1]
            cpu_values = [float(r[1] or 0) for r in rows]
            mem_values = [float(r[2] or 0) for r in rows]
            latest_cpu = float(latest[1] or 0)
            latest_mem = float(latest[2] or 0)
            self.cpu_chip.set_value(
                f"{latest_cpu:.1f}%",
                f"最新 {latest_cpu:.1f}% · 区间峰值 {max(cpu_values):.1f}% · 区间最低 {min(cpu_values):.1f}%",
            )
            self.mem_chip.set_value(
                f"{latest_mem:,.1f} MB",
                f"最新 {latest_mem:,.1f} MB · 区间峰值 {max(mem_values):,.1f} MB · 区间最低 {min(mem_values):,.1f} MB",
            )
            latest_time = str(latest[0]).replace("T", " ")
            self.history_note.setText(
                f"最近采样 {latest_time}  ·  当前筛选：{tool}  ·  共 {len(rows)} 个时间点  ·  每 15 秒采样，历史保留 7 天"
            )
        else:
            self.cpu_chip.set_value("—", "当前时间范围内暂无 CPU 采样")
            self.mem_chip.set_value("—", "当前时间范围内暂无内存采样")
            self.history_note.setText("每 15 秒保存一次资源快照，历史数据保留 7 天。首次启动后需要积累数据。")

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

        status = self.session_filter.currentText()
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
            items[0].setData(DOT_COLOR_ROLE, category_color(tool))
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
        rows_by_pid = {row.pid: row for row in rows}
        children: dict[int, list] = {}
        for row in rows:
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
                parent = rows_by_pid.get(rows_by_pid[pid].ppid)
                while parent is not None:
                    matched.add(parent.pid)
                    parent = rows_by_pid.get(parent.ppid)

        tree = self.tree

        # Remember interaction state so the periodic rebuild does not jump.
        collapsed: set[int] = set()

        def collect_collapsed(item: QTreeWidgetItem) -> None:
            for i in range(item.childCount()):
                child = item.child(i)
                if child.childCount() and not child.isExpanded():
                    collapsed.add(child.data(0, Qt.ItemDataRole.UserRole))
                collect_collapsed(child)

        for i in range(tree.topLevelItemCount()):
            top = tree.topLevelItem(i)
            if top.childCount() and not top.isExpanded():
                collapsed.add(top.data(0, Qt.ItemDataRole.UserRole))
            collect_collapsed(top)
        current = tree.currentItem()
        selected_pid = current.data(0, Qt.ItemDataRole.UserRole) if current is not None else None
        vscroll = tree.verticalScrollBar().value()
        hscroll = tree.horizontalScrollBar().value()
        header = tree.header()
        sort_section = header.sortIndicatorSection() if header.isSortIndicatorShown() else -1
        sort_order = header.sortIndicatorOrder()

        command_font = mono_font(12)
        tree.blockSignals(True)
        tree.setUpdatesEnabled(False)
        tree.setSortingEnabled(False)
        tree.clear()
        visited: set[int] = set()
        selected_item: QTreeWidgetItem | None = None

        def add_node(row, parent_item: QTreeWidgetItem | None = None) -> None:
            nonlocal selected_item
            if row.pid in visited:
                return
            visited.add(row.pid)
            is_root = row.pid == row.root_pid and row.ai_related
            is_group_root = row.pid == row.root_pid
            idle_seconds = getattr(row, "idle_seconds", None)
            try:
                port_key = int(row.ports.split(",")[0].strip()) if row.ports else -1
            except ValueError:
                port_key = -1
            cells = [
                (f"{row.name}  [{row.pid}]", ALIGN_LEFT, (row.name.lower(), int(row.pid))),
                (str(row.ppid), ALIGN_RIGHT, int(row.ppid)),
                (row.category or "—", ALIGN_LEFT, (row.category or "").lower()),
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
            for col, (_, align, sort_key) in enumerate(cells):
                item.setTextAlignment(col, align)
                item.setData(col, SORT_ROLE, sort_key)
            item.setData(0, Qt.ItemDataRole.UserRole, row.pid)
            item.setData(2, DOT_COLOR_ROLE, category_color(row.category))
            item.setToolTip(0, row.command or row.name)
            item.setToolTip(12, row.command or "")
            item.setFont(12, QFont(command_font))
            item.setForeground(12, QColor("#64748B"))
            for col in (1, 3, 4, 5, 6, 7, 8, 11):
                item.setForeground(col, QColor("#475569"))
            if is_root:
                name_font = item.font(0)
                name_font.setBold(True)
                item.setFont(0, name_font)
                item.setForeground(0, QColor(ACCENT_HOVER))
            if parent_item is None:
                tree.addTopLevelItem(item)
            else:
                parent_item.addChild(item)
            if selected_pid == row.pid:
                selected_item = item
            for child in children.get(row.pid, []):
                if not query or child.pid in matched:
                    add_node(child, item)
            if item.childCount():
                item.setExpanded(row.pid not in collapsed)

        for row in sorted(rows, key=lambda r: (r.ppid, r.pid)):
            if row.pid not in visited and row.ppid not in rows_by_pid and (not query or row.pid in matched):
                add_node(row)
        for row in rows:
            if row.pid not in visited and (not query or row.pid in matched):
                add_node(row)

        tree.setSortingEnabled(True)
        if sort_section >= 0:
            tree.sortItems(sort_section, sort_order)
        tree.setUpdatesEnabled(True)
        tree.blockSignals(False)
        if selected_item is not None:
            tree.setCurrentItem(selected_item)
            selected_item.setSelected(True)
        tree.verticalScrollBar().setValue(min(vscroll, tree.verticalScrollBar().maximum()))
        tree.horizontalScrollBar().setValue(min(hscroll, tree.horizontalScrollBar().maximum()))
        self.process_empty.set_shown(tree.topLevelItemCount() == 0)
        self._update_kill_button()

    # ------------------------------------------------------------- process kill
    def _selected_process_row(self):
        tree = getattr(self, "tree", None)
        if tree is None:
            return None
        item = tree.currentItem()
        if item is None:
            selected = tree.selectedItems()
            item = selected[0] if selected else None
        if item is None:
            return None
        pid = item.data(0, Qt.ItemDataRole.UserRole)
        return next((r for r in self.last_rows if r.pid == pid), None)

    def _on_tree_selection_changed(self, *_args) -> None:
        self._update_kill_button()

    def _update_kill_button(self) -> None:
        button = getattr(self, "kill_btn", None)
        if button is not None:
            button.setEnabled(self._selected_process_row() is not None)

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
        row = self._selected_process_row()
        if row is not None:
            self._kill_process(row, force=False, include_children=False)

    def _kill_process(self, row, *, force: bool, include_children: bool) -> bool:
        child_count = len(self._descendant_pids(row.pid)) if include_children else 0
        host = QApplication.activeModalWidget() or self
        confirm = KillConfirmDialog(
            row,
            force=force,
            include_children=include_children,
            child_count=child_count,
            parent=host,
        )
        if confirm.exec() != QDialog.DialogCode.Accepted:
            return False
        ok, message = terminate_process(
            row.pid,
            force=force,
            include_children=include_children,
            expected_create_time=getattr(row, "create_time", None),
        )
        self.statusBar().showMessage(message, 6000)
        if ok:
            QTimer.singleShot(250, self.refresh)
            QTimer.singleShot(1200, self.refresh)
        else:
            QMessageBox.warning(host, "结束进程失败", message)
        return ok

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
        term_action = menu.addAction("结束进程（SIGTERM）")
        term_action.setData("term")
        kill_action = menu.addAction("强制结束（SIGKILL）")
        kill_action.setData("kill")
        if child_count:
            menu.addSeparator()
            tree_term_action = menu.addAction(
                f"结束进程树（SIGTERM，含 {child_count} 个子进程）"
            )
            tree_term_action.setData("tree-term")
            tree_kill_action = menu.addAction(
                f"强制结束进程树（SIGKILL，含 {child_count} 个子进程）"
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

    def open_tool_in_process_tab(self, row, column):
        name_item = self.overview_table.item(row, 0)
        if not name_item:
            return
        name = name_item.text()
        self.search.setText(name)
        self.tabs.setCurrentIndex(1)

    # ------------------------------------------------------------------ launchd
    def refresh_launchctl(self):
        self._launch_request_id += 1
        request_id = self._launch_request_id
        self.launch_button.setEnabled(False)
        self.launch_button.setText("读取中…")
        if not self.launch_text.toPlainText().strip():
            self.launch_text.setPlaceholderText("正在读取 launchctl，请稍候…")
        task = LaunchTask(request_id)
        task.signals.done.connect(self._on_launch_loaded)
        self._launch_tasks[request_id] = task
        QThreadPool.globalInstance().start(task)

    def _on_launch_loaded(self, request_id: int, output: str, note: str) -> None:
        self._launch_tasks.pop(request_id, None)
        if self._closing or request_id != self._launch_request_id:
            return
        self._launch_full_text = (output + "\n\n" + note).strip()
        self.launch_note.setText(note or "提示：系统级列表使用 sudo -n；未授权时可能显示权限错误。")
        self.launch_button.setEnabled(True)
        self.launch_button.setText("读取 launchctl")
        self.launch_text.setPlaceholderText("点击「读取 launchctl」加载后台服务列表")
        self._apply_launch_filter()

    def _apply_launch_filter(self, *_):
        if not hasattr(self, "launch_text"):
            return
        query = self.launch_filter.text().strip().lower()
        full = self._launch_full_text
        if not query:
            self.launch_text.setPlainText(full)
            return
        lines = full.splitlines()
        matched = [line for line in lines if query in line.lower() and not line.startswith("=====")]
        if not matched:
            self.launch_text.setPlainText(f"没有匹配「{self.launch_filter.text().strip()}」的服务")
            return
        filtered = []
        for line in lines:
            if line.startswith("====="):
                filtered.append(line)
            elif line.startswith("提示："):
                continue
            elif query in line.lower():
                filtered.append(line)
        self.launch_text.setPlainText("\n".join(filtered))

    # ------------------------------------------------------------ window / tray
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
        self._paused = not enabled
        if not self._closing:
            if enabled:
                if not self.timer.isActive():
                    self.timer.start(self._refresh_interval_ms)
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
        if hasattr(self, "timer"):
            self.timer.stop()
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
    app = QApplication(sys.argv)
    app.setApplicationName("AI Process Monitor")
    app.setQuitOnLastWindowClosed(False)
    apply_theme(app)
    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
