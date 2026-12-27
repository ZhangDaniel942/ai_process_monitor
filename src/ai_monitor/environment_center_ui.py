"""Environment Configuration Center UI.

Read-only overview of the current process environment and the common places
where proxies, mirrors and developer settings are declared.
"""

from __future__ import annotations

import html
import os
import time
from pathlib import Path

from PySide6.QtCore import QSettings, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QFileDialog, QFrame, QGridLayout,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu, QMessageBox,
    QPushButton, QSizePolicy, QSplitter, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from . import platform_support, theme
from .environment_center import (
    CATEGORY_DEV, CATEGORY_MIRROR, CATEGORY_OTHER, CATEGORY_PROXY, CATEGORY_ORDER,
    SOURCE_ALL, SOURCE_PROCESS, SOURCE_PROJECT, SOURCE_SHELL, SOURCE_TOOL,
    STATUS_ACTIVE, STATUS_CONFIG, STATUS_DECLARED, STATUS_SHELL,
    EnvironmentItem, abbreviate_path, collect_environment, format_scanned_time,
    mask_value,
)
from .i18n import (
    combo_source_text, join_clauses, key_value, translate as tr,
)
from .menubar import create_settings
from .widgets import (
    ALIGN_LEFT, DOT_COLOR_ROLE, SORT_ROLE,
    EmptyOverlay, PillDelegate, SortableTableItem, StyledComboBox,
    configure_splitter, make_item,
)

PROJECT_DIRS_KEY = "environment_center/project_dirs"
MAX_PROJECT_DIRS = 20
REFRESH_INTERVAL_MS = 15000

CATEGORY_COLORS = {
    CATEGORY_PROXY: "AMBER",
    CATEGORY_MIRROR: "BLUE",
    CATEGORY_DEV: "VIOLET",
    CATEGORY_OTHER: "SLATE",
}

STATUS_TONES = {
    STATUS_ACTIVE: "green",
    STATUS_CONFIG: "blue",
    STATUS_SHELL: "sky",
    STATUS_DECLARED: "amber",
}


def _category_color(category: str) -> str:
    return theme.color(CATEGORY_COLORS.get(category, "SLATE"))


def _badge(text: str, fg: str = "", bg: str = "", border: str = "") -> str:
    # Canonical light-theme colours; the display hook maps them per theme.
    fg = fg or theme.source_color("TEXT_SOFT")
    bg = bg or "#F8FAFC"
    border = border or "#E2E8F0"
    return (
        f"<span style='color:{fg};background:{bg};border:1px solid {border};"
        "border-radius:9px;padding:2px 8px;font-size:11px;font-weight:600;'>"
        f"{html.escape(text)}</span>"
    )


def _tone_badge(text: str, tone: str) -> str:
    return _badge(
        text,
        theme.source_tone(tone, 0),
        theme.source_tone(tone, 1),
        theme.source_tone(tone, 2),
    )


def _set_label_text(label: QWidget, text: str) -> None:
    label.setText(text)
    label.setToolTip(text)


def _source_label(record) -> str:
    """Localized source label for summaries (filenames stay verbatim)."""
    if record.kind == "process":
        return tr("当前进程")
    if record.kind == "shell":
        return Path(record.path).name if record.path else tr(record.label)
    if record.kind == "tool":
        label = tr(record.label)
        if record.path:
            label = f"{label} · {Path(record.path).name}"
        return label
    return tr("项目 .env")


def _source_summary_text(item: EnvironmentItem) -> str:
    labels: list[str] = []
    for record in item.sources:
        label = _source_label(record)
        if label not in labels:
            labels.append(label)
    if not labels:
        return "—"
    if len(labels) == 1:
        return labels[0]
    if len(labels) == 2:
        return " · ".join(labels)
    return " · ".join(labels[:2]) + f" +{len(labels) - 2}"


def _issue_text(item: EnvironmentItem) -> str:
    if item.conflict:
        return tr("冲突 · {0}").format(len(item.distinct_values))
    if item.duplicate:
        return tr("重复 · {0}").format(item.source_count)
    return "—"


