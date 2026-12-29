"""Ollama Cache tab: inspect local models and delete cached models safely."""

from __future__ import annotations

import html
from pathlib import Path
from typing import Callable

from PySide6.QtCore import (
    QObject, QRunnable, QThreadPool, QTimer, QUrl, Qt, Signal, Slot,
)
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QFrame, QGridLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMenu, QMessageBox, QPushButton,
    QScrollArea, QSplitter, QTableWidget, QTabWidget, QVBoxLayout, QWidget,
)

from . import platform_support, theme
from .hf_cache_ui import _CacheTableHeader
from .i18n import join_clauses, translate
from .ollama_cache_monitor import (
    OllamaBlob, OllamaCacheSnapshot, OllamaDeleteOutcome, OllamaLayer,
    OllamaModel, delete_ollama_model, format_bytes, format_timestamp,
    ollama_models_dir, scan_ollama_cache, split_card_size,
)
from .widgets import (
    ALIGN_CENTER, ALIGN_LEFT, ALIGN_RIGHT, EmptyOverlay, MetricCard,
    PillDelegate, StyledComboBox, configure_splitter, make_item, search_icon,
)

MODEL_FILTER_OPTIONS = (
    ("全部状态", "all"),
    ("完整", "complete"),
    ("缺少分片", "missing"),
    ("大小不符", "mismatch"),
    ("清单异常", "warning"),
)
BLOB_FILTER_OPTIONS = (
    ("全部 Blob", "all"),
    ("被引用", "referenced"),
    ("孤立 Blob", "orphan"),
    ("未完成下载", "partial"),
    ("缺失", "missing"),
)

OLLAMA_HELP = (
    "查看本机 Ollama 模型缓存；删除模型前会明确确认，且仅移除该模型的清单"
    "及不再被其他模型引用的 Blob。\n"
    "模型目录默认位于 ~/.ollama/models，可通过 OLLAMA_MODELS 环境变量覆盖。"
)
BLOB_HELP = (
    "Blob 分片由模型清单引用；未引用的分片可能来自旧模型或未完成的拉取。"
    "删除模型时会保留仍被其他模型引用的共享 Blob。"
)
AVATAR_STYLE = (
    "background: {bg}; color: {fg}; border: 1px solid {border};"
    "border-radius: 11px; font-size: 16px; font-weight: 700;"
)


def _avatar_style(tone_name: str = "violet") -> str:
    fg, bg, border = theme.tone(tone_name)
    return AVATAR_STYLE.format(bg=bg, fg=fg, border=border)


def _path_box_style() -> str:
    return (
        f"background: {theme.SURFACE_ALT}; border: 1px solid {theme.BORDER_CARD};"
        "border-radius: 8px; padding: 7px 9px;"
    )


def _count_pill_style() -> str:
    return (
        f"background: {theme.ACCENT_SOFT}; color: {theme.ACCENT_HOVER};"
        f" border: 1px solid {theme.ACCENT_SOFT_BORDER};"
        "border-radius: 9px; padding: 1px 7px; font-size: 10px; font-weight: 700;"
    )


def _badge(text: str, fg: str = "") -> str:
    fg = fg or theme.source_color("SLATE")
    return (
        f"<span style='color:{fg};background:#F8FAFC;border:1px solid #E2E8F0;"
        "border-radius:9px;padding:2px 8px;font-size:11px;font-weight:600;'>"
        f"{html.escape(text)}</span>"
    )


def _set_text(widget: QWidget, text: str) -> None:
    widget.setText(text)
    widget.setToolTip(text)


def _short_path(path: str | Path) -> str:
    return platform_support.shorten_home(path)


def _time_text(timestamp: float | None) -> str:
    if timestamp is None:
        return "--:--:--"
    from datetime import datetime

    try:
        return datetime.fromtimestamp(float(timestamp)).strftime("%H:%M:%S")
    except (OverflowError, OSError, TypeError, ValueError):
        return "--:--:--"


def _model_status_color(model: OllamaModel) -> str:
    if model.status_key == "missing":
        return theme.source_color("RED")
    if model.status_key in {"mismatch", "warning"}:
        return theme.source_color("AMBER")
    return theme.source_color("GREEN")


def _blob_status_color(blob: OllamaBlob) -> str:
    if blob.status_key == "missing":
        return theme.source_color("RED")
    if blob.status_key == "partial":
        return theme.source_color("AMBER")
    if blob.status_key == "orphan":
        return theme.source_color("VIOLET")
    return theme.source_color("GREEN")


def _blob_avatar_tone(blob: OllamaBlob) -> str:
    return {
        "missing": "red",
        "partial": "amber",
        "orphan": "violet",
    }.get(blob.status_key, "green")


def _model_tooltip(model: OllamaModel) -> str:
    if model.missing_layers:
        return translate("缺少 {0} 个分片").format(model.missing_layers)
    if model.mismatched_layers:
        return translate("有 {0} 个分片大小不符").format(model.mismatched_layers)
    if model.warnings:
        return translate("模型清单包含 {0} 条提示").format(len(model.warnings))
    return translate(model.status_label)


def _layer_size_tooltip(layer: OllamaLayer) -> str:
    if layer.exists and layer.actual_size is not None:
        return translate("实际大小 {0} · 声明大小 {1}").format(
            format_bytes(layer.actual_size), format_bytes(layer.size_bytes)
        )
    if layer.partial_exists:
        return translate("未完成下载 · 声明大小 {0}").format(
            format_bytes(layer.size_bytes)
        )
    if not layer.exists:
        return translate("缺失分片 · 声明大小 {0}").format(
            format_bytes(layer.size_bytes)
        )
    return format_bytes(layer.size_bytes)


def _anomaly_text(snapshot: OllamaCacheSnapshot) -> str:
    parts: list[str] = []
    if snapshot.orphan_count:
        parts.append(
            translate("孤立 {0}（{1}）").format(
                snapshot.orphan_count, format_bytes(snapshot.orphan_bytes)
            )
        )
    if snapshot.partial_count:
        parts.append(
            translate("未完成 {0}（{1}）").format(
                snapshot.partial_count, format_bytes(snapshot.partial_bytes)
            )
        )
    if snapshot.missing_count:
        parts.append(translate("缺失 {0}").format(snapshot.missing_count))
    if not parts:
        return ""
    return translate("发现异常分片：{0}").format(" · ".join(parts))


class _TaskError:
    def __init__(self, message: str):
        self.message = message


def _delete_error_text(exc: BaseException) -> str:
    if isinstance(exc, PermissionError):
        return f"权限不足，无法删除 Ollama 缓存：{exc}"
    return str(exc) or "删除 Ollama 模型失败"


class _OllamaScanSignals(QObject):
    done = Signal(int, object)


class _OllamaScanTask(QRunnable):
    """Runs ``scan_ollama_cache`` off the UI thread."""

    def __init__(self, request_id: int, cache_dir: Path):
        super().__init__()
        self.request_id = request_id
        self.cache_dir = cache_dir
        self.signals = _OllamaScanSignals()

    def run(self) -> None:
        try:
            snapshot = scan_ollama_cache(self.cache_dir)
        except Exception as exc:
            snapshot = _TaskError(str(exc) or "扫描 Ollama 缓存失败")
        self.signals.done.emit(self.request_id, snapshot)


class _OllamaDeleteSignals(QObject):
    done = Signal(int, object)


class _OllamaDeleteTask(QRunnable):
    """Deletes one cached Ollama model off the UI thread."""

    def __init__(self, request_id: int, model_id: str, cache_dir: Path):
        super().__init__()
        self.request_id = request_id
        self.model_id = model_id
        self.cache_dir = cache_dir
        self.signals = _OllamaDeleteSignals()

    def run(self) -> None:
        try:
            outcome = delete_ollama_model(self.model_id, self.cache_dir)
        except Exception as exc:
            outcome = _TaskError(_delete_error_text(exc))
        self.signals.done.emit(self.request_id, outcome)


class OllamaCacheMonitorWidget(QWidget):
    """Ollama cache monitor with confirmed model deletion."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        cache_dir: str | Path | None = None,
        autostart: bool = True,
    ):
        super().__init__(parent)
        self.setObjectName("ollamaCacheMonitor")
        self._cache_dir = (
            Path(cache_dir).expanduser()
            if cache_dir is not None
            else ollama_models_dir()
        )
        self._snapshot: OllamaCacheSnapshot | None = None
        self._models: list[OllamaModel] = []
        self._blobs: list[OllamaBlob] = []
        self._selected_model_id: str | None = None
        self._selected_blob_name: str | None = None
        self._request_id = 0
        self._scan_in_flight = False
        self._scan_pending = False
        self._scan_tasks: dict[int, _OllamaScanTask] = {}
        self._deleting = False
        self._delete_request_id = 0
        self._delete_tasks: dict[int, _OllamaDeleteTask] = {}
        self._action_note_renderer: Callable[[], str] | None = None
        self._action_note_error = False
        self._base_summary = ""
        self._blob_base_summary = ""
        self._last_error_message: str | None = None
        self._autostart = autostart

        self._build_ui()
        self._clear_model_detail()
        self._clear_blob_detail()

        # Initial load only while this tab is actually on screen; never scan
        # the model directory while the tab (or window) is hidden.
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
        self.card_models = MetricCard(
            "模型", accent="BLUE", unit="个", caption="本地已缓存模型",
        )
        self.card_size = MetricCard(
            "占用空间", accent="VIOLET", unit="",
            caption="Ollama 模型缓存磁盘占用",
        )
        self.card_blobs = MetricCard(
            "Blobs", accent="GREEN", unit="个", caption="去重后的内容分片",
        )
        self.card_issues = MetricCard(
            "异常分片", accent="AMBER", unit="个",
            caption="孤立、未完成或缺失的 Blob",
        )
        for card in (
            self.card_models, self.card_size, self.card_blobs, self.card_issues
        ):
            card.setMinimumHeight(86)
            card.layout().setContentsMargins(16, 10, 16, 9)
            card.value.setStyleSheet("font-size: 24px;")
            cards.addWidget(card, 1)
        layout.addLayout(cards)

        self.sub_tabs = QTabWidget()
        self.sub_tabs.setObjectName("subTabs")
        self.sub_tabs.addTab(self._build_models_tab(), "模型缓存")
        self.sub_tabs.addTab(self._build_blobs_tab(), "Blobs 与异常")
        layout.addWidget(self.sub_tabs, 1)

    @staticmethod
    def _configure_table(
        table: QTableWidget,
        headers: list[str],
        widths: dict[int, int],
        aligns: dict[int, int],
        *,
        row_height: int = 38,
        flex_column: int | None = 0,
        pill_column: int | None = 1,
    ) -> None:
        header = _CacheTableHeader(
            table, flex_column=-1 if flex_column is None else flex_column
        )
        table.setHorizontalHeader(header)
        table.setHorizontalHeaderLabels(headers)
        table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setAlternatingRowColors(True)
        table.setShowGrid(False)
        table.setWordWrap(False)
        table.setMouseTracking(True)
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(row_height)
        for column in range(table.columnCount()):
            header.setSectionResizeMode(
                column, QHeaderView.ResizeMode.Interactive
            )
        for column, width in widths.items():
            table.setColumnWidth(column, width)
        if flex_column is not None:
            table.setColumnWidth(
                flex_column, max(header.minimumSectionSize(), 200)
            )
        for column, align in aligns.items():
            item = table.horizontalHeaderItem(column)
            if item is not None:
                item.setData(Qt.ItemDataRole.TextAlignmentRole, align)
        if pill_column is not None:
            table.setItemDelegateForColumn(
                pill_column, PillDelegate(table)
            )

    def _build_models_tab(self) -> QWidget:
        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 4, 0, 0)
        page_layout.setSpacing(0)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        # ---- left: cached models
        left = QFrame()
        left.setObjectName("panel")
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(14, 12, 14, 12)
        left_layout.setSpacing(9)

        header = QHBoxLayout()
        header.setSpacing(8)
        title = QLabel("本地模型")
        title.setObjectName("panelTitle")
        hint = QLabel("Ollama")
        hint.setObjectName("panelHint")
        header.addWidget(title)
        header.addSpacing(2)
        header.addWidget(hint)
        header.addStretch(1)
        self.refresh_btn = QPushButton("刷新")
        self.refresh_btn.setObjectName("primaryButton")
        self.refresh_btn.setToolTip("重新扫描本地 Ollama 模型缓存")
        self.refresh_btn.clicked.connect(
            lambda: self.refresh_cache(manual=True)
        )
        header.addWidget(self.refresh_btn)
        left_layout.addLayout(header)

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.search = QLineEdit()
        self.search.setObjectName("searchBox")
        self.search.setPlaceholderText("搜索模型、标签、注册表或分片摘要…")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(
            search_icon(), QLineEdit.ActionPosition.LeadingPosition
        )
        self.search.textChanged.connect(self._on_model_search_changed)
        controls.addWidget(self.search, 1)

        self.status_filter = StyledComboBox()
        for label, key in MODEL_FILTER_OPTIONS:
            self.status_filter.addItem(label, key)
        self.status_filter.setMinimumWidth(114)
        self.status_filter.setToolTip("按模型分片状态筛选")
        self.status_filter.currentIndexChanged.connect(
            self._on_model_filter_changed
        )
        controls.addWidget(self.status_filter)

        self.reset_btn = QPushButton("清空")
        self.reset_btn.setObjectName("compactButton")
        self.reset_btn.setToolTip("清空搜索与状态筛选")
        self.reset_btn.clicked.connect(self._reset_model_filters)
        controls.addWidget(self.reset_btn)
        left_layout.addLayout(controls)

        dir_row = QHBoxLayout()
        dir_row.setSpacing(8)
        dir_label = QLabel("模型目录")
        dir_label.setObjectName("fieldLabel")
        dir_row.addWidget(dir_label)
        self.cache_dir_box = QLineEdit()
        self.cache_dir_box.setReadOnly(True)
        self.cache_dir_box.setObjectName("valueBox")
        self.cache_dir_box.setFont(theme.mono_font(10))
        self.cache_dir_box.setStyleSheet(_path_box_style())
        self.cache_dir_box.setToolTip(str(self._cache_dir))
        self.cache_dir_box.setText(_short_path(self._cache_dir))
        self.cache_dir_box.setCursorPosition(0)
        dir_row.addWidget(self.cache_dir_box, 1)
        self.dir_copy_btn = QPushButton("复制")
        self.dir_copy_btn.setObjectName("compactButton")
        self.dir_copy_btn.setToolTip("复制完整 Ollama 模型目录路径")
        self.dir_copy_btn.clicked.connect(self._copy_cache_dir)
        dir_row.addWidget(self.dir_copy_btn)
        self.dir_open_btn = QPushButton("打开")
        self.dir_open_btn.setObjectName("compactButton")
        self.dir_open_btn.setToolTip(
            f"{platform_support.open_folder_phrase()}打开 Ollama 模型目录"
        )
        self.dir_open_btn.clicked.connect(self._open_cache_dir)
        self.dir_open_btn.setEnabled(self._cache_dir.is_dir())
        dir_row.addWidget(self.dir_open_btn)
        left_layout.addLayout(dir_row)

        self.table = QTableWidget(0, 7)
        self._configure_table(
            self.table,
            ["模型", "标签", "来源", "大小", "Layers", "状态", "最近修改"],
            {1: 74, 2: 140, 3: 92, 4: 68, 5: 98, 6: 138},
            {
                0: ALIGN_LEFT, 1: ALIGN_CENTER, 2: ALIGN_LEFT,
                3: ALIGN_RIGHT, 4: ALIGN_RIGHT, 5: ALIGN_CENTER,
                6: ALIGN_LEFT,
            },
            flex_column=0,
            pill_column=5,
        )
        self.table.setSortingEnabled(True)
        self.table.horizontalHeader().setSortIndicator(
            3, Qt.SortOrder.DescendingOrder
        )
        self.table.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu
        )
        self.table.customContextMenuRequested.connect(
            self._show_model_context_menu
        )
        self.table.itemSelectionChanged.connect(
            self._on_model_selection_changed
        )
        left_layout.addWidget(self.table, 1)
        self.table_empty = EmptyOverlay(
            self.table.viewport(), "正在读取 Ollama 缓存…"
        )

        self.anomaly_frame = QFrame()
        self.anomaly_frame.setObjectName("infoCard")
        anomaly_layout = QHBoxLayout(self.anomaly_frame)
        anomaly_layout.setContentsMargins(12, 7, 12, 7)
        anomaly_layout.setSpacing(8)
        self.anomaly_label = QLabel("")
        self.anomaly_label.setObjectName("mutedNote")
        self.anomaly_label.setWordWrap(True)
        anomaly_layout.addWidget(self.anomaly_label, 1)
        self.anomaly_frame.hide()
        left_layout.addWidget(self.anomaly_frame)

        self.list_note = QLabel("正在读取 Ollama 模型缓存…")
        self.list_note.setObjectName("mutedNote")
        self.list_note.setWordWrap(True)
        left_layout.addWidget(self.list_note)

        self.scan_note = QLabel("")
        self.scan_note.setObjectName("mutedNote")
        self.scan_note.setWordWrap(True)
        self.scan_note.hide()
        left_layout.addWidget(self.scan_note)

        self.action_note = QLabel("")
        self.action_note.setObjectName("mutedNote")
        self.action_note.setWordWrap(True)
        self.action_note.hide()
        left_layout.addWidget(self.action_note)

        # ---- right: model detail
        right = QFrame()
        right.setObjectName("panel")
        right.setMinimumWidth(380)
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
        detail_content.setObjectName("ollamaDetailContent")
        detail_content.setStyleSheet(
            "QWidget#ollamaDetailContent { background: transparent; }"
        )
        right_layout = QVBoxLayout(detail_content)
        right_layout.setContentsMargins(18, 16, 18, 16)
        right_layout.setSpacing(11)
        self.detail_scroll.setWidget(detail_content)
        self.detail_scroll.viewport().setAutoFillBackground(False)
        right_outer.addWidget(self.detail_scroll)

        identity = QHBoxLayout()
        identity.setSpacing(10)
        self.identity_avatar = QLabel("O")
        self.identity_avatar.setFixedSize(38, 38)
        self.identity_avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.identity_avatar.setStyleSheet(_avatar_style("slate"))
        identity.addWidget(
            self.identity_avatar, 0, Qt.AlignmentFlag.AlignTop
        )

        identity_text = QVBoxLayout()
        identity_text.setSpacing(2)
        self.detail_title = QLabel("选择一个模型")
        self.detail_title.setObjectName("panelTitle")
        self.detail_title.setWordWrap(True)
        self.detail_title.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.detail_subtitle = QLabel("从左侧列表选择模型查看详情")
        self.detail_subtitle.setObjectName("panelHint")
        self.detail_subtitle.setWordWrap(True)
        self.detail_subtitle.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        identity_text.addWidget(self.detail_title)
        identity_text.addWidget(self.detail_subtitle)
        identity.addLayout(identity_text, 1)
        self.detail_badges = QLabel("")
        self.detail_badges.setTextFormat(Qt.TextFormat.RichText)
        identity.addWidget(
            self.detail_badges, 0, Qt.AlignmentFlag.AlignTop
        )
        right_layout.addLayout(identity)

        endpoint = QFrame()
        endpoint.setObjectName("infoCard")
        endpoint_grid = QGridLayout(endpoint)
        endpoint_grid.setContentsMargins(14, 10, 14, 11)
        endpoint_grid.setHorizontalSpacing(22)
        endpoint_grid.setVerticalSpacing(2)
        self.meta_labels: dict[str, QWidget] = {}

        def add_meta(
            column: int,
            row: int,
            key: str,
            caption: str,
            value_style: str = "",
        ) -> QLabel:
            cap = QLabel(caption)
            cap.setObjectName("fieldLabel")
            value = QLabel("—")
            value.setObjectName("fieldValue")
            value.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
            )
            if value_style:
                value.setStyleSheet(value_style)
            endpoint_grid.addWidget(cap, row * 2, column)
            endpoint_grid.addWidget(value, row * 2 + 1, column)
            self.meta_labels[key] = value
            return value

        add_meta(
            0, 0, "状态", "状态",
            "font-size: 15px; font-weight: 700;",
        )
        add_meta(
            1, 0, "占用空间", "占用空间",
            "font-size: 15px; font-weight: 700;",
        )
        add_meta(
            0, 1, "分片", "分片",
            f"font-size: 11px; color: {theme.TEXT_SOFT};",
        )
        add_meta(
            1, 1, "最近修改", "最近修改",
            f"font-size: 11px; color: {theme.TEXT_SOFT};",
        )
        endpoint_grid.setColumnStretch(0, 1)
        endpoint_grid.setColumnStretch(1, 1)
        right_layout.addWidget(endpoint)

        path_head = QHBoxLayout()
        path_head.setSpacing(8)
        path_title = QLabel("模型清单")
        path_title.setObjectName("sectionLabel")
        path_head.addWidget(path_title)
        path_head.addStretch(1)
        self.path_copy_btn = QPushButton("复制路径")
        self.path_copy_btn.setObjectName("compactButton")
        self.path_copy_btn.setToolTip("复制完整模型清单路径")
        self.path_copy_btn.clicked.connect(self._copy_manifest_path)
        path_head.addWidget(self.path_copy_btn)
        self.folder_btn = QPushButton("打开目录")
        self.folder_btn.setObjectName("compactButton")
        self.folder_btn.setToolTip(
            f"{platform_support.open_folder_phrase()}打开模型清单所在目录"
        )
        self.folder_btn.clicked.connect(self._open_manifest_folder)
        path_head.addWidget(self.folder_btn)
        right_layout.addLayout(path_head)

        self.path_box = QLineEdit()
        self.path_box.setReadOnly(True)
        self.path_box.setObjectName("valueBox")
        self.path_box.setFont(theme.mono_font(11))
        self.path_box.setCursorPosition(0)
        self.path_box.setStyleSheet(_path_box_style())
        right_layout.addWidget(self.path_box)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.delete_model_btn = QPushButton("删除模型")
        self.delete_model_btn.setObjectName("dangerOutlineButton")
        self.delete_model_btn.setToolTip(
            "从本地 Ollama 缓存删除所选模型及其独占 Blob（不可恢复）"
        )
        self.delete_model_btn.clicked.connect(self._confirm_delete_model)
        self.delete_model_btn.setEnabled(False)
        actions.addWidget(self.delete_model_btn)
        actions.addStretch(1)
        self.copy_model_btn = QPushButton("复制模型 ID")
        self.copy_model_btn.setObjectName("compactButton")
        self.copy_model_btn.setToolTip(
            "复制完整模型标识（注册表/命名空间/模型:标签）"
        )
        self.copy_model_btn.clicked.connect(self._copy_model_id)
        actions.addWidget(self.copy_model_btn)
        right_layout.addLayout(actions)

        layers_head = QHBoxLayout()
        layers_head.setSpacing(8)
        layers_title = QLabel("Layers")
        layers_title.setObjectName("sectionLabel")
        layers_head.addWidget(layers_title)
        self.layers_count = QLabel("0")
        self.layers_count.setStyleSheet(_count_pill_style())
        layers_head.addWidget(self.layers_count)
        layers_head.addStretch(1)
        right_layout.addLayout(layers_head)

        self.layers_table = QTableWidget(0, 4)
        self._configure_table(
            self.layers_table,
            ["类型", "分片摘要", "大小", "状态"],
            {0: 116, 2: 88, 3: 92},
            {
                0: ALIGN_LEFT, 1: ALIGN_LEFT,
                2: ALIGN_RIGHT, 3: ALIGN_CENTER,
            },
            row_height=32,
            flex_column=1,
            pill_column=3,
        )
        self.layers_table.hide()
        right_layout.addWidget(self.layers_table)

        self.detail_warnings = QLabel("")
        self.detail_warnings.setObjectName("mutedNote")
        self.detail_warnings.setWordWrap(True)
        self.detail_warnings.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.detail_warnings.hide()
        right_layout.addWidget(self.detail_warnings)

        self.detail_note = QLabel(OLLAMA_HELP)
        self.detail_note.setObjectName("mutedNote")
        self.detail_note.setWordWrap(True)
        right_layout.addWidget(self.detail_note)
        right_layout.addStretch(1)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 0)
        splitter.setSizes([760, 420])
        configure_splitter(splitter)
        page_layout.addWidget(splitter, 1)
        return page

    def _build_blobs_tab(self) -> QWidget:
        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 4, 0, 0)
        page_layout.setSpacing(0)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        # ---- left: blob files
        left = QFrame()
        left.setObjectName("panel")
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(14, 12, 14, 12)
        left_layout.setSpacing(9)

        header = QHBoxLayout()
        header.setSpacing(8)
        title = QLabel("Blob 文件")
        title.setObjectName("panelTitle")
        hint = QLabel("Ollama blobs")
        hint.setObjectName("panelHint")
        header.addWidget(title)
        header.addSpacing(2)
        header.addWidget(hint)
        header.addStretch(1)
        self.blob_refresh_btn = QPushButton("刷新")
        self.blob_refresh_btn.setObjectName("primaryButton")
        self.blob_refresh_btn.setToolTip("重新扫描本地 Ollama Blob 文件")
        self.blob_refresh_btn.clicked.connect(
            lambda: self.refresh_cache(manual=True)
        )
        header.addWidget(self.blob_refresh_btn)
        left_layout.addLayout(header)

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.blob_search = QLineEdit()
        self.blob_search.setObjectName("searchBox")
        self.blob_search.setPlaceholderText("搜索分片摘要、文件名或引用模型…")
        self.blob_search.setClearButtonEnabled(True)
        self.blob_search.addAction(
            search_icon(), QLineEdit.ActionPosition.LeadingPosition
        )
        self.blob_search.textChanged.connect(self._on_blob_search_changed)
        controls.addWidget(self.blob_search, 1)

        self.blob_filter = StyledComboBox()
        for label, key in BLOB_FILTER_OPTIONS:
            self.blob_filter.addItem(label, key)
        self.blob_filter.setMinimumWidth(118)
        self.blob_filter.setToolTip("按 Blob 引用与下载状态筛选")
        self.blob_filter.currentIndexChanged.connect(
            self._on_blob_filter_changed
        )
        controls.addWidget(self.blob_filter)

        self.blob_reset_btn = QPushButton("清空")
        self.blob_reset_btn.setObjectName("compactButton")
        self.blob_reset_btn.setToolTip("清空 Blob 搜索与状态筛选")
        self.blob_reset_btn.clicked.connect(self._reset_blob_filters)
        controls.addWidget(self.blob_reset_btn)
        left_layout.addLayout(controls)

        self.blob_table = QTableWidget(0, 5)
        self._configure_table(
            self.blob_table,
            ["分片摘要", "状态", "引用模型", "大小", "最近修改"],
            {1: 104, 2: 82, 3: 92, 4: 138},
            {
                0: ALIGN_LEFT, 1: ALIGN_CENTER, 2: ALIGN_RIGHT,
                3: ALIGN_RIGHT, 4: ALIGN_LEFT,
            },
            flex_column=0,
            pill_column=1,
        )
        self.blob_table.setSortingEnabled(True)
        self.blob_table.horizontalHeader().setSortIndicator(
            3, Qt.SortOrder.DescendingOrder
        )
        self.blob_table.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu
        )
        self.blob_table.customContextMenuRequested.connect(
            self._show_blob_context_menu
        )
        self.blob_table.itemSelectionChanged.connect(
            self._on_blob_selection_changed
        )
        left_layout.addWidget(self.blob_table, 1)
        self.blob_empty = EmptyOverlay(
            self.blob_table.viewport(), "正在读取 Ollama Blob 分片…"
        )

        self.blob_list_note = QLabel("正在读取 Ollama Blob 分片…")
        self.blob_list_note.setObjectName("mutedNote")
        self.blob_list_note.setWordWrap(True)
        left_layout.addWidget(self.blob_list_note)

        # ---- right: blob detail
        right = QFrame()
        right.setObjectName("panel")
        right.setMinimumWidth(380)
        right_outer = QVBoxLayout(right)
        right_outer.setContentsMargins(0, 0, 0, 0)
        right_outer.setSpacing(0)

        self.blob_detail_scroll = QScrollArea()
        self.blob_detail_scroll.setWidgetResizable(True)
        self.blob_detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.blob_detail_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.blob_detail_scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
        )
        detail_content = QWidget()
        detail_content.setObjectName("ollamaBlobDetailContent")
        detail_content.setStyleSheet(
            "QWidget#ollamaBlobDetailContent { background: transparent; }"
        )
        right_layout = QVBoxLayout(detail_content)
        right_layout.setContentsMargins(18, 16, 18, 16)
        right_layout.setSpacing(11)
        self.blob_detail_scroll.setWidget(detail_content)
        self.blob_detail_scroll.viewport().setAutoFillBackground(False)
        right_outer.addWidget(self.blob_detail_scroll)

        identity = QHBoxLayout()
        identity.setSpacing(10)
        self.blob_identity_avatar = QLabel("B")
        self.blob_identity_avatar.setFixedSize(38, 38)
        self.blob_identity_avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.blob_identity_avatar.setStyleSheet(_avatar_style("slate"))
        identity.addWidget(
            self.blob_identity_avatar, 0, Qt.AlignmentFlag.AlignTop
        )

        identity_text = QVBoxLayout()
        identity_text.setSpacing(2)
        self.blob_detail_title = QLabel("选择一个 Blob 分片")
        self.blob_detail_title.setObjectName("panelTitle")
        self.blob_detail_title.setWordWrap(True)
        self.blob_detail_title.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.blob_detail_subtitle = QLabel("从左侧列表选择分片查看详情")
        self.blob_detail_subtitle.setObjectName("panelHint")
        self.blob_detail_subtitle.setWordWrap(True)
        self.blob_detail_subtitle.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        identity_text.addWidget(self.blob_detail_title)
        identity_text.addWidget(self.blob_detail_subtitle)
        identity.addLayout(identity_text, 1)
        self.blob_detail_badges = QLabel("")
        self.blob_detail_badges.setTextFormat(Qt.TextFormat.RichText)
        identity.addWidget(
            self.blob_detail_badges, 0, Qt.AlignmentFlag.AlignTop
        )
        right_layout.addLayout(identity)

        endpoint = QFrame()
        endpoint.setObjectName("infoCard")
        endpoint_grid = QGridLayout(endpoint)
        endpoint_grid.setContentsMargins(14, 10, 14, 11)
        endpoint_grid.setHorizontalSpacing(22)
        endpoint_grid.setVerticalSpacing(2)
        self.blob_meta_labels: dict[str, QWidget] = {}

        def add_blob_meta(
            column: int,
            row: int,
            key: str,
            caption: str,
            value_style: str = "",
        ) -> QLabel:
            cap = QLabel(caption)
            cap.setObjectName("fieldLabel")
            value = QLabel("—")
            value.setObjectName("fieldValue")
            value.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
            )
            if value_style:
                value.setStyleSheet(value_style)
            endpoint_grid.addWidget(cap, row * 2, column)
            endpoint_grid.addWidget(value, row * 2 + 1, column)
            self.blob_meta_labels[key] = value
            return value

        add_blob_meta(
            0, 0, "状态", "状态",
            f"font-size: 11px; color: {theme.TEXT_SOFT};",
        )
        add_blob_meta(
            1, 0, "大小", "大小",
            "font-size: 15px; font-weight: 700;",
        )
        add_blob_meta(
            0, 1, "引用模型数", "引用模型数",
            f"font-size: 11px; color: {theme.TEXT_SOFT};",
        )
        add_blob_meta(
            1, 1, "最近修改", "最近修改",
            f"font-size: 11px; color: {theme.TEXT_SOFT};",
        )
        endpoint_grid.setColumnStretch(0, 1)
        endpoint_grid.setColumnStretch(1, 1)
        right_layout.addWidget(endpoint)

        path_head = QHBoxLayout()
        path_head.setSpacing(8)
        path_title = QLabel("分片路径")
        path_title.setObjectName("sectionLabel")
        path_head.addWidget(path_title)
        path_head.addStretch(1)
        self.blob_path_copy_btn = QPushButton("复制路径")
        self.blob_path_copy_btn.setObjectName("compactButton")
        self.blob_path_copy_btn.setToolTip("复制完整分片路径")
        self.blob_path_copy_btn.clicked.connect(self._copy_blob_path)
        path_head.addWidget(self.blob_path_copy_btn)
        self.blob_folder_btn = QPushButton("打开目录")
        self.blob_folder_btn.setObjectName("compactButton")
        self.blob_folder_btn.setToolTip(
            f"{platform_support.open_folder_phrase()}打开分片所在目录"
        )
        self.blob_folder_btn.clicked.connect(self._open_blob_folder)
        path_head.addWidget(self.blob_folder_btn)
        right_layout.addLayout(path_head)

        self.blob_path_box = QLineEdit()
        self.blob_path_box.setReadOnly(True)
        self.blob_path_box.setObjectName("valueBox")
        self.blob_path_box.setFont(theme.mono_font(11))
        self.blob_path_box.setCursorPosition(0)
        self.blob_path_box.setStyleSheet(_path_box_style())
        right_layout.addWidget(self.blob_path_box)

        refs_head = QHBoxLayout()
        refs_head.setSpacing(8)
        refs_title = QLabel("引用模型")
        refs_title.setObjectName("sectionLabel")
        refs_head.addWidget(refs_title)
        self.blob_refs_count = QLabel("0")
        self.blob_refs_count.setStyleSheet(_count_pill_style())
        refs_head.addWidget(self.blob_refs_count)
        refs_head.addStretch(1)
        right_layout.addLayout(refs_head)

        self.blob_refs_label = QLabel("—")
        self.blob_refs_label.setObjectName("mutedNote")
        self.blob_refs_label.setWordWrap(True)
        self.blob_refs_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        right_layout.addWidget(self.blob_refs_label)

        self.blob_detail_note = QLabel(BLOB_HELP)
        self.blob_detail_note.setObjectName("mutedNote")
        self.blob_detail_note.setWordWrap(True)
        right_layout.addWidget(self.blob_detail_note)
        right_layout.addStretch(1)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 0)
        splitter.setSizes([760, 420])
        configure_splitter(splitter)
        page_layout.addWidget(splitter, 1)
        return page

    # ------------------------------------------------------------- styling
    @staticmethod
    def _set_note_style(label: QLabel, token: str) -> None:
        label._note_token = token
        label.setStyleSheet(f"color: {theme.color(token)}; font-size: 11px;")

    def apply_app_theme(self) -> None:
        for name in ("cache_dir_box", "path_box", "blob_path_box"):
            box = getattr(self, name, None)
            if box is not None:
                box.setStyleSheet(_path_box_style())
        for name in ("layers_count", "blob_refs_count"):
            label = getattr(self, name, None)
            if label is not None:
                label.setStyleSheet(_count_pill_style())
        for name in (
            "scan_note", "anomaly_label", "detail_warnings", "action_note",
        ):
            label = getattr(self, name, None)
            token = getattr(label, "_note_token", None) if label is not None else None
            if token:
                label.setStyleSheet(
                    f"color: {theme.color(token)}; font-size: 11px;"
                )
        if hasattr(self, "meta_labels"):
            for key in ("分片", "最近修改"):
                widget = self.meta_labels.get(key)
                if widget is not None:
                    widget.setStyleSheet(
                        f"font-size: 11px; color: {theme.TEXT_SOFT};"
                    )
                    widget.setFont(theme.mono_font(11))
        if hasattr(self, "blob_meta_labels"):
            for key in ("状态", "引用模型数", "最近修改"):
                widget = self.blob_meta_labels.get(key)
                if widget is not None:
                    widget.setStyleSheet(
                        f"font-size: 11px; color: {theme.TEXT_SOFT};"
                    )
                    if key in ("引用模型数", "最近修改"):
                        widget.setFont(theme.mono_font(11))
        if self._snapshot is not None:
            self._rebuild_model_table(preferred_id=self._selected_model_id)
            self._rebuild_blob_table(preferred_name=self._selected_blob_name)
        model = self._selected_model() if hasattr(self, "table") else None
        if model is not None:
            self._render_model_detail(model)
        elif hasattr(self, "path_box"):
            self._clear_model_detail()
        blob = self._selected_blob() if hasattr(self, "blob_table") else None
        if blob is not None:
            self._render_blob_detail(blob)
        elif hasattr(self, "blob_path_box"):
            self._clear_blob_detail()

    # ------------------------------------------------------------- scanning
    def _is_active(self) -> bool:
        return bool(self.isVisible() and not self.window().isMinimized())

    def sync_activity(self) -> None:
        """Arm the first-load timer only while visible and not loaded yet."""
        if (
            self._is_active()
            and self._autostart
            and self._snapshot is None
            and not self._scan_in_flight
        ):
            if not self._show_refresh_timer.isActive():
                self._show_refresh_timer.start()
        else:
            self._show_refresh_timer.stop()

    def showEvent(self, event):
        super().showEvent(event)
        self.sync_activity()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.sync_activity()

    def _maybe_initial_refresh(self) -> None:
        if (
            self._autostart
            and self._is_active()
            and self._snapshot is None
            and not self._scan_in_flight
        ):
            self.refresh_cache(manual=False)

    def refresh_cache(self, manual: bool = False) -> None:
        if self._deleting:
            self._scan_pending = True
            return
        if self._scan_in_flight:
            self._scan_pending = True
            return
        self._scan_in_flight = True
        self._request_id += 1
        request_id = self._request_id
        self.refresh_btn.setEnabled(False)
        self.refresh_btn.setText("扫描中…")
        self.blob_refresh_btn.setEnabled(False)
        self.blob_refresh_btn.setText("扫描中…")
        self._update_delete_buttons()
        task = _OllamaScanTask(request_id, self._cache_dir)
        task.signals.done.connect(self._on_scan_done)
        self._scan_tasks[request_id] = task
        QThreadPool.globalInstance().start(task)

    @Slot(int, object)
    def _on_scan_done(self, request_id: int, payload: object) -> None:
        self._scan_tasks.pop(request_id, None)
        if request_id != self._request_id:
            return
        self._scan_in_flight = False
        self.refresh_btn.setText("刷新")
        self.blob_refresh_btn.setText("刷新")
        busy = self._deleting
        self.refresh_btn.setEnabled(not busy)
        self.blob_refresh_btn.setEnabled(not busy)
        if isinstance(payload, OllamaCacheSnapshot):
            self.apply_cache_snapshot(payload)
        elif isinstance(payload, _TaskError):
            self._show_scan_error(payload.message)
        else:
            self._show_scan_error("扫描 Ollama 缓存失败：返回了未知数据")
        self._update_delete_buttons()
        if self._scan_pending:
            self._scan_pending = False
            self.refresh_cache(manual=False)

    def _show_scan_error(self, message: str) -> None:
        self._last_error_message = message
        text = translate("扫描失败：{0}").format(translate(message))
        self._set_note_style(self.scan_note, "AMBER")
        self.scan_note.setText(text)
        self.scan_note.setToolTip(text)
        self.scan_note.show()
        if self._snapshot is None:
            self.list_note.setText("尚未读取到 Ollama 缓存信息")
            self.table_empty.setText("无法读取 Ollama 模型缓存")
            self.table_empty.set_shown(True)
            self.dir_open_btn.setEnabled(self._cache_dir.is_dir())
            self.blob_list_note.setText("尚未读取到 Ollama Blob 分片信息")
            self.blob_empty.setText("无法读取 Ollama Blob 分片")
            self.blob_empty.set_shown(True)

    def apply_cache_snapshot(self, snapshot: OllamaCacheSnapshot) -> None:
        """Apply a scan result (also used by offscreen tests)."""
        self._snapshot = snapshot
        self._last_error_message = None
        self._cache_dir = snapshot.cache_dir
        self._models = list(snapshot.models)
        self._blobs = list(snapshot.blobs)

        self.card_models.set_value(str(snapshot.model_count))
        value, unit = split_card_size(snapshot.total_bytes)
        self.card_size.set_value(value, unit)
        self.card_blobs.set_value(str(snapshot.blob_count))
        self.card_issues.set_value(str(snapshot.issue_count))

        self.cache_dir_box.setToolTip(str(self._cache_dir))
        self.cache_dir_box.setText(_short_path(self._cache_dir))
        self.cache_dir_box.setCursorPosition(0)
        self.dir_open_btn.setEnabled(self._cache_dir.is_dir())

        if snapshot.exists:
            self._base_summary = translate(
                "共 {0} 个模型 · {1} 个 Blob · 占用 {2} · 扫描于 {3}"
            ).format(
                snapshot.model_count,
                snapshot.blob_count,
                format_bytes(snapshot.total_bytes),
                _time_text(snapshot.scanned_at),
            )
            referenced = sum(
                1 for blob in snapshot.blobs
                if blob.status_key == "referenced"
            )
            self._blob_base_summary = translate(
                "共 {0} 个 Blob 文件 · 被引用 {1} · 孤立 {2} · 未完成 {3} · 缺失 {4} · 扫描于 {5}"
            ).format(
                snapshot.blob_count,
                referenced,
                snapshot.orphan_count,
                snapshot.partial_count,
                snapshot.missing_count,
                _time_text(snapshot.scanned_at),
            )
        else:
            self._base_summary = translate(
                "Ollama 模型缓存目录尚不存在；拉取模型后会自动创建。"
            )
            self._blob_base_summary = self._base_summary

        warnings = [warning for warning in snapshot.warnings if warning]
        if warnings:
            translated = [translate(warning) for warning in warnings]
            self._set_note_style(self.scan_note, "AMBER")
            self.scan_note.setText(
                translate("提示：{0}").format(join_clauses(translated[:3]))
            )
            self.scan_note.setToolTip(join_clauses(translated))
            self.scan_note.show()
        else:
            self.scan_note.setText("")
            self.scan_note.hide()

        anomaly_text = _anomaly_text(snapshot)
        if anomaly_text:
            self._set_note_style(self.anomaly_label, "AMBER")
            self.anomaly_label.setText(anomaly_text)
            self.anomaly_label.setToolTip(anomaly_text)
            self.anomaly_frame.show()
        else:
            self.anomaly_label.setText("")
            self.anomaly_frame.hide()

        self._rebuild_model_table(preferred_id=self._selected_model_id)
        self._rebuild_blob_table(preferred_name=self._selected_blob_name)
        self._update_delete_buttons()

    def apply_language(self) -> None:
        """Rebuild data-driven display text after a live language switch."""
        if not hasattr(self, "table"):
            return
        previous_error = self._last_error_message
        if self._snapshot is not None:
            self.apply_cache_snapshot(self._snapshot)
            model = self._selected_model()
            if model is not None:
                self._render_model_detail(model)
            else:
                self._clear_model_detail()
            blob = self._selected_blob()
            if blob is not None:
                self._render_blob_detail(blob)
            else:
                self._clear_blob_detail()
            if previous_error is not None:
                self._show_scan_error(previous_error)
        else:
            self._rebuild_model_table(preferred_id=self._selected_model_id)
            self._rebuild_blob_table(preferred_name=self._selected_blob_name)
            self._clear_model_detail()
            self._clear_blob_detail()
            if previous_error is not None:
                self._show_scan_error(previous_error)
        self._refresh_action_note_language_texts()

    # -------------------------------------------------------------- models
    def _visible_models(self) -> list[OllamaModel]:
        query = self.search.text().strip().lower()
        status = str(self.status_filter.currentData() or "all")
        visible: list[OllamaModel] = []
        for model in self._models:
            if status != "all" and model.status_key != status:
                continue
            if query:
                pieces = [
                    model.name, model.tag, model.registry, model.namespace,
                    model.model_id, model.manifest_relative, model.source,
                    model.status_label, *model.warnings,
                ]
                for layer in model.layers:
                    pieces.extend((
                        layer.digest, layer.file_name, layer.media_type,
                        layer.role_label,
                    ))
                if query not in " ".join(pieces).lower():
                    continue
            visible.append(model)
        return visible

    def _on_model_search_changed(self, *_args) -> None:
        self._rebuild_model_table()

    def _on_model_filter_changed(self, *_args) -> None:
        self._rebuild_model_table()

    def _reset_model_filters(self) -> None:
        widgets = (self.search, self.status_filter)
        for widget in widgets:
            widget.blockSignals(True)
        self.search.clear()
        self.status_filter.setCurrentIndex(0)
        for widget in widgets:
            widget.blockSignals(False)
        self._rebuild_model_table(preferred_id=self._selected_model_id)

    def _rebuild_model_table(
        self, *_args, preferred_id: str | None = None
    ) -> None:
        if preferred_id is None:
            preferred_id = self._selected_model_id
        visible = self._visible_models()
        table = self.table
        header = table.horizontalHeader()
        sort_column = header.sortIndicatorSection()
        sort_order = header.sortIndicatorOrder()
        table.blockSignals(True)
        try:
            table.setSortingEnabled(False)
            table.setRowCount(0)
            table.setRowCount(len(visible))
            for row, model in enumerate(visible):
                self._fill_model_row(row, model)
            table.setSortingEnabled(True)
            if sort_column >= 0:
                table.sortItems(sort_column, sort_order)
        finally:
            table.blockSignals(False)

        if self._snapshot is None:
            empty_text = "正在读取 Ollama 缓存…"
        elif not self._snapshot.exists:
            empty_text = "Ollama 模型缓存目录尚不存在"
        elif not self._models:
            empty_text = "尚未缓存任何 Ollama 模型"
        else:
            empty_text = "没有匹配的 Ollama 模型"
        self.table_empty.setText(empty_text)
        self.table_empty.set_shown(not visible and self._snapshot is not None)

        visible_ids = {model.model_id for model in visible}
        target = preferred_id if preferred_id in visible_ids else None
        if target is None and visible:
            target = visible[0].model_id
        if target is not None:
            self._select_model_id(target)
        else:
            self._selected_model_id = None
            table.clearSelection()
            self._clear_model_detail()

        self._update_model_summary()

    def _fill_model_row(self, row: int, model: OllamaModel) -> None:
        name_item = make_item(
            model.name,
            sort_value=model.name.lower(),
            align=ALIGN_LEFT,
            tooltip=f"{model.model_id}\n{self._short_manifest_tooltip(model)}",
        )
        font = name_item.font()
        font.setBold(True)
        name_item.setFont(font)
        name_item.setData(Qt.ItemDataRole.UserRole, model.model_id)

        tag_item = make_item(
            model.tag,
            sort_value=model.tag.lower(),
            align=ALIGN_CENTER,
            tooltip=model.model_id,
        )
        tag_item.setFont(theme.mono_font(11))

        source_item = make_item(
            model.source,
            sort_value=model.source.lower(),
            align=ALIGN_LEFT,
            color=theme.TEXT_SECONDARY,
            tooltip=model.source,
        )
        source_item.setFont(theme.mono_font(11))

        size_item = make_item(
            format_bytes(model.disk_bytes),
            sort_value=model.disk_bytes,
            align=ALIGN_RIGHT,
            color=theme.TEXT_SECONDARY,
            tooltip=translate("{0} 字节").format(f"{model.disk_bytes:,}"),
        )
        size_item.setFont(theme.mono_font(11))

        layers_item = make_item(
            f"{model.present_layers}/{model.layer_count}",
            sort_value=model.present_layers,
            align=ALIGN_RIGHT,
            color=theme.TEXT_SECONDARY,
            tooltip=translate("已存在 {0} / {1} 个分片").format(
                model.present_layers, model.layer_count
            ),
        )
        layers_item.setFont(theme.mono_font(11))

        status_display = translate(model.status_label)
        status_item = make_item(
            status_display,
            sort_value=model.status_key,
            align=ALIGN_CENTER,
            tooltip=_model_tooltip(model),
        )

        modified_text = format_timestamp(model.last_modified)
        modified_item = make_item(
            modified_text,
            sort_value=model.last_modified,
            align=ALIGN_LEFT,
            color=theme.TEXT_SECONDARY,
            tooltip=translate("最近修改：{0}").format(modified_text),
        )
        modified_item.setFont(theme.mono_font(11))

        table = self.table
        for column, item in enumerate((
            name_item, tag_item, source_item, size_item,
            layers_item, status_item, modified_item,
        )):
            table.setItem(row, column, item)

    def _short_manifest_tooltip(self, model: OllamaModel) -> str:
        return model.manifest_relative

    def _select_model_id(self, model_id: str) -> None:
        for row in range(self.table.rowCount()):
            cell = self.table.item(row, 0)
            if (
                cell is not None
                and cell.data(Qt.ItemDataRole.UserRole) == model_id
            ):
                self.table.selectRow(row)
                return

    def _selected_model(self) -> OllamaModel | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        cell = self.table.item(row, 0)
        if cell is None:
            return None
        token = cell.data(Qt.ItemDataRole.UserRole)
        if not isinstance(token, str):
            return None
        return next(
            (model for model in self._models if model.model_id == token),
            None,
        )

    def _on_model_selection_changed(self) -> None:
        model = self._selected_model()
        if model is None:
            self._selected_model_id = None
            self._clear_model_detail()
            return
        self._render_model_detail(model)

    def _update_delete_buttons(self) -> None:
        has_model = self._selected_model() is not None
        self.delete_model_btn.setEnabled(
            not self._deleting
            and not self._scan_in_flight
            and has_model
        )
        busy = self._deleting or self._scan_in_flight
        self.refresh_btn.setEnabled(not busy)
        self.blob_refresh_btn.setEnabled(not busy)

    def _update_model_summary(self) -> None:
        if not self._base_summary:
            return
        visible = self.table.rowCount()
        if visible == len(self._models):
            self.list_note.setText(self._base_summary)
        else:
            self.list_note.setText(
                translate("当前显示 {0} 个 · {1}").format(
                    visible, self._base_summary
                )
            )

    # --------------------------------------------------------- model detail
    def _clear_model_detail(self) -> None:
        self.detail_title.setText("选择一个模型")
        self.detail_subtitle.setText("从左侧列表选择模型查看详情")
        self.identity_avatar.setText("O")
        self.identity_avatar.setStyleSheet(_avatar_style("slate"))
        self.detail_badges.setText("")
        for key, widget in self.meta_labels.items():
            if isinstance(widget, QLabel):
                widget.setText("—")
                widget.setToolTip("")
        self.path_box.clear()
        self.path_box.setToolTip("")
        self.path_copy_btn.setEnabled(False)
        self.folder_btn.setEnabled(False)
        self.copy_model_btn.setEnabled(False)
        self.layers_table.blockSignals(True)
        self.layers_table.setRowCount(0)
        self.layers_table.blockSignals(False)
        self.layers_table.hide()
        self.layers_count.setText("0")
        self.detail_warnings.setText("")
        self.detail_warnings.hide()
        self._selected_model_id = None
        self._update_delete_buttons()

    def _render_model_detail(self, model: OllamaModel) -> None:
        self._selected_model_id = model.model_id
        self.detail_title.setText(model.display_name)
        self.detail_subtitle.setText(
            translate("来源：{0} · 清单：{1}").format(
                model.source, model.manifest_relative
            )
        )
        self.identity_avatar.setText((model.name[:1] or "O").upper())
        self.identity_avatar.setStyleSheet(_avatar_style("violet"))
        status_display = translate(model.status_label)
        self.detail_badges.setText(" ".join((
            _badge(status_display, _model_status_color(model)),
            _badge(
                translate("{0} 个分片").format(model.layer_count),
                theme.source_color("SLATE"),
            ),
        )))
        values = {
            "状态": status_display,
            "占用空间": format_bytes(model.disk_bytes),
            "分片": f"{model.present_layers} / {model.layer_count}",
            "最近修改": format_timestamp(model.last_modified),
        }
        for key, text in values.items():
            widget = self.meta_labels.get(key)
            if widget is not None:
                _set_text(widget, text)
        self.meta_labels["状态"].setToolTip(_model_tooltip(model))

        path_text = str(model.manifest_path)
        self.path_box.setText(path_text)
        self.path_box.setToolTip(path_text)
        self.path_box.setCursorPosition(0)
        self.path_copy_btn.setEnabled(True)
        self.folder_btn.setEnabled(model.manifest_path.parent.is_dir())
        self.copy_model_btn.setEnabled(True)

        table = self.layers_table
        table.blockSignals(True)
        try:
            table.setRowCount(0)
            table.setRowCount(len(model.layers))
            for row, layer in enumerate(model.layers):
                role_display = translate(layer.role_label)
                role_item = make_item(
                    role_display,
                    sort_value=layer.role_label,
                    align=ALIGN_LEFT,
                    tooltip=layer.media_type or role_display,
                )
                digest_item = make_item(
                    layer.short_digest,
                    sort_value=layer.digest.lower(),
                    align=ALIGN_LEFT,
                    color=theme.TEXT_SECONDARY,
                    tooltip=layer.digest,
                )
                digest_item.setFont(theme.mono_font(11))
                size_item = make_item(
                    format_bytes(layer.display_size),
                    sort_value=layer.display_size,
                    align=ALIGN_RIGHT,
                    color=theme.TEXT_SECONDARY,
                    tooltip=_layer_size_tooltip(layer),
                )
                size_item.setFont(theme.mono_font(11))
                status_display = translate(layer.status_label)
                status_item = make_item(
                    status_display,
                    sort_value=layer.status_key,
                    align=ALIGN_CENTER,
                    tooltip=status_display,
                )
                table.setItem(row, 0, role_item)
                table.setItem(row, 1, digest_item)
                table.setItem(row, 2, size_item)
                table.setItem(row, 3, status_item)
        finally:
            table.blockSignals(False)
        table.clearSelection()
        self.layers_count.setText(str(len(model.layers)))
        if model.warnings:
            warning_text = join_clauses(
                [translate(warning) for warning in model.warnings]
            )
            self._set_note_style(self.detail_warnings, "AMBER")
            self.detail_warnings.setText(warning_text)
            self.detail_warnings.setToolTip(warning_text)
            self.detail_warnings.show()
        else:
            self.detail_warnings.setText("")
            self.detail_warnings.hide()
        self._resize_layers_table()
        self._update_delete_buttons()

    def _resize_layers_table(self) -> None:
        rows = self.layers_table.rowCount()
        if rows <= 0:
            self.layers_table.hide()
            return
        header_height = self.layers_table.horizontalHeader().sizeHint().height()
        height = header_height + rows * 32 + 4
        self.layers_table.setFixedHeight(min(max(height, 70), 280))
        self.layers_table.show()

    # -------------------------------------------------------------- actions
    def _copy_cache_dir(self) -> None:
        QApplication.clipboard().setText(str(self._cache_dir))

    def _open_cache_dir(self) -> None:
        folder = self._cache_dir
        if not folder.is_dir():
            folder = folder.parent
        if folder.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _copy_model_id(self) -> None:
        model = self._selected_model()
        if model is not None:
            QApplication.clipboard().setText(model.model_id)

    def _copy_manifest_path(self) -> None:
        model = self._selected_model()
        if model is not None:
            QApplication.clipboard().setText(str(model.manifest_path))

    def _open_manifest_folder(self) -> None:
        model = self._selected_model()
        if model is not None and model.manifest_path.parent.is_dir():
            QDesktopServices.openUrl(
                QUrl.fromLocalFile(str(model.manifest_path.parent))
            )

    def _show_model_context_menu(self, position) -> None:
        row = self.table.rowAt(position.y())
        if row >= 0:
            self.table.selectRow(row)
        model = self._selected_model()
        if model is None:
            return
        menu = QMenu(self)
        copy_id = menu.addAction("复制模型 ID")
        copy_id.triggered.connect(self._copy_model_id)
        copy_path = menu.addAction("复制模型清单路径")
        copy_path.triggered.connect(self._copy_manifest_path)
        open_manifest = menu.addAction("打开模型清单所在目录")
        open_manifest.setEnabled(model.manifest_path.parent.is_dir())
        open_manifest.triggered.connect(self._open_manifest_folder)
        menu.addSeparator()
        open_dir = menu.addAction("打开模型目录")
        open_dir.setEnabled(self._cache_dir.is_dir())
        open_dir.triggered.connect(self._open_cache_dir)
        menu.addSeparator()
        delete_model = menu.addAction("删除模型…")
        delete_model.setEnabled(
            not self._deleting and not self._scan_in_flight
        )
        delete_model.triggered.connect(self._confirm_delete_model)
        menu.exec(self.table.viewport().mapToGlobal(position))

    def _apply_action_note(self, text: str, *, error: bool = False) -> None:
        self.action_note.setText(text)
        self.action_note.setToolTip(text)
        self._set_note_style(self.action_note, "RED" if error else "GREEN")
        self.action_note.show()

    def _set_action_note_state(
        self, renderer: Callable[[], str], *, error: bool = False
    ) -> None:
        self._action_note_renderer = renderer
        self._action_note_error = bool(error)
        self._apply_action_note(renderer(), error=error)

    def _refresh_action_note_language_texts(self) -> None:
        renderer = getattr(self, "_action_note_renderer", None)
        if renderer is None or getattr(self, "action_note", None) is None:
            return
        if self.action_note.isHidden():
            return
        self._apply_action_note(
            renderer(), error=getattr(self, "_action_note_error", False)
        )

    # ------------------------------------------------------------- deleting
    def _confirm_delete_model(self) -> None:
        model = self._selected_model()
        if (
            model is None or self._deleting or self._scan_in_flight
        ):
            return
        message = translate(
            "确定删除这个本地 Ollama 模型吗？\n\n"
            "{0}\n"
            "将移除模型清单及其独占 Blob，最多释放约 {1}。\n"
            "仍被其他模型引用的共享 Blob 会保留。\n\n此操作不可恢复。"
        ).format(model.model_id, format_bytes(model.disk_bytes))
        answer = QMessageBox.question(
            self,
            translate("删除 Ollama 模型"),
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._start_delete_model(model.model_id)

    def _start_delete_model(self, model_id: str) -> None:
        if self._deleting or self._scan_in_flight:
            return
        self._deleting = True
        self._delete_request_id += 1
        request_id = self._delete_request_id
        self._action_note_renderer = None
        self.action_note.hide()
        self._update_delete_buttons()
        task = _OllamaDeleteTask(request_id, model_id, self._cache_dir)
        task.signals.done.connect(self._on_delete_done)
        self._delete_tasks[request_id] = task
        QThreadPool.globalInstance().start(task)

    @Slot(int, object)
    def _on_delete_done(self, request_id: int, payload: object) -> None:
        self._delete_tasks.pop(request_id, None)
        if request_id != self._delete_request_id:
            return
        self._deleting = False
        if isinstance(payload, _TaskError):
            message = payload.message
            renderer = lambda m=message: translate("删除失败：{0}").format(
                translate(m)
            )
            self._set_action_note_state(renderer, error=True)
            self._update_delete_buttons()
            self._scan_pending = False
            self.refresh_cache(manual=False)
            return
        if isinstance(payload, OllamaDeleteOutcome):
            outcome = payload

            def renderer(o: OllamaDeleteOutcome = outcome) -> str:
                freed_text = format_bytes(o.freed_bytes)
                if o.removed_partials:
                    return translate(
                        "已删除模型 {0}，移除 {1} 个 Blob 和 "
                        "{2} 个未完成下载，释放 {3}"
                    ).format(
                        o.model_id,
                        o.removed_blobs,
                        o.removed_partials,
                        freed_text,
                    )
                return translate(
                    "已删除模型 {0}，移除 {1} 个 Blob，释放 {2}"
                ).format(o.model_id, o.removed_blobs, freed_text)

            self._set_action_note_state(renderer, error=False)
        else:
            self._set_action_note_state(
                lambda: translate("删除完成，但返回了未知结果"),
                error=True,
            )
            self._update_delete_buttons()
            return
        self._update_delete_buttons()
        self._scan_pending = False
        self.refresh_cache(manual=False)

    # --------------------------------------------------------------- blobs
    def _visible_blobs(self) -> list[OllamaBlob]:
        query = self.blob_search.text().strip().lower()
        status = str(self.blob_filter.currentData() or "all")
        visible: list[OllamaBlob] = []
        for blob in self._blobs:
            if status != "all" and blob.status_key != status:
                continue
            if query:
                pieces = [
                    blob.digest, blob.file_name, blob.status_label,
                    *blob.referenced_by,
                ]
                if query not in " ".join(pieces).lower():
                    continue
            visible.append(blob)
        return visible

    def _on_blob_search_changed(self, *_args) -> None:
        self._rebuild_blob_table()

    def _on_blob_filter_changed(self, *_args) -> None:
        self._rebuild_blob_table()

    def _reset_blob_filters(self) -> None:
        widgets = (self.blob_search, self.blob_filter)
        for widget in widgets:
            widget.blockSignals(True)
        self.blob_search.clear()
        self.blob_filter.setCurrentIndex(0)
        for widget in widgets:
            widget.blockSignals(False)
        self._rebuild_blob_table(preferred_name=self._selected_blob_name)

    def _rebuild_blob_table(
        self, *_args, preferred_name: str | None = None
    ) -> None:
        if preferred_name is None:
            preferred_name = self._selected_blob_name
        visible = self._visible_blobs()
        table = self.blob_table
        header = table.horizontalHeader()
        sort_column = header.sortIndicatorSection()
        sort_order = header.sortIndicatorOrder()
        table.blockSignals(True)
        try:
            table.setSortingEnabled(False)
            table.setRowCount(0)
            table.setRowCount(len(visible))
            for row, blob in enumerate(visible):
                self._fill_blob_row(row, blob)
            table.setSortingEnabled(True)
            if sort_column >= 0:
                table.sortItems(sort_column, sort_order)
        finally:
            table.blockSignals(False)

        if self._snapshot is None:
            empty_text = "正在读取 Ollama Blob 分片…"
        elif not self._snapshot.exists:
            empty_text = "Ollama 模型缓存目录尚不存在"
        elif not self._blobs:
            empty_text = "尚未发现任何 Blob 分片"
        else:
            empty_text = "没有匹配的 Blob 分片"
        self.blob_empty.setText(empty_text)
        self.blob_empty.set_shown(not visible and self._snapshot is not None)

        visible_names = {blob.file_name for blob in visible}
        target = preferred_name if preferred_name in visible_names else None
        if target is None and visible:
            target = visible[0].file_name
        if target is not None:
            self._select_blob_name(target)
        else:
            self._selected_blob_name = None
            table.clearSelection()
            self._clear_blob_detail()

        self._update_blob_summary()

    def _fill_blob_row(self, row: int, blob: OllamaBlob) -> None:
        name_item = make_item(
            blob.short_digest,
            sort_value=blob.file_name.lower(),
            align=ALIGN_LEFT,
            tooltip=f"{blob.file_name}\n{blob.path}",
        )
        name_item.setFont(theme.mono_font(11))
        name_item.setData(Qt.ItemDataRole.UserRole, blob.file_name)

        status_display = translate(blob.status_label)
        status_item = make_item(
            status_display,
            sort_value=blob.status_key,
            align=ALIGN_CENTER,
            tooltip=status_display,
        )

        refs = blob.referenced_by
        ref_count_item = make_item(
            str(len(refs)),
            sort_value=len(refs),
            align=ALIGN_RIGHT,
            color=theme.TEXT_SECONDARY,
            tooltip="\n".join(refs) if refs else translate("未被任何模型引用"),
        )
        ref_count_item.setFont(theme.mono_font(11))

        size_item = make_item(
            format_bytes(blob.size_bytes),
            sort_value=blob.size_bytes,
            align=ALIGN_RIGHT,
            color=theme.TEXT_SECONDARY,
            tooltip=translate("{0} 字节").format(f"{blob.size_bytes:,}"),
        )
        size_item.setFont(theme.mono_font(11))

        modified_text = format_timestamp(blob.last_modified)
        modified_item = make_item(
            modified_text,
            sort_value=blob.last_modified or 0.0,
            align=ALIGN_LEFT,
            color=theme.TEXT_SECONDARY,
            tooltip=(
                translate("最近修改：{0}").format(modified_text)
                if blob.last_modified is not None else "—"
            ),
        )
        modified_item.setFont(theme.mono_font(11))

        table = self.blob_table
        for column, item in enumerate((
            name_item, status_item, ref_count_item, size_item, modified_item
        )):
            table.setItem(row, column, item)

    def _select_blob_name(self, file_name: str) -> None:
        for row in range(self.blob_table.rowCount()):
            cell = self.blob_table.item(row, 0)
            if (
                cell is not None
                and cell.data(Qt.ItemDataRole.UserRole) == file_name
            ):
                self.blob_table.selectRow(row)
                return

    def _selected_blob(self) -> OllamaBlob | None:
        row = self.blob_table.currentRow()
        if row < 0:
            return None
        cell = self.blob_table.item(row, 0)
        if cell is None:
            return None
        token = cell.data(Qt.ItemDataRole.UserRole)
        if not isinstance(token, str):
            return None
        return next(
            (blob for blob in self._blobs if blob.file_name == token),
            None,
        )

    def _on_blob_selection_changed(self) -> None:
        blob = self._selected_blob()
        if blob is None:
            self._selected_blob_name = None
            self._clear_blob_detail()
            return
        self._render_blob_detail(blob)

    def _update_blob_summary(self) -> None:
        if not self._blob_base_summary:
            return
        visible = self.blob_table.rowCount()
        if visible == len(self._blobs):
            self.blob_list_note.setText(self._blob_base_summary)
        else:
            self.blob_list_note.setText(
                translate("当前显示 {0} 个 · {1}").format(
                    visible, self._blob_base_summary
                )
            )

    # ---------------------------------------------------------- blob detail
    def _clear_blob_detail(self) -> None:
        self.blob_detail_title.setText("选择一个 Blob 分片")
        self.blob_detail_subtitle.setText("从左侧列表选择分片查看详情")
        self.blob_identity_avatar.setText("B")
        self.blob_identity_avatar.setStyleSheet(_avatar_style("slate"))
        self.blob_detail_badges.setText("")
        for widget in self.blob_meta_labels.values():
            if isinstance(widget, QLabel):
                widget.setText("—")
                widget.setToolTip("")
        self.blob_path_box.clear()
        self.blob_path_box.setToolTip("")
        self.blob_path_copy_btn.setEnabled(False)
        self.blob_folder_btn.setEnabled(False)
        self.blob_refs_count.setText("0")
        self.blob_refs_label.setText("—")
        self.blob_refs_label.setToolTip("")
        self._selected_blob_name = None

    def _render_blob_detail(self, blob: OllamaBlob) -> None:
        self._selected_blob_name = blob.file_name
        self.blob_detail_title.setText(blob.digest)
        self.blob_detail_subtitle.setText(
            translate("文件：{0}").format(blob.file_name)
        )
        self.blob_identity_avatar.setText("B")
        self.blob_identity_avatar.setStyleSheet(
            _avatar_style(_blob_avatar_tone(blob))
        )
        status_display = translate(blob.status_label)
        self.blob_detail_badges.setText(" ".join((
            _badge(status_display, _blob_status_color(blob)),
            _badge(
                translate("{0} 个模型引用").format(len(blob.referenced_by)),
                theme.source_color("SLATE"),
            ),
        )))
        values = {
            "状态": status_display,
            "大小": format_bytes(blob.size_bytes),
            "引用模型数": str(len(blob.referenced_by)),
            "最近修改": format_timestamp(blob.last_modified),
        }
        for key, text in values.items():
            widget = self.blob_meta_labels.get(key)
            if widget is not None:
                _set_text(widget, text)

        path_text = str(blob.path)
        self.blob_path_box.setText(path_text)
        self.blob_path_box.setToolTip(path_text)
        self.blob_path_box.setCursorPosition(0)
        self.blob_path_copy_btn.setEnabled(True)
        self.blob_folder_btn.setEnabled(blob.path.parent.is_dir())
        refs = list(blob.referenced_by)
        refs_text = "\n".join(refs) if refs else translate("未被任何模型引用")
        self.blob_refs_label.setText(refs_text)
        self.blob_refs_label.setToolTip(refs_text)
        self.blob_refs_count.setText(str(len(refs)))

    def _copy_blob_digest(self) -> None:
        blob = self._selected_blob()
        if blob is not None:
            QApplication.clipboard().setText(blob.digest)

    def _copy_blob_path(self) -> None:
        blob = self._selected_blob()
        if blob is not None:
            QApplication.clipboard().setText(str(blob.path))

    def _open_blob_folder(self) -> None:
        blob = self._selected_blob()
        if blob is not None and blob.path.parent.is_dir():
            QDesktopServices.openUrl(
                QUrl.fromLocalFile(str(blob.path.parent))
            )

    def _show_blob_context_menu(self, position) -> None:
        row = self.blob_table.rowAt(position.y())
        if row >= 0:
            self.blob_table.selectRow(row)
        blob = self._selected_blob()
        if blob is None:
            return
        menu = QMenu(self)
        copy_digest = menu.addAction("复制分片摘要")
        copy_digest.triggered.connect(self._copy_blob_digest)
        copy_path = menu.addAction("复制分片路径")
        copy_path.triggered.connect(self._copy_blob_path)
        open_folder = menu.addAction("打开分片所在目录")
        open_folder.setEnabled(blob.path.parent.is_dir())
        open_folder.triggered.connect(self._open_blob_folder)
        menu.exec(self.blob_table.viewport().mapToGlobal(position))

    def shutdown(self) -> None:
        """Best-effort cleanup hook used when the app closes."""
        self._scan_pending = False


if __name__ == "__main__":
    import sys

    app = QApplication(sys.argv)
    widget = OllamaCacheMonitorWidget()
    widget.resize(1200, 760)
    widget.show()
    sys.exit(app.exec())