def _suggestion_for(item: EnvironmentItem) -> str:
    path = item.primary_path
    line = tr(" 第 {0} 行").format(item.primary_line) if item.primary_line else ""
    windows = platform_support.is_windows()
    if path:
        apath = abbreviate_path(path)
        low_path = str(path).lower()
        if low_path.endswith((".zshrc", ".zprofile", ".zshenv")):
            return tr("编辑 {0}{1}，保存后新开终端；如需让本应用立即使用，请重启应用。").format(
                apath, line
            )
        if low_path.endswith(".ps1"):
            return tr(
                "编辑 {0}{1}，保存后新开 {2} 窗口；如需让本应用立即使用，请重启应用。"
            ).format(apath, line, "PowerShell")
        if Path(path).name in {".env", ".env.local"}:
            return tr("{0}{1} 由项目加载器读取，不会自动注入当前 Monitor 进程。").format(
                apath, line
            )
        if low_path.endswith("config") or low_path.endswith("pip.ini") or low_path.endswith("pip.conf"):
            return tr("编辑 {0}{1} 后重新运行 / 重启 {2}。").format(apath, line, tr(item.tool))
        return tr("编辑 {0}{1} 后重新运行 / 重启 {2}。").format(apath, line, tr(item.tool))
    if item.status == STATUS_ACTIVE:
        if windows:
            return tr(
                "当前值继承自启动 Monitor 的进程，未发现可编辑的声明文件；"
                "如需固定，可在 PowerShell 的 $PROFILE 中通过 $env:NAME = 'value' 设置。"
            )
        return tr(
            "当前值继承自启动 Monitor 的进程，未发现可编辑的声明文件；"
            "如需固定，可在 ~/.zshrc 或 ~/.zprofile 中新增 export。"
        )
    return tr("未发现可编辑的声明文件。")


class EnvironmentCenterWidget(QWidget):
    """Read-only environment variable / mirror-source inspector."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        settings: QSettings | None = None,
        project_dirs: list[str] | None = None,
        home: Path | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("environmentCenter")
        self._settings = settings or create_settings()
        self._home = Path(home or Path.home())
        self._items: list[EnvironmentItem] = []
        self._items_by_key: dict[str, EnvironmentItem] = {}
        self._selected_key: str | None = None
        self._reveal_sensitive = False
        self._scan_files: list[str] = []
        self._scan_notes = []
        self._last_scanned: float | None = None
        self._base_summary = ""
        self._snapshot = None
        self._refreshing = False
        self._source_records = []
        self._project_dirs = (
            self._normalise_project_dirs(project_dirs)
            if project_dirs is not None
            else self._load_project_dirs()
        )

        self._build_ui()
        self._rebuild_project_menu()
        self._last_scan_at = 0.0
        # Run the periodic environment scan only while the tab is on screen.
        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_INTERVAL_MS)
        self._timer.timeout.connect(self._auto_refresh)
        self._show_refresh_timer = QTimer(self)
        self._show_refresh_timer.setSingleShot(True)
        self._show_refresh_timer.setInterval(180)
        self._show_refresh_timer.timeout.connect(self._on_show_refresh_timeout)

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 10, 0, 0)
        layout.setSpacing(12)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        # ---- left: list
        left = QFrame()
        left.setObjectName("panel")
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(14, 12, 14, 12)
        left_layout.setSpacing(8)

        header = QHBoxLayout()
        header.setSpacing(8)
        title = QLabel("环境变量与配置源")
        title.setObjectName("panelTitle")
        hint = QLabel("当前进程环境 · 配置文件只读扫描 · 敏感值默认脱敏")
        hint.setObjectName("panelHint")
        header.addWidget(title)
        header.addSpacing(2)
        header.addWidget(hint)
        header.addStretch(1)
        self.reset_filter_btn = QPushButton("重置筛选")
        self.reset_filter_btn.setToolTip("清空搜索与所有筛选条件")
        self.reset_filter_btn.clicked.connect(self._reset_filters)
        header.addWidget(self.reset_filter_btn)
        self.scan_btn = QPushButton("重新读取")
        self.scan_btn.setToolTip("重新读取当前进程环境与配置文件")
        self.scan_btn.setObjectName("primaryButton")
        self.scan_btn.clicked.connect(lambda: self.refresh_scan(manual=True))
        header.addWidget(self.scan_btn)
        self.project_btn = QPushButton("项目 .env")
        self.project_btn.setToolTip("添加需要扫描 .env 的项目目录；只扫描你明确选择的目录")
        header.addWidget(self.project_btn)
        left_layout.addLayout(header)

        security_note = (
            "只读模式 · 不扫描整个磁盘 · 不读取 SSH 私钥 · 不请求管理员提权 · 不会修改任何文件"
            if platform_support.is_windows() else
            "只读模式 · 不扫描整个磁盘 · 不读取 SSH 私钥 · 不使用 sudo · 不会修改任何文件"
        )
        security = QLabel(security_note)
        security.setObjectName("mutedNote")
        security.setWordWrap(True)
        left_layout.addWidget(security)

        self.search = QLineEdit()
        self.search.setObjectName("filterBox")
        self.search.setPlaceholderText("搜索变量名、用途、工具、来源或配置文件…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._rebuild_table)
        left_layout.addWidget(self.search)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)
        self.category_filter = StyledComboBox()
        self.category_filter.addItem("全部分类")
        for category in CATEGORY_ORDER:
            self.category_filter.addItem(category)
        self.category_filter.setToolTip("按代理 / 镜像源 / 开发工具 / 其他分类筛选")
        self.category_filter.currentIndexChanged.connect(self._rebuild_table)
        self.source_filter = StyledComboBox()
        self.source_filter.addItems([
            SOURCE_ALL, SOURCE_PROCESS, SOURCE_SHELL, SOURCE_TOOL, SOURCE_PROJECT,
        ])
        self.source_filter.setToolTip("按配置来源筛选")
        self.source_filter.currentIndexChanged.connect(self._rebuild_table)
        self.status_filter = StyledComboBox()
        self.status_filter.addItems([
            "全部状态", STATUS_ACTIVE, STATUS_CONFIG, STATUS_SHELL, STATUS_DECLARED,
            "有冲突", "有重复", "敏感",
        ])
        self.status_filter.setToolTip("按生效状态、冲突 / 重复或敏感信息筛选")
        self.status_filter.currentIndexChanged.connect(self._rebuild_table)
        for combo in (self.category_filter, self.source_filter, self.status_filter):
            combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            filter_row.addWidget(combo, 1)
        left_layout.addLayout(filter_row)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels([
            "配置项", "当前生效值", "分类", "来源 / 配置文件", "用途",
            "状态", "重复 / 冲突",
        ])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setMouseTracking(True)
        self.table.setWordWrap(False)
        self.table.setSortingEnabled(True)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(40)
        header_view = self.table.horizontalHeader()
        header_view.setHighlightSections(False)
        header_view.setSectionsClickable(True)
        header_view.setStretchLastSection(False)
        header_view.setMinimumSectionSize(48)
        widths = {0: 166, 1: 166, 2: 88, 3: 176, 4: 120, 5: 112, 6: 98}
        for column, width in widths.items():
            header_view.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
            self.table.setColumnWidth(column, width)
        header_view.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        header_view.setSortIndicator(0, Qt.SortOrder.AscendingOrder)
        aligns = {
            0: ALIGN_LEFT, 1: ALIGN_LEFT, 2: ALIGN_LEFT, 3: ALIGN_LEFT,
            4: ALIGN_LEFT, 5: ALIGN_LEFT, 6: ALIGN_LEFT,
        }
        for column, align in aligns.items():
            item = self.table.horizontalHeaderItem(column)
            if item is not None:
                item.setData(Qt.ItemDataRole.TextAlignmentRole, align)
        self.table.setItemDelegateForColumn(5, PillDelegate(self.table))
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        self.table.cellDoubleClicked.connect(self._open_selected_file)
        left_layout.addWidget(self.table, 1)
        self.table_empty = EmptyOverlay(self.table.viewport(), "没有匹配的环境变量或配置项")
        self.list_note = QLabel("正在读取环境变量…")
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
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(16, 12, 16, 12)
        right_layout.setSpacing(10)

        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        self.detail_title = QLabel("请选择一个配置项")
        self.detail_title.setObjectName("panelTitle")
        self.detail_title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.detail_badges = QLabel("")
        self.detail_badges.setTextFormat(Qt.TextFormat.RichText)
        title_row.addWidget(self.detail_title)
        title_row.addWidget(self.detail_badges)
        title_row.addStretch(1)
        right_layout.addLayout(title_row)

        self.detail_path = QLabel("")
        self.detail_path.setObjectName("panelHint")
        self.detail_path.setWordWrap(True)
        self.detail_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        right_layout.addWidget(self.detail_path)

        meta_frame = QFrame()
        meta_frame.setObjectName("infoCard")
        meta_grid = QGridLayout(meta_frame)
        meta_grid.setContentsMargins(12, 9, 12, 9)
        meta_grid.setHorizontalSpacing(12)
        meta_grid.setVerticalSpacing(6)
        self.meta_labels: dict[str, QWidget] = {}
        fields = ["分类 / 工具", "状态", "来源", "当前生效值", "配置声明值",
                  "建议修改位置", "用途", "别名"]
        for row, name in enumerate(fields):
            caption = QLabel(name)
            caption.setObjectName("fieldLabel")
            caption.setFixedWidth(88)
            caption.setAlignment(
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
            )
            if name in ("当前生效值", "配置声明值"):
                value: QWidget = QLineEdit()
                value.setReadOnly(True)
                value.setObjectName("valueBox")
                value.setFont(theme.mono_font(11))
                value.setCursorPosition(0)
            else:
                text_value = QLabel("—")
                text_value.setObjectName("fieldValue")
                text_value.setWordWrap(True)
                text_value.setTextInteractionFlags(
                    Qt.TextInteractionFlag.TextSelectableByMouse
                )
                value = text_value
            meta_grid.addWidget(caption, row, 0, Qt.AlignmentFlag.AlignTop)
            meta_grid.addWidget(value, row, 1)
            self.meta_labels[name] = value
        meta_grid.setColumnStretch(1, 1)
        right_layout.addWidget(meta_frame)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.open_file_btn = QPushButton("打开配置文件")
        self.open_file_btn.setToolTip("用系统默认应用打开当前配置项对应的文件（只读查看）")
        self.open_file_btn.clicked.connect(self._open_selected_file)
        self.open_folder_btn = QPushButton("打开所在目录")
        self.open_folder_btn.setToolTip(
            f"{platform_support.open_folder_phrase()}打开配置文件所在目录"
        )
        self.open_folder_btn.clicked.connect(self._open_selected_folder)
        self.reveal_btn = QPushButton("显示敏感值")
        self.reveal_btn.setToolTip("仅在当前界面临时显示敏感值；不会写入磁盘或日志")
        self.reveal_btn.clicked.connect(self._toggle_reveal)
        for button in (self.open_file_btn, self.open_folder_btn, self.reveal_btn):
            actions.addWidget(button)
        actions.addStretch(1)
        right_layout.addLayout(actions)

        self.detail_notice = QLabel("")
        self.detail_notice.setObjectName("mutedNote")
        self.detail_notice.setWordWrap(True)
        self.detail_notice.hide()
        right_layout.addWidget(self.detail_notice)

        sources_title = QLabel("来源明细")
        sources_title.setObjectName("sectionLabel")
        right_layout.addWidget(sources_title)
        self.source_table = QTableWidget(0, 4)
        self.source_table.setHorizontalHeaderLabels(["来源", "值", "配置文件", "行号"])
        self.source_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.source_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.source_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.source_table.verticalHeader().setVisible(False)
        self.source_table.verticalHeader().setDefaultSectionSize(34)
        self.source_table.setAlternatingRowColors(True)
        self.source_table.setShowGrid(False)
        self.source_table.setWordWrap(False)
        source_header = self.source_table.horizontalHeader()
        source_header.setHighlightSections(False)
        source_header.setStretchLastSection(False)
        source_header.setMinimumSectionSize(44)
        source_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        source_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        source_header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.source_table.setColumnWidth(0, 104)
        self.source_table.setColumnWidth(1, 188)
        self.source_table.setColumnWidth(3, 56)
        self.source_table.cellDoubleClicked.connect(self._open_source_row)
        right_layout.addWidget(self.source_table, 1)

        bottom_note = QLabel(
            "提示：这里展示的是当前 Monitor 进程环境和常见用户级配置文件。"
            "不同工具可能有各自的优先级；发生冲突时，请以工具文档为准并在建议位置统一配置。"
        )
        bottom_note.setObjectName("mutedNote")
        bottom_note.setWordWrap(True)
        right_layout.addWidget(bottom_note)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([980, 620])
        configure_splitter(splitter)
        layout.addWidget(splitter, 1)

    def apply_app_theme(self) -> None:
        if hasattr(self, "table") and self._items:
            self._rebuild_table()
            item = self._selected_item()
            if item is not None:
                self._render_detail(item)
            else:
                self.detail_notice.setStyleSheet("")

    def apply_language(self) -> None:
        """Rebuild data-driven texts after a live language switch."""
        if not hasattr(self, "table"):
            return
        self._rebuild_project_menu()
        selected = self._selected_key
        if self._snapshot is not None:
            self._refresh_scan_summary(self._snapshot)
        self._rebuild_table(preferred_key=selected)
        item = self._selected_item()
        if item is not None:
            self._render_detail(item)
        else:
            self._clear_detail()
        self._refresh_scan_summary_counts(self.table.rowCount())

    # ------------------------------------------------------------- settings
    def _normalise_project_dirs(self, values: list[str] | tuple[str, ...] | str | None) -> list[str]:
        if values is None:
            return []
        if isinstance(values, str):
            values = [values]
        result: list[str] = []
        for raw in values:
            if not raw:
                continue
            try:
                path = Path(str(raw)).expanduser().resolve()
            except (OSError, RuntimeError):
                continue
            if path.is_dir() and str(path) not in result:
                result.append(str(path))
            if len(result) >= MAX_PROJECT_DIRS:
                break
        return result

    def _load_project_dirs(self) -> list[str]:
        raw = self._settings.value(PROJECT_DIRS_KEY, [])
        if isinstance(raw, str):
            raw = [part for part in raw.split(os.pathsep) if part]
        if not isinstance(raw, (list, tuple)):
            raw = []
        return self._normalise_project_dirs(raw)

    def _save_project_dirs(self) -> None:
        self._settings.setValue(PROJECT_DIRS_KEY, list(self._project_dirs))
        self._settings.sync()

    def _rebuild_project_menu(self) -> None:
        menu = QMenu(self.project_btn)
        add_action = menu.addAction(tr("添加项目目录…"))
        add_action.triggered.connect(self._add_project_dir)
        if self._project_dirs:
            menu.addSeparator()
            for directory in self._project_dirs:
                short = abbreviate_path(directory, self._home)
                action = menu.addAction(tr("移除：") + short)
                action.triggered.connect(
                    lambda _checked=False, path=directory: self._remove_project_dir(path)
                )
            menu.addSeparator()
            clear_action = menu.addAction(tr("清除全部项目目录"))
            clear_action.triggered.connect(self._clear_project_dirs)
        self.project_btn.setMenu(menu)
        label = tr("项目 .env")
        self.project_btn.setText(
            f"{label} ({len(self._project_dirs)})" if self._project_dirs else label
        )
        if self._project_dirs:
            tooltip = tr("已添加的项目目录：\n") + "\n".join(
                abbreviate_path(path, self._home) for path in self._project_dirs
            )
        else:
            tooltip = tr("添加需要扫描 .env 的项目目录；只扫描你明确选择的目录")
        self.project_btn.setToolTip(tooltip)

    def _add_project_dir(self) -> None:
        directory = QFileDialog.getExistingDirectory(
            self,
            "选择项目目录（扫描其中的 .env）",
            str(self._home),
            QFileDialog.Option.ShowDirsOnly,
        )
        if not directory:
            return
        try:
            resolved = str(Path(directory).expanduser().resolve())
        except (OSError, RuntimeError):
            return
        env_files = [name for name in (".env", ".env.local")
                     if (Path(resolved) / name).is_file()]
        if not env_files:
            QMessageBox.information(
                self, "未找到 .env",
                "所选目录中没有 .env 或 .env.local 文件。\n"
                "请选择包含 .env 的项目目录，避免扫描无关目录。",
            )
            return
        if resolved in self._project_dirs:
            QMessageBox.information(self, "已添加", "这个项目目录已经在扫描列表中。")
            return
        if len(self._project_dirs) >= MAX_PROJECT_DIRS:
            QMessageBox.warning(
                self, "项目过多",
                f"最多只能添加 {MAX_PROJECT_DIRS} 个项目目录。请先移除不用的目录。",
            )
            return
        self._project_dirs.append(resolved)
        self._save_project_dirs()
        self._rebuild_project_menu()
        self.refresh_scan(manual=True)

    def _remove_project_dir(self, path: str) -> None:
        self._project_dirs = [item for item in self._project_dirs if item != path]
        self._save_project_dirs()
        self._rebuild_project_menu()
        self.refresh_scan(manual=True)

    def _clear_project_dirs(self) -> None:
        if not self._project_dirs:
            return
        ret = QMessageBox.question(
            self, "清除项目目录",
            "从扫描列表中移除所有项目目录？\n不会修改任何项目文件。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ret != QMessageBox.StandardButton.Yes:
            return
        self._project_dirs = []
        self._save_project_dirs()
        self._rebuild_project_menu()
        self.refresh_scan(manual=True)

    # --------------------------------------------------------------- scanning
    def _is_active(self) -> bool:
        return bool(self.isVisible() and not self.window().isMinimized())

    def sync_activity(self) -> None:
        if self._is_active():
            if not self._timer.isActive():
                self._timer.start()
            if not self._show_refresh_timer.isActive():
                self._show_refresh_timer.start()
        else:
            self._timer.stop()
            self._show_refresh_timer.stop()

    def showEvent(self, event):
        super().showEvent(event)
        self.sync_activity()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.sync_activity()

    def _on_show_refresh_timeout(self) -> None:
        if not self._is_active() or self._refreshing:
            return
        if self._last_scanned is None or time.monotonic() - self._last_scan_at >= 1.0:
            self.refresh_scan(manual=False)

    def _auto_refresh(self) -> None:
        # Keep an explicitly revealed sensitive value stable instead of
        # re-masking it every few seconds.
        if self._is_active() and not self._refreshing and not self._reveal_sensitive:
            self.refresh_scan(manual=False)

    def refresh_scan(self, manual: bool = False, force: bool = False) -> None:
        if self._refreshing:
            return
        self._last_scan_at = time.monotonic()
        self._refreshing = True
        selected = self._selected_key
        try:
            snapshot = collect_environment(
                environ=os.environ,
                project_dirs=self._project_dirs,
                home=self._home,
            )
        except Exception as exc:  # the tab must stay usable if a file misbehaves
            self.list_note.setText(f"读取失败：{type(exc).__name__}: {exc}")
            self._refreshing = False
            return
        finally:
            self._refreshing = False
        self._snapshot = snapshot
        self._items = snapshot.items
        self._items_by_key = {item.key: item for item in snapshot.items}
        self._scan_files = snapshot.files
        self._scan_notes = snapshot.notes
        self._last_scanned = snapshot.scanned_at
        if selected not in self._items_by_key or not self._items_by_key[selected].sensitive:
            self._reveal_sensitive = False
        self._rebuild_table(preferred_key=selected)
        self._refresh_scan_summary(snapshot)

    def _refresh_scan_summary(self, snapshot) -> None:
        parts = [
            tr("共 {0} 项").format(len(snapshot.items)),
            tr("当前进程 {0} 个变量").format(snapshot.process_variables),
            tr("冲突 {0}").format(snapshot.conflict_count),
            tr("重复 {0}").format(snapshot.duplicate_count),
            tr("敏感 {0}").format(snapshot.sensitive_count),
            tr("已扫描 {0} 个配置文件").format(len(snapshot.files)),
            tr("{0} 更新").format(format_scanned_time(snapshot.scanned_at)),
        ]
        self._base_summary = " · ".join(parts)
        self._refresh_scan_summary_counts(self.table.rowCount())
        if snapshot.notes:
            lines = [
                key_value(abbreviate_path(note.path, self._home), tr(note.message))
                for note in snapshot.notes[:3]
            ]
            if len(snapshot.notes) > 3:
                lines.append(tr("另有 {0} 条解析提示").format(len(snapshot.notes) - 3))
            self.scan_note.setText(tr("解析提示：") + join_clauses(lines))
            self.scan_note.show()
        else:
            self.scan_note.hide()

    # --------------------------------------------------------------- filter
    def _item_matches(self, item: EnvironmentItem) -> bool:
        category = combo_source_text(self.category_filter)
        source = combo_source_text(self.source_filter)
        status = combo_source_text(self.status_filter)
        if category not in ("全部分类", item.category):
            return False
        if source != SOURCE_ALL and source not in item.source_kinds:
            return False
        if status == "有冲突" and not item.conflict:
            return False
        if status == "有重复" and not item.duplicate:
            return False
        if status == "敏感" and not item.sensitive:
            return False
        if status not in ("全部状态", "有冲突", "有重复", "敏感") and status != item.status:
            return False
        query = self.search.text().strip().lower()
        if not query:
            return True
        haystack = [
            item.key, item.category, tr(item.category), item.purpose,
            tr(item.purpose), item.tool, tr(item.tool), item.status,
            tr(item.status), item.source_summary, _source_summary_text(item),
            item.primary_path or "",
        ]
        haystack.extend(item.aliases)
        for record in item.sources:
            haystack.extend([
                record.key, record.label, tr(record.label), record.path or "",
                record.tool, record.origin_key,
            ])
        return query in " ".join(haystack).lower()

    def _rebuild_table(self, *_args, preferred_key: str | None = None) -> None:
        if preferred_key is None:
            preferred_key = self._selected_key
        table = getattr(self, "table", None)
        if table is None:
            return
        visible = [item for item in self._items if self._item_matches(item)]
        table.blockSignals(True)
        try:
            table.setSortingEnabled(False)
            table.setRowCount(0)
            table.setRowCount(len(visible))
            for row, item in enumerate(visible):
                self._fill_row(row, item)
            table.setSortingEnabled(True)
        finally:
            table.blockSignals(False)
        self.table_empty.set_shown(not visible)
        target_key = preferred_key if any(item.key == preferred_key for item in visible) else None
        if target_key is None and visible:
            target_key = visible[0].key
        if target_key is not None:
            self._select_key(target_key)
        else:
            self._selected_key = None
            table.clearSelection()
            self._clear_detail()
        self._refresh_scan_summary_counts(len(visible))

    def _fill_row(self, row: int, item: EnvironmentItem) -> None:
        current_value = item.effective_value
        display_current = mask_value(
            current_value, sensitive=item.sensitive, reveal=False
        )
        value_item = SortableTableItem(display_current)
        value_item.setData(SORT_ROLE, display_current.lower())
        value_item.setData(Qt.ItemDataRole.TextAlignmentRole, ALIGN_LEFT)
        value_item.setFont(theme.mono_font(11))
        value_item.setToolTip(
            "敏感值已脱敏，可在右侧详情中临时显示" if item.sensitive
            else (current_value or "—")
        )

        name_item = SortableTableItem(item.key)
        name_item.setData(Qt.ItemDataRole.UserRole, item.key)
        category_rank = CATEGORY_ORDER.index(item.category) if item.category in CATEGORY_ORDER else len(CATEGORY_ORDER)
        name_item.setData(
            SORT_ROLE,
            (category_rank, 1 if item.key.startswith("git.") else 0, item.key.lower()),
        )
        name_item.setData(Qt.ItemDataRole.TextAlignmentRole, ALIGN_LEFT)
        summary_text = _source_summary_text(item)
        tooltip = "\n".join([
            item.key,
            tr(item.purpose),
            key_value(tr("来源"), summary_text),
        ])
        if item.aliases:
            tooltip += tr("\n别名：{0}").format(", ".join(item.aliases))
        name_item.setToolTip(tooltip)
        font = name_item.font()
        font.setBold(True)
        name_item.setFont(font)

        category_display = tr(item.category)
        category_item = make_item(
            category_display, sort_value=item.category, align=ALIGN_LEFT,
            color=_category_color(item.category),
            tooltip=tr("分类：") + category_display,
        )
        category_item.setData(DOT_COLOR_ROLE, _category_color(item.category))

        source_tooltip = "\n".join(
            (
                f"{tr(record.label)} · "
                f"{abbreviate_path(record.path, self._home)}"
                if record.path else tr(record.label)
            )
            for record in item.sources
        )
        source_item = make_item(
            summary_text, sort_value=item.source_summary, align=ALIGN_LEFT,
            tooltip=source_tooltip,
        )
        purpose_display = tr(item.purpose)
        purpose_item = make_item(
            purpose_display, sort_value=item.purpose, align=ALIGN_LEFT,
            tooltip=purpose_display,
        )
        status_item = make_item(
            tr(item.status), sort_value=item.status, align=ALIGN_LEFT
        )
        if item.conflict:
            issue_text = _issue_text(item)
            issue_color = theme.RED
        elif item.duplicate:
            issue_text = _issue_text(item)
            issue_color = theme.AMBER
        else:
            issue_text = "—"
            issue_color = theme.TEXT_MUTED
        issue_item = make_item(
            issue_text, sort_value=(2 if item.conflict else 1 if item.duplicate else 0),
            align=ALIGN_LEFT, color=issue_color,
            tooltip=tr("不同来源取值不一致") if item.conflict else
                    (tr("多个来源声明了同一项") if item.duplicate else
                     tr("未发现重复或冲突")),
        )

        self.table.setItem(row, 0, name_item)
        self.table.setItem(row, 1, value_item)
        self.table.setItem(row, 2, category_item)
        self.table.setItem(row, 3, source_item)
        self.table.setItem(row, 4, purpose_item)
        self.table.setItem(row, 5, status_item)
        self.table.setItem(row, 6, issue_item)

    def _refresh_scan_summary_counts(self, shown: int) -> None:
        if not self._base_summary:
            return
        if shown == len(self._items):
            self.list_note.setText(self._base_summary)
        else:
            self.list_note.setText(
                tr("当前显示 {0} 项 · {1}").format(shown, self._base_summary)
            )

    def _select_key(self, key: str) -> None:
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) == key:
                self.table.selectRow(row)
                return

    def _selected_item(self) -> EnvironmentItem | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        cell = self.table.item(row, 0)
        if cell is None:
            return None
        key = cell.data(Qt.ItemDataRole.UserRole)
        return self._items_by_key.get(str(key))

    def _on_selection_changed(self) -> None:
        item = self._selected_item()
        if item is None:
            self._selected_key = None
            self._clear_detail()
            return
        if item.key != self._selected_key:
            self._reveal_sensitive = False
        self._selected_key = item.key
        self._render_detail(item)

    def _clear_detail(self) -> None:
        self.detail_title.setText("请选择一个配置项")
        self.detail_badges.setText("")
        self.detail_path.setText("")
        for label in self.meta_labels.values():
            label.setText("—")
        self.detail_notice.hide()
        self.source_table.setRowCount(0)
        self._source_records = []
        self.reveal_btn.setEnabled(False)
        self.reveal_btn.setText("显示敏感值")
        self.open_file_btn.setEnabled(False)
        self.open_folder_btn.setEnabled(False)

    # --------------------------------------------------------------- details
    def _render_detail(self, item: EnvironmentItem) -> None:
        self.detail_title.setText(item.key)
        summary_text = _source_summary_text(item)
        badges: list[str] = []
        badges.append(_badge(tr(item.category), _category_color(item.category)))
        badges.append(
            _tone_badge(tr(item.status), STATUS_TONES.get(item.status, "slate"))
        )
        if item.sensitive:
            badges.append(_tone_badge(tr("敏感 · 已脱敏"), "red"))
        if item.conflict:
            badges.append(_tone_badge(_issue_text(item), "red"))
        elif item.duplicate:
            badges.append(_tone_badge(_issue_text(item), "amber"))
        self.detail_badges.setText(" ".join(badges))
        self.detail_path.setText(
            item.primary_path
            if item.primary_path
            else "未发现配置文件（当前值来自进程继承或项目声明）"
        )

        reveal = self._reveal_sensitive
        values = {
            "分类 / 工具": f"{tr(item.category)} · {tr(item.tool)}",
            "状态": f"{tr(item.status)} · {summary_text}",
            "当前生效值": mask_value(item.effective_value, sensitive=item.sensitive, reveal=reveal),
            "配置声明值": mask_value(item.declared_value, sensitive=item.sensitive, reveal=reveal),
            "来源": summary_text,
            "建议修改位置": _suggestion_for(item),
            "用途": tr(item.purpose),
            "别名": " / ".join(item.aliases) if item.aliases else "—",
        }
        for name, text in values.items():
            widget = self.meta_labels[name]
            _set_label_text(widget, text)
            if isinstance(widget, QLineEdit):
                widget.setCursorPosition(0)

        self._source_records = list(item.sources)
        self.source_table.setRowCount(0)
        self.source_table.setRowCount(len(item.sources))
        for row, record in enumerate(item.sources):
            source_label = tr(record.label)
            source_item = QTableWidgetItem(source_label)
            source_item.setToolTip(source_label)
            value_text = mask_value(record.value, sensitive=item.sensitive, reveal=reveal)
            value_item = QTableWidgetItem(value_text)
            value_item.setFont(theme.mono_font(11))
            value_item.setToolTip(
                "敏感值已脱敏" if item.sensitive and not reveal else record.value
            )
            path_text = abbreviate_path(record.path, self._home) if record.path else "—"
            path_item = QTableWidgetItem(path_text)
            path_item.setToolTip(record.path or tr("当前进程环境"))
            line_item = QTableWidgetItem(str(record.line) if record.line else "—")
            for column, cell in enumerate((source_item, value_item, path_item, line_item)):
                self.source_table.setItem(row, column, cell)

        notes = [tr(note) for note in item.notes]
        if item.conflict:
            notes.insert(
                0,
                tr("检测到冲突：请以实际工具优先级为准，并尽量只保留一个来源。"),
            )
        if item.sensitive and not reveal:
            notes.append(
                tr("敏感信息默认完全脱敏；点击「显示敏感值」需要再次确认。")
            )
        self.detail_notice.setText("\n".join(notes))
        self.detail_notice.setStyleSheet(
            f"color: {theme.WARN_FG}; font-size: 11px;" if item.conflict else ""
        )
        self.detail_notice.setVisible(bool(notes))

        exists = bool(item.primary_path and Path(item.primary_path).exists())
        self.open_file_btn.setEnabled(exists)
        self.open_folder_btn.setEnabled(bool(item.primary_path and Path(item.primary_path).parent.is_dir()))
        self.reveal_btn.setEnabled(item.sensitive)
        self.reveal_btn.setText("隐藏敏感值" if reveal else "显示敏感值")
        self.open_file_btn.setToolTip(
            "用系统默认应用打开当前配置文件" if exists
            else "未发现可打开的文件"
        )

    def _toggle_reveal(self) -> None:
        item = self._selected_item()
        if item is None or not item.sensitive:
            return
        if not self._reveal_sensitive:
            ret = QMessageBox.question(
                self,
                "显示敏感信息",
                "当前配置项包含 API Key、Token、密码或含凭据的地址。\n\n"
                "仅在当前界面临时显示，不会写入磁盘或日志。确定显示吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ret != QMessageBox.StandardButton.Yes:
                return
        self._reveal_sensitive = not self._reveal_sensitive
        self._render_detail(item)

    # --------------------------------------------------------------- actions
    def _open_selected_file(self, *_args) -> None:
        item = self._selected_item()
        if item is None or not item.primary_path:
            return
        path = Path(item.primary_path)
        if not path.exists():
            QMessageBox.warning(self, "文件不存在", f"配置文件已不存在：\n{path}")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _open_selected_folder(self) -> None:
        item = self._selected_item()
        if item is None or not item.primary_path:
            return
        folder = Path(item.primary_path).parent
        if folder.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _open_source_row(self, row: int, _column: int) -> None:
        if 0 <= row < len(self._source_records):
            record = self._source_records[row]
            if record.path and Path(record.path).exists():
                QDesktopServices.openUrl(QUrl.fromLocalFile(record.path))

    def _show_context_menu(self, position) -> None:
        item = self._selected_item()
        if item is None:
            return
        menu = QMenu(self)
        open_action = menu.addAction("打开配置文件")
        open_action.setEnabled(bool(item.primary_path and Path(item.primary_path).exists()))
        open_action.triggered.connect(self._open_selected_file)
        folder_action = menu.addAction(platform_support.open_folder_action_text(True))
        folder_action.setEnabled(bool(item.primary_path and Path(item.primary_path).parent.is_dir()))
        folder_action.triggered.connect(self._open_selected_folder)
        menu.addSeparator()
        copy_name = menu.addAction("复制变量名")
        copy_name.triggered.connect(
            lambda: QApplication.clipboard().setText(item.key)
        )
        copy_value = menu.addAction("复制当前值（脱敏）")
        copy_value.triggered.connect(
            lambda: QApplication.clipboard().setText(
                mask_value(
                    item.effective_value if item.effective_value is not None
                    else item.declared_value,
                    sensitive=item.sensitive,
                )
            )
        )
        menu.exec(self.table.viewport().mapToGlobal(position))

    def _reset_filters(self) -> None:
        blocked = [self.category_filter, self.source_filter, self.status_filter, self.search]
        for widget in blocked:
            widget.blockSignals(True)
        self.category_filter.setCurrentIndex(0)
        self.source_filter.setCurrentIndex(0)
        self.status_filter.setCurrentIndex(0)
        self.search.clear()
        for widget in blocked:
            widget.blockSignals(False)
        self._rebuild_table(preferred_key=self._selected_key)
        self.search.setFocus()