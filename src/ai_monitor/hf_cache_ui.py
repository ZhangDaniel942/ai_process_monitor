"""HuggingFace Cache tab: inspect/delete local cache, search and download repos."""

from __future__ import annotations

import html
import threading
from dataclasses import dataclass
from typing import Callable
from pathlib import Path

from PySide6.QtCore import (
    QObject, QRunnable, QSettings, QThreadPool, QTimer, QUrl, Qt, Signal, Slot,
)
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QFrame, QGridLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMenu, QMessageBox, QProgressBar,
    QPushButton, QScrollArea, QSplitter, QStyle, QTableWidget, QTabWidget,
    QVBoxLayout, QWidget,
)

from .hf_cache_monitor import (
    CachedDatasetEntry, CachedFile, CachedRepo, CachedRevision,
    DatasetsCacheSnapshot, DeleteOutcome, DownloadCancelled,
    DownloadProgress, DownloadResult, HFCacheSnapshot, OnlineRepo,
    delete_cached_dataset_entry, delete_cached_dataset_file,
    delete_cached_file, delete_cached_repo, delete_incomplete_cache,
    describe_hf_error, download_hf_repo, format_bytes, format_timestamp,
    hf_cache_dir, hf_datasets_cache_dir, hf_repo_url, repo_matches_task,
    repo_tag_summary, scan_hf_cache, search_hf_online, split_card_size,
)
from . import platform_support, theme
from .i18n import (
    join_clauses, key_value, parenthetical, translate,
)
from .menubar import create_settings
from .widgets import (
    ALIGN_CENTER, ALIGN_LEFT, ALIGN_RIGHT, EmptyOverlay, MetricCard,
    PillDelegate, SortableTableItem, StyledComboBox, configure_splitter,
    make_item, search_icon,
)

ONLINE_QUERY_KEY = "hf_cache/online_query"
ONLINE_KIND_KEY = "hf_cache/online_kind"
ONLINE_TASK_KEY = "hf_cache/online_task"
DOWNLOAD_REVISION_KEY = "hf_cache/download_revision"
DOWNLOAD_PATTERNS_KEY = "hf_cache/download_patterns"
ONLINE_PAGE_SIZE = 20
# Upper bound fetched per repo kind (models / datasets) for local paging.
ONLINE_FETCH_LIMIT = 60
KIND_OPTIONS = (("全部", "all"), ("模型", "model"), ("数据集", "dataset"))
TASK_FILTER_OPTIONS = (
    ("全部任务", ""),
    ("文本生成", "text-generation"),
    ("文本分类", "text-classification"),
    ("Token 分类", "token-classification"),
    ("问答", "question-answering"),
    ("摘要", "summarization"),
    ("翻译", "translation"),
    ("文本到文本生成", "text2text-generation"),
    ("特征提取", "feature-extraction"),
    ("句向量", "sentence-similarity"),
    ("完形填空", "fill-mask"),
    ("对话", "conversational"),
    ("零样本分类", "zero-shot-classification"),
    ("语音识别", "automatic-speech-recognition"),
    ("语音合成", "text-to-speech"),
    ("音频分类", "audio-classification"),
    ("文生图", "text-to-image"),
    ("图像描述", "image-to-text"),
    ("图像分类", "image-classification"),
    ("图像分割", "image-segmentation"),
    ("目标检测", "object-detection"),
    ("深度估计", "depth-estimation"),
    ("视频分类", "video-classification"),
    ("视觉问答", "visual-question-answering"),
    ("文档问答", "document-question-answering"),
    ("表格分类", "tabular-classification"),
    ("强化学习", "reinforcement-learning"),
    ("机器人", "robotics"),
    ("时间序列预测", "time-series-forecasting"),
)
TASK_LABELS = dict((tag, label) for label, tag in TASK_FILTER_OPTIONS)
TYPE_FILTER_OPTIONS = (
    ("全部类型", "all"),
    ("模型", "model"),
    ("数据集", "dataset"),
    ("Space", "space"),
)
REPO_TYPE_TONES = {
    "model": "blue",
    "dataset": "violet",
    "space": "teal",
}
AVATAR_STYLE = (
    "background: {bg}; color: {fg}; border: 1px solid {border};"
    "border-radius: 11px; font-size: 16px; font-weight: 700;"
)


def _type_colors(repo_type: str) -> tuple[str, str, str]:
    return theme.tone(REPO_TYPE_TONES.get(repo_type, "slate"))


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

CACHE_HELP = "仅读取本机 HuggingFace 缓存；删除操作需要明确确认，不会修改线上仓库。"
ONLINE_HELP = (
    "搜索 HuggingFace 公共模型与数据集（按下载量排序），可按类型与任务标签筛选并翻页；"
    "下载会写入本地 HuggingFace Hub 缓存，已存在的文件会自动复用。"
)
DATASETS_HELP = (
    "查看 HuggingFace datasets 库在本地生成的 Arrow 缓存（默认位于 "
    "~/.cache/huggingface/datasets）；删除前会明确确认，且不会修改线上数据集。\n"
    "datasets 库缓存由 datasets 加载数据集时自动生成；删除后需要重新加载或生成，"
    "且不可恢复。"
)


def _badge(text: str, fg: str = "") -> str:
    # Canonical light-theme colours; the display hook maps them per theme.
    fg = fg or theme.source_color("SLATE")
    return (
        f"<span style='color:{fg};background:#F8FAFC;border:1px solid #E2E8F0;"
        "border-radius:9px;padding:2px 8px;font-size:11px;font-weight:600;'>"
        f"{html.escape(text)}</span>"
    )


def _type_badge(text: str, repo_type: str) -> str:
    tone = REPO_TYPE_TONES.get(repo_type, "slate")
    fg, bg, border = (theme.source_tone(tone, slot) for slot in range(3))
    return (
        f"<span style='color:{fg};background:{bg};border:1px solid {border};"
        "border-radius:9px;padding:2px 8px;font-size:11px;font-weight:600;'>"
        f"{html.escape(text)}</span>"
    )


def _avatar_style(repo_type: str) -> str:
    fg, bg, border = _type_colors(repo_type)
    return AVATAR_STYLE.format(bg=bg, fg=fg, border=border)


def _set_text(widget: QWidget, text: str) -> None:
    widget.setText(text)
    widget.setToolTip(text)


def _refs_display(revision: CachedRevision) -> str:
    return ", ".join(revision.refs) if revision.refs else translate("未标记分支")


def _hf_message_text(message: str) -> str:
    """Translate app-generated HF error text; arbitrary user text passes through."""
    return translate(message)


def _online_searching_text(query: str, task_filter: str) -> str:
    if query and task_filter:
        return translate("正在搜索「{0}」 · 任务 {1}…").format(query, task_filter)
    if query:
        return translate("正在搜索「{0}」…").format(query)
    if task_filter:
        return translate("正在获取下载量最高的公共仓库 · 任务 {0}…").format(task_filter)
    return translate("正在获取下载量最高的公共仓库…")


def _online_error_text(message: str, *, unknown: bool = False) -> str:
    if unknown or not message:
        return translate("搜索失败：返回了未知数据")
    return translate("搜索失败：{0}").format(_hf_message_text(message))


def _online_results_summary(
    query: str,
    task: str,
    results: list[OnlineRepo],
    truncated: bool,
) -> str:
    models = sum(1 for repo in results if repo.repo_type == "model")
    datasets = sum(1 for repo in results if repo.repo_type == "dataset")
    prefix_parts: list[str] = []
    if query:
        prefix_parts.append(translate("关键词「{0}」").format(query))
    if task:
        prefix_parts.append(translate("任务 {0}").format(task))
    prefix = " · ".join(prefix_parts)
    if results:
        lead = (
            translate("已加载前 {0} 个结果").format(len(results))
            if truncated else translate("找到 {0} 个结果").format(len(results))
        )
        if prefix:
            return translate(
                "{0} · {1} · 模型 {2} / 数据集 {3} · 按下载量排序"
            ).format(prefix, lead, models, datasets)
        return translate(
            "{0} · 模型 {1} / 数据集 {2} · 按下载量排序"
        ).format(lead, models, datasets)
    if query and task:
        return translate(
            "没有找到同时匹配「{0}」与任务 {1} 的在线仓库。"
        ).format(query, task)
    if query:
        return translate("没有找到匹配「{0}」的在线仓库。").format(query)
    if task:
        return translate("没有找到任务为 {0} 的在线仓库。").format(task)
    return translate("没有找到在线仓库。")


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


class _CacheTableHeader(QHeaderView):
    """Interactive column header with a responsive first column.

    All columns stay in ``Interactive`` mode so every column divider can be
    dragged (``Stretch`` sections silently disable their divider and make
    neighbours absorb the resize, which feels like the handle doesn't move).
    Dragging a divider resizes the two adjacent columns together so the table
    keeps filling its viewport; the flexible column absorbs window resizes.
    """

    def __init__(self, parent: QWidget | None = None, flex_column: int = 0):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self._flex_column = flex_column
        self._drag: tuple[int, float, int, int] | None = None
        self.setSectionsClickable(True)
        self.setHighlightSections(False)
        self.setStretchLastSection(False)
        self.setMinimumSectionSize(48)
        self.setMouseTracking(True)

    def _min_section_size(self) -> int:
        return max(1, self.minimumSectionSize())

    def _boundary_at(self, x: float) -> int | None:
        """Return the column immediately left of a draggable divider."""
        grip = max(
            4,
            self.style().pixelMetric(
                QStyle.PixelMetric.PM_HeaderGripMargin, None, self
            ),
        )
        for column in range(self.count() - 1):
            if self.isSectionHidden(column) or self.isSectionHidden(column + 1):
                continue
            if (
                self.sectionResizeMode(column)
                != QHeaderView.ResizeMode.Interactive
                or self.sectionResizeMode(column + 1)
                != QHeaderView.ResizeMode.Interactive
            ):
                continue
            boundary = (
                self.sectionViewportPosition(column)
                + self.sectionSize(column)
            )
            if abs(x - boundary) <= grip:
                return column
        return None

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            column = self._boundary_at(event.position().x())
            if column is not None:
                self._drag = (
                    column,
                    event.position().x(),
                    self.sectionSize(column),
                    self.sectionSize(column + 1),
                )
                self.setCursor(Qt.CursorShape.SplitHCursor)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag is not None:
            column, start_x, left_start, right_start = self._drag
            total = left_start + right_start
            minimum = self._min_section_size()
            left = max(
                minimum,
                min(total - minimum, left_start + round(event.position().x() - start_x)),
            )
            right = total - left
            if (
                self.sectionSize(column) != left
                or self.sectionSize(column + 1) != right
            ):
                self.resizeSection(column, left)
                self.resizeSection(column + 1, right)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._drag is not None:
            self._drag = None
            self.unsetCursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._rebalance_flex_column()

    def _rebalance_flex_column(self) -> None:
        column = self._flex_column
        if column < 0 or column >= self.count():
            return
        available = self.viewport().width()
        if available <= 0:
            return
        others = sum(
            self.sectionSize(index)
            for index in range(self.count())
            if index != column
        )
        target = max(self._min_section_size(), available - others)
        if self.sectionSize(column) != target:
            self.resizeSection(column, target)


@dataclass(frozen=True)
class _TaskError:
    message: str
    cancelled: bool = False


def _delete_error_text(exc: BaseException) -> str:
    if isinstance(exc, ValueError):
        return str(exc) or "删除缓存失败"
    if isinstance(exc, PermissionError):
        return f"权限不足，无法删除缓存：{exc}"
    return describe_hf_error(exc)


# --------------------------------------------------------------------- tasks
class _HFCacheScanSignals(QObject):
    done = Signal(int, object)


class _HFCacheScanTask(QRunnable):
    """Runs ``scan_cache_dir`` off the UI thread."""

    def __init__(
        self,
        request_id: int,
        cache_dir: Path,
        datasets_dir: Path | None = None,
    ):
        super().__init__()
        self.request_id = request_id
        self.cache_dir = cache_dir
        self.datasets_dir = datasets_dir
        self.signals = _HFCacheScanSignals()

    def run(self) -> None:
        try:
            snapshot = scan_hf_cache(
                self.cache_dir, datasets_dir=self.datasets_dir
            )
        except Exception as exc:
            snapshot = _TaskError(describe_hf_error(exc))
        self.signals.done.emit(self.request_id, snapshot)


class _HFDeleteSignals(QObject):
    done = Signal(int, object)


class _HFDeleteTask(QRunnable):
    """Deletes cached repos / files / incomplete files off the UI thread."""

    def __init__(
        self,
        request_id: int,
        action: str,
        payload: tuple,
        cache_dir: Path,
        *,
        datasets_dir: Path | None = None,
    ):
        super().__init__()
        self.request_id = request_id
        self.action = action
        self.payload = payload
        self.cache_dir = cache_dir
        self.datasets_dir = datasets_dir
        self.signals = _HFDeleteSignals()

    def run(self) -> None:
        try:
            if self.action == "repo":
                repo_id, repo_type = self.payload
                outcome = delete_cached_repo(repo_id, repo_type, self.cache_dir)
            elif self.action == "file":
                repo_id, repo_type, commit_hash, relative_path = self.payload
                outcome = delete_cached_file(
                    repo_id, repo_type, commit_hash, relative_path, self.cache_dir
                )
            elif self.action == "incomplete":
                outcome = delete_incomplete_cache(self.cache_dir)
            elif self.action == "dataset_entry":
                (entry_id,) = self.payload
                outcome = delete_cached_dataset_entry(
                    entry_id, self.datasets_dir
                )
            elif self.action == "dataset_file":
                entry_id, relative_path = self.payload
                outcome = delete_cached_dataset_file(
                    entry_id, relative_path, self.datasets_dir
                )
            else:
                raise ValueError(f"未知的删除操作：{self.action}")
        except Exception as exc:
            outcome = _TaskError(_delete_error_text(exc))
        self.signals.done.emit(self.request_id, outcome)


class _HFSearchSignals(QObject):
    done = Signal(int, object)


class _HFSearchTask(QRunnable):
    """Searches HuggingFace Hub from a worker thread."""

    def __init__(
        self,
        request_id: int,
        query: str,
        kind: str,
        token: str | None,
        task: str = "",
    ):
        super().__init__()
        self.request_id = request_id
        self.query = query
        self.kind = kind
        self.token = token
        self.task = task
        self.signals = _HFSearchSignals()

    def run(self) -> None:
        try:
            results = search_hf_online(
                self.query,
                self.kind,
                task=self.task,
                limit=ONLINE_FETCH_LIMIT,
                token=self.token,
            )
        except Exception as exc:
            results = _TaskError(describe_hf_error(exc))
        self.signals.done.emit(self.request_id, results)


class _HFDownloadSignals(QObject):
    progress = Signal(int, object)
    done = Signal(int, object)


class _HFDownloadTask(QRunnable):
    """Downloads/updates a repo snapshot with progress and cancellation."""

    def __init__(
        self,
        request_id: int,
        *,
        repo_id: str,
        repo_type: str,
        cache_dir: Path,
        revision: str,
        allow_patterns: str | None,
        token: str | None,
        cancel_event: threading.Event,
    ):
        super().__init__()
        self.request_id = request_id
        self.kwargs = {
            "repo_id": repo_id,
            "repo_type": repo_type,
            "cache_dir": cache_dir,
            "revision": revision,
            "allow_patterns": allow_patterns,
            "token": token,
        }
        self.cancel_event = cancel_event
        self.signals = _HFDownloadSignals()

    def _on_progress(self, progress: DownloadProgress) -> None:
        self.signals.progress.emit(self.request_id, progress)

    def run(self) -> None:
        try:
            result = download_hf_repo(
                progress_cb=self._on_progress,
                cancel_event=self.cancel_event,
                **self.kwargs,
            )
        except DownloadCancelled:
            result = _TaskError("已取消下载", cancelled=True)
        except Exception as exc:
            if self.cancel_event.is_set():
                result = _TaskError("已取消下载", cancelled=True)
            elif isinstance(exc, ValueError):
                result = _TaskError(str(exc) or "下载失败")
            else:
                result = _TaskError(describe_hf_error(exc))
        self.signals.done.emit(self.request_id, result)


# -------------------------------------------------------------------- widget
class HFCacheMonitorWidget(QWidget):
    """HuggingFace Hub cache monitor: local cache, deletion, search & download."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        settings: QSettings | None = None,
        cache_dir: str | Path | None = None,
        datasets_dir: str | Path | None = None,
        autostart: bool = True,
    ):
        super().__init__(parent)
        self.setObjectName("hfCacheMonitor")
        self._settings = settings or create_settings()
        self._cache_dir = (
            Path(cache_dir).expanduser() if cache_dir is not None else hf_cache_dir()
        )
        if datasets_dir is not None:
            self._datasets_dir = Path(datasets_dir).expanduser()
        elif cache_dir is not None:
            self._datasets_dir = self._cache_dir.parent / "datasets"
        else:
            self._datasets_dir = hf_datasets_cache_dir()
        self._snapshot: HFCacheSnapshot | None = None
        self._repos: list[CachedRepo] = []
        self._dataset_snapshot: DatasetsCacheSnapshot | None = None
        self._dataset_entries: list[CachedDatasetEntry] = []
        self._selected_dataset_id: str | None = None
        self._dataset_base_summary = ""
        self._dataset_action_note_renderer: Callable[[], str] | None = None
        self._dataset_action_note_error = False
        self._delete_scope = "hub"
        self._selected_repo_key: tuple[str, str] | None = None
        self._selected_revision_hash: str | None = None
        self._request_id = 0
        self._scan_in_flight = False
        self._scan_pending = False
        self._scan_tasks: dict[int, _HFCacheScanTask] = {}
        self._base_summary = ""
        self._autostart = autostart
        self._deleting = False
        self._delete_request_id = 0
        self._delete_tasks: dict[int, _HFDeleteTask] = {}
        self._online_results: list[OnlineRepo] = []
        self._selected_online_key: tuple[str, str] | None = None
        self._online_request_id = 0
        self._online_searching = False
        self._online_pending = False
        self._online_tasks: dict[int, _HFSearchTask] = {}
        self._online_searched = False
        self._online_page = 0
        self._online_truncated = False
        self._online_request_meta: dict[int, tuple[str, str, str]] = {}
        self._downloading = False
        self._download_request_id = 0
        self._download_repo_id = ""
        self._download_cancel: threading.Event | None = None
        self._download_task: _HFDownloadTask | None = None
        self._download_status_renderer: Callable[[], str] | None = None
        self._download_status_token: str | None = None
        self._download_done_path: str | None = None
        self._action_note_renderer: Callable[[], str] | None = None
        self._action_note_error = False
        self._online_note_mode = "help"
        self._online_searching_meta: tuple[str, str, str] | None = None
        self._online_results_query = ""
        self._online_results_task = ""
        self._online_error_message = ""
        self._online_error_unknown = False

        self._build_ui()
        self._load_preferences()
        self._update_online_controls()
        # Initial load only while this tab is actually on screen; never scan
        # the cache directory while the tab (or window) is hidden.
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
        self.card_repos = MetricCard(
            "缓存仓库", accent="BLUE", unit="个", caption="本地已缓存仓库",
        )
        self.card_size = MetricCard(
            "占用空间", accent="VIOLET", unit="", caption="缓存目录磁盘占用",
        )
        self.card_models = MetricCard(
            "模型", accent="GREEN", unit="个", caption="已缓存的模型仓库",
        )
        self.card_datasets = MetricCard(
            "数据集", accent="AMBER", unit="个", caption="已缓存的数据集仓库",
        )
        for card in (
            self.card_repos, self.card_size, self.card_models, self.card_datasets
        ):
            card.setMinimumHeight(86)
            card.layout().setContentsMargins(16, 10, 16, 9)
            card.value.setStyleSheet("font-size: 24px;")
            cards.addWidget(card, 1)
        layout.addLayout(cards)

        self.sub_tabs = QTabWidget()
        self.sub_tabs.setObjectName("subTabs")
        self.sub_tabs.addTab(self._build_local_tab(), "本地缓存")
        self.sub_tabs.addTab(self._build_datasets_tab(), "datasets 缓存")
        self.sub_tabs.addTab(self._build_online_tab(), "在线搜索与下载")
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
        default_height: int | None = None,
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
        if default_height is not None:
            table.verticalHeader().setDefaultSectionSize(default_height)
        else:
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
                flex_column, max(header.minimumSectionSize(), 220)
            )
        for column, align in aligns.items():
            item = table.horizontalHeaderItem(column)
            if item is not None:
                item.setData(Qt.ItemDataRole.TextAlignmentRole, align)
        if pill_column is not None:
            table.setItemDelegateForColumn(
                pill_column, PillDelegate(table)
            )

    def _build_local_tab(self) -> QWidget:
        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 4, 0, 0)
        page_layout.setSpacing(0)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        # ---- left: cached repos
        left = QFrame()
        left.setObjectName("panel")
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(14, 12, 14, 12)
        left_layout.setSpacing(9)

        header = QHBoxLayout()
        header.setSpacing(8)
        title = QLabel("本地缓存仓库")
        title.setObjectName("panelTitle")
        hint = QLabel("HuggingFace Hub")
        hint.setObjectName("panelHint")
        header.addWidget(title)
        header.addSpacing(2)
        header.addWidget(hint)
        header.addStretch(1)
        self.refresh_btn = QPushButton("刷新")
        self.refresh_btn.setObjectName("primaryButton")
        self.refresh_btn.setToolTip("重新扫描本地 HuggingFace 缓存目录")
        self.refresh_btn.clicked.connect(
            lambda: self.refresh_cache(manual=True)
        )
        header.addWidget(self.refresh_btn)
        left_layout.addLayout(header)

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.search = QLineEdit()
        self.search.setObjectName("searchBox")
        self.search.setPlaceholderText("搜索仓库、类型、修订或文件…")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(
            search_icon(), QLineEdit.ActionPosition.LeadingPosition
        )
        self.search.textChanged.connect(self._on_cache_search_changed)
        controls.addWidget(self.search, 1)

        self.kind_filter = StyledComboBox()
        for label, key in TYPE_FILTER_OPTIONS:
            self.kind_filter.addItem(label, key)
        self.kind_filter.setMinimumWidth(108)
        self.kind_filter.setToolTip("按模型 / 数据集 / Space 筛选本地缓存")
        self.kind_filter.currentIndexChanged.connect(
            self._on_cache_filter_changed
        )
        controls.addWidget(self.kind_filter)

        self.reset_btn = QPushButton("清空")
        self.reset_btn.setObjectName("compactButton")
        self.reset_btn.setToolTip("清空搜索与类型筛选")
        self.reset_btn.clicked.connect(self._reset_cache_filters)
        controls.addWidget(self.reset_btn)
        left_layout.addLayout(controls)

        dir_row = QHBoxLayout()
        dir_row.setSpacing(8)
        dir_label = QLabel("缓存目录")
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
        self.dir_copy_btn.setToolTip("复制完整缓存目录路径")
        self.dir_copy_btn.clicked.connect(self._copy_cache_dir)
        dir_row.addWidget(self.dir_copy_btn)
        self.dir_open_btn = QPushButton("打开")
        self.dir_open_btn.setObjectName("compactButton")
        self.dir_open_btn.setToolTip(
            f"{platform_support.open_folder_phrase()}打开缓存目录"
        )
        self.dir_open_btn.clicked.connect(self._open_cache_dir)
        dir_row.addWidget(self.dir_open_btn)
        left_layout.addLayout(dir_row)

        self.table = QTableWidget(0, 6)
        self._configure_table(
            self.table,
            ["仓库", "类型", "大小", "文件", "修订", "最近修改"],
            {1: 70, 2: 86, 3: 56, 4: 56, 5: 138},
            {
                0: ALIGN_LEFT, 1: ALIGN_CENTER, 2: ALIGN_RIGHT,
                3: ALIGN_RIGHT, 4: ALIGN_RIGHT, 5: ALIGN_LEFT,
            },
            flex_column=0,
        )
        self.table.setSortingEnabled(True)
        self.table.horizontalHeader().setSortIndicator(
            2, Qt.SortOrder.DescendingOrder
        )
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(
            self._show_cache_context_menu
        )
        self.table.itemSelectionChanged.connect(
            self._on_cache_selection_changed
        )
        left_layout.addWidget(self.table, 1)
        self.table_empty = EmptyOverlay(
            self.table.viewport(), "正在读取 HuggingFace 缓存…"
        )

        self.incomplete_frame = QFrame()
        self.incomplete_frame.setObjectName("infoCard")
        incomplete_layout = QHBoxLayout(self.incomplete_frame)
        incomplete_layout.setContentsMargins(12, 7, 8, 7)
        incomplete_layout.setSpacing(8)
        self.incomplete_label = QLabel("")
        self.incomplete_label.setObjectName("mutedNote")
        self.incomplete_label.setWordWrap(True)
        incomplete_layout.addWidget(self.incomplete_label, 1)
        self.clean_incomplete_btn = QPushButton("清理未完成文件")
        self.clean_incomplete_btn.setObjectName("compactDangerButton")
        self.clean_incomplete_btn.setToolTip(
            "删除缓存 blobs 下以 .incomplete 结尾的未完成下载文件"
        )
        self.clean_incomplete_btn.clicked.connect(
            self._confirm_clean_incomplete
        )
        incomplete_layout.addWidget(self.clean_incomplete_btn)
        self.incomplete_frame.hide()
        left_layout.addWidget(self.incomplete_frame)

        self.list_note = QLabel("正在读取 HuggingFace 缓存…")
        self.list_note.setObjectName("mutedNote")
        self.list_note.setWordWrap(True)
        left_layout.addWidget(self.list_note)

        self.action_note = QLabel("")
        self.action_note.setObjectName("mutedNote")
        self.action_note.setWordWrap(True)
        self.action_note.hide()
        left_layout.addWidget(self.action_note)

        self.scan_note = QLabel("")
        self.scan_note.setObjectName("mutedNote")
        self.scan_note.setWordWrap(True)
        self.scan_note.hide()
        left_layout.addWidget(self.scan_note)

        # ---- right: cached repo detail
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
        detail_content.setObjectName("hfCacheDetailContent")
        detail_content.setStyleSheet(
            "QWidget#hfCacheDetailContent { background: transparent; }"
        )
        right_layout = QVBoxLayout(detail_content)
        right_layout.setContentsMargins(18, 16, 18, 16)
        right_layout.setSpacing(11)
        self.detail_scroll.setWidget(detail_content)
        self.detail_scroll.viewport().setAutoFillBackground(False)
        right_outer.addWidget(self.detail_scroll)

        identity = QHBoxLayout()
        identity.setSpacing(10)
        self.identity_avatar = QLabel("H")
        self.identity_avatar.setFixedSize(38, 38)
        self.identity_avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.identity_avatar.setStyleSheet(
            _avatar_style("unknown")
        )
        identity.addWidget(
            self.identity_avatar, 0, Qt.AlignmentFlag.AlignTop
        )

        identity_text = QVBoxLayout()
        identity_text.setSpacing(2)
        self.detail_title = QLabel("选择一个缓存仓库")
        self.detail_title.setObjectName("panelTitle")
        self.detail_title.setWordWrap(True)
        self.detail_title.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.detail_subtitle = QLabel("从左侧列表选择仓库查看详情")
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
            column: int, row: int, key: str, caption: str,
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
            0, 0, "类型", "仓库类型",
            "font-size: 15px; font-weight: 700;",
        )
        add_meta(
            1, 0, "占用空间", "占用空间",
            "font-size: 15px; font-weight: 700;",
        )
        add_meta(
            0, 1, "文件数", "文件数",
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
        path_title = QLabel("缓存路径")
        path_title.setObjectName("sectionLabel")
        path_head.addWidget(path_title)
        path_head.addStretch(1)
        self.path_copy_btn = QPushButton("复制路径")
        self.path_copy_btn.setObjectName("compactButton")
        self.path_copy_btn.setToolTip("复制完整缓存仓库路径")
        self.path_copy_btn.clicked.connect(self._copy_repo_path)
        path_head.addWidget(self.path_copy_btn)
        self.folder_btn = QPushButton("打开目录")
        self.folder_btn.setObjectName("compactButton")
        self.folder_btn.setToolTip(
            f"{platform_support.open_folder_phrase()}打开该仓库的缓存目录"
        )
        self.folder_btn.clicked.connect(self._open_repo_folder)
        path_head.addWidget(self.folder_btn)
        right_layout.addLayout(path_head)

        self.path_box = QLineEdit()
        self.path_box.setReadOnly(True)
        self.path_box.setObjectName("valueBox")
        self.path_box.setFont(theme.mono_font(11))
        self.path_box.setCursorPosition(0)
        self.path_box.setStyleSheet(_path_box_style())
        self.meta_labels["缓存路径"] = self.path_box
        right_layout.addWidget(self.path_box)

        rev_head = QHBoxLayout()
        rev_head.setSpacing(8)
        rev_title = QLabel("缓存修订")
        rev_title.setObjectName("sectionLabel")
        rev_head.addWidget(rev_title)
        self.revision_count = QLabel("0")
        self.revision_count.setStyleSheet(_count_pill_style())
        rev_head.addWidget(self.revision_count)
        rev_head.addStretch(1)
        self.revision_combo = StyledComboBox()
        self.revision_combo.setMinimumWidth(230)
        self.revision_combo.setToolTip("切换要查看的已缓存修订")
        self.revision_combo.currentIndexChanged.connect(
            self._on_revision_changed
        )
        rev_head.addWidget(self.revision_combo)
        right_layout.addLayout(rev_head)

        self.revision_info = QLabel("—")
        self.revision_info.setObjectName("mutedNote")
        self.revision_info.setWordWrap(True)
        self.revision_info.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        right_layout.addWidget(self.revision_info)

        files_head = QHBoxLayout()
        files_head.setSpacing(8)
        files_title = QLabel("文件列表")
        files_title.setObjectName("sectionLabel")
        files_head.addWidget(files_title)
        self.files_count = QLabel("0")
        self.files_count.setStyleSheet(_count_pill_style())
        files_head.addWidget(self.files_count)
        files_head.addStretch(1)
        self.delete_file_btn = QPushButton("删除所选文件")
        self.delete_file_btn.setObjectName("compactDangerButton")
        self.delete_file_btn.setToolTip(
            "删除所选修订中的单个缓存文件（不可恢复）"
        )
        self.delete_file_btn.clicked.connect(self._confirm_delete_file)
        files_head.addWidget(self.delete_file_btn)
        right_layout.addLayout(files_head)

        self.files_table = QTableWidget(0, 2)
        self._configure_table(
            self.files_table,
            ["文件", "大小"],
            {1: 92},
            {0: ALIGN_LEFT, 1: ALIGN_RIGHT},
            row_height=32,
            flex_column=0,
            pill_column=None,
        )
        self.files_table.itemSelectionChanged.connect(
            self._on_file_selection_changed
        )
        self.files_table.hide()
        right_layout.addWidget(self.files_table)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.delete_repo_btn = QPushButton("删除整个仓库")
        self.delete_repo_btn.setObjectName("dangerOutlineButton")
        self.delete_repo_btn.setToolTip(
            "删除该仓库的全部本地缓存修订（不可恢复）"
        )
        self.delete_repo_btn.clicked.connect(self._confirm_delete_repo)
        actions.addWidget(self.delete_repo_btn)
        actions.addStretch(1)
        self.copy_repo_btn = QPushButton("复制仓库 ID")
        self.copy_repo_btn.setObjectName("compactButton")
        self.copy_repo_btn.clicked.connect(self._copy_repo_id)
        actions.addWidget(self.copy_repo_btn)
        right_layout.addLayout(actions)

        self.detail_note = QLabel(
            "删除会移除该仓库在本地缓存中的修订与不再被共享的 blob 文件，"
            "且不可恢复。"
        )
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
        self._clear_cache_detail()
        return page

    def _build_datasets_tab(self) -> QWidget:
        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 4, 0, 0)
        page_layout.setSpacing(0)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        # ---- left: processed Arrow cache entries
        left = QFrame()
        left.setObjectName("panel")
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(14, 12, 14, 12)
        left_layout.setSpacing(9)

        header = QHBoxLayout()
        header.setSpacing(8)
        title = QLabel("datasets 库缓存")
        title.setObjectName("panelTitle")
        hint = QLabel("HuggingFace datasets")
        hint.setObjectName("panelHint")
        header.addWidget(title)
        header.addSpacing(2)
        header.addWidget(hint)
        header.addStretch(1)
        self.dataset_refresh_btn = QPushButton("刷新")
        self.dataset_refresh_btn.setObjectName("primaryButton")
        self.dataset_refresh_btn.setToolTip("重新扫描本地 datasets 库缓存目录")
        self.dataset_refresh_btn.clicked.connect(
            lambda: self.refresh_cache(manual=True)
        )
        header.addWidget(self.dataset_refresh_btn)
        left_layout.addLayout(header)

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.dataset_search = QLineEdit()
        self.dataset_search.setObjectName("searchBox")
        self.dataset_search.setPlaceholderText(
            "搜索数据集、构建器、配置、版本或文件…"
        )
        self.dataset_search.setClearButtonEnabled(True)
        self.dataset_search.addAction(
            search_icon(), QLineEdit.ActionPosition.LeadingPosition
        )
        self.dataset_search.textChanged.connect(
            self._on_dataset_search_changed
        )
        controls.addWidget(self.dataset_search, 1)
        left_layout.addLayout(controls)

        dir_row = QHBoxLayout()
        dir_row.setSpacing(8)
        dir_label = QLabel("缓存目录")
        dir_label.setObjectName("fieldLabel")
        dir_row.addWidget(dir_label)
        self.dataset_dir_box = QLineEdit()
        self.dataset_dir_box.setReadOnly(True)
        self.dataset_dir_box.setObjectName("valueBox")
        self.dataset_dir_box.setFont(theme.mono_font(10))
        self.dataset_dir_box.setStyleSheet(_path_box_style())
        self.dataset_dir_box.setToolTip(str(self._datasets_dir))
        self.dataset_dir_box.setText(_short_path(self._datasets_dir))
        self.dataset_dir_box.setCursorPosition(0)
        dir_row.addWidget(self.dataset_dir_box, 1)
        self.dataset_dir_copy_btn = QPushButton("复制")
        self.dataset_dir_copy_btn.setObjectName("compactButton")
        self.dataset_dir_copy_btn.setToolTip(
            "复制完整 datasets 缓存目录路径"
        )
        self.dataset_dir_copy_btn.clicked.connect(self._copy_datasets_dir)
        dir_row.addWidget(self.dataset_dir_copy_btn)
        self.dataset_dir_open_btn = QPushButton("打开")
        self.dataset_dir_open_btn.setObjectName("compactButton")
        self.dataset_dir_open_btn.setToolTip(
            f"{platform_support.open_folder_phrase()}打开 datasets 缓存目录"
        )
        self.dataset_dir_open_btn.clicked.connect(self._open_datasets_dir)
        self.dataset_dir_open_btn.setEnabled(self._datasets_dir.is_dir())
        dir_row.addWidget(self.dataset_dir_open_btn)
        left_layout.addLayout(dir_row)

        self.dataset_table = QTableWidget(0, 6)
        self._configure_table(
            self.dataset_table,
            ["数据集", "构建器", "版本", "大小", "文件", "最近修改"],
            {1: 96, 2: 74, 3: 86, 4: 56, 5: 138},
            {
                0: ALIGN_LEFT, 1: ALIGN_CENTER, 2: ALIGN_RIGHT,
                3: ALIGN_RIGHT, 4: ALIGN_RIGHT, 5: ALIGN_LEFT,
            },
            flex_column=0,
            pill_column=None,
        )
        self.dataset_table.setSortingEnabled(True)
        self.dataset_table.horizontalHeader().setSortIndicator(
            3, Qt.SortOrder.DescendingOrder
        )
        self.dataset_table.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu
        )
        self.dataset_table.customContextMenuRequested.connect(
            self._show_dataset_context_menu
        )
        self.dataset_table.itemSelectionChanged.connect(
            self._on_dataset_selection_changed
        )
        left_layout.addWidget(self.dataset_table, 1)
        self.dataset_empty = EmptyOverlay(
            self.dataset_table.viewport(), "正在读取 datasets 库缓存…"
        )

        self.dataset_list_note = QLabel("正在读取 datasets 库缓存…")
        self.dataset_list_note.setObjectName("mutedNote")
        self.dataset_list_note.setWordWrap(True)
        left_layout.addWidget(self.dataset_list_note)

        self.dataset_action_note = QLabel("")
        self.dataset_action_note.setObjectName("mutedNote")
        self.dataset_action_note.setWordWrap(True)
        self.dataset_action_note.hide()
        left_layout.addWidget(self.dataset_action_note)

        self.dataset_scan_note = QLabel("")
        self.dataset_scan_note.setObjectName("mutedNote")
        self.dataset_scan_note.setWordWrap(True)
        self.dataset_scan_note.hide()
        left_layout.addWidget(self.dataset_scan_note)

        # ---- right: dataset cache entry detail
        right = QFrame()
        right.setObjectName("panel")
        right.setMinimumWidth(380)
        right_outer = QVBoxLayout(right)
        right_outer.setContentsMargins(0, 0, 0, 0)
        right_outer.setSpacing(0)

        self.dataset_detail_scroll = QScrollArea()
        self.dataset_detail_scroll.setWidgetResizable(True)
        self.dataset_detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.dataset_detail_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.dataset_detail_scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
        )
        detail_content = QWidget()
        detail_content.setObjectName("hfDatasetsDetailContent")
        detail_content.setStyleSheet(
            "QWidget#hfDatasetsDetailContent { background: transparent; }"
        )
        right_layout = QVBoxLayout(detail_content)
        right_layout.setContentsMargins(18, 16, 18, 16)
        right_layout.setSpacing(11)
        self.dataset_detail_scroll.setWidget(detail_content)
        self.dataset_detail_scroll.viewport().setAutoFillBackground(False)
        right_outer.addWidget(self.dataset_detail_scroll)

        identity = QHBoxLayout()
        identity.setSpacing(10)
        self.dataset_identity_avatar = QLabel("D")
        self.dataset_identity_avatar.setFixedSize(38, 38)
        self.dataset_identity_avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.dataset_identity_avatar.setStyleSheet(_avatar_style("dataset"))
        identity.addWidget(
            self.dataset_identity_avatar, 0, Qt.AlignmentFlag.AlignTop
        )

        identity_text = QVBoxLayout()
        identity_text.setSpacing(2)
        self.dataset_detail_title = QLabel("选择一个 datasets 缓存项")
        self.dataset_detail_title.setObjectName("panelTitle")
        self.dataset_detail_title.setWordWrap(True)
        self.dataset_detail_title.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.dataset_detail_subtitle = QLabel(
            "从左侧列表选择缓存项查看详情"
        )
        self.dataset_detail_subtitle.setObjectName("panelHint")
        self.dataset_detail_subtitle.setWordWrap(True)
        self.dataset_detail_subtitle.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        identity_text.addWidget(self.dataset_detail_title)
        identity_text.addWidget(self.dataset_detail_subtitle)
        identity.addLayout(identity_text, 1)
        self.dataset_detail_badges = QLabel("")
        self.dataset_detail_badges.setTextFormat(Qt.TextFormat.RichText)
        identity.addWidget(
            self.dataset_detail_badges, 0, Qt.AlignmentFlag.AlignTop
        )
        right_layout.addLayout(identity)

        endpoint = QFrame()
        endpoint.setObjectName("infoCard")
        endpoint_grid = QGridLayout(endpoint)
        endpoint_grid.setContentsMargins(14, 10, 14, 11)
        endpoint_grid.setHorizontalSpacing(22)
        endpoint_grid.setVerticalSpacing(2)
        self.dataset_meta_labels: dict[str, QWidget] = {}

        def add_dataset_meta(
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
            self.dataset_meta_labels[key] = value
            return value

        add_dataset_meta(
            0, 0, "构建器", "构建器",
            f"font-size: 11px; color: {theme.TEXT_SOFT};",
        )
        add_dataset_meta(
            1, 0, "版本", "版本",
            f"font-size: 11px; color: {theme.TEXT_SOFT};",
        )
        add_dataset_meta(
            0, 1, "配置", "配置",
            f"font-size: 11px; color: {theme.TEXT_SOFT};",
        )
        add_dataset_meta(
            1, 1, "最近修改", "最近修改",
            f"font-size: 11px; color: {theme.TEXT_SOFT};",
        )
        add_dataset_meta(
            0, 2, "占用空间", "占用空间",
            "font-size: 15px; font-weight: 700;",
        )
        add_dataset_meta(
            1, 2, "文件数", "文件数",
            f"font-size: 11px; color: {theme.TEXT_SOFT};",
        )
        endpoint_grid.setColumnStretch(0, 1)
        endpoint_grid.setColumnStretch(1, 1)
        right_layout.addWidget(endpoint)

        path_head = QHBoxLayout()
        path_head.setSpacing(8)
        path_title = QLabel("缓存路径")
        path_title.setObjectName("sectionLabel")
        path_head.addWidget(path_title)
        path_head.addStretch(1)
        self.dataset_path_copy_btn = QPushButton("复制路径")
        self.dataset_path_copy_btn.setObjectName("compactButton")
        self.dataset_path_copy_btn.setToolTip("复制完整 datasets 缓存项路径")
        self.dataset_path_copy_btn.clicked.connect(self._copy_dataset_path)
        path_head.addWidget(self.dataset_path_copy_btn)
        self.dataset_folder_btn = QPushButton("打开目录")
        self.dataset_folder_btn.setObjectName("compactButton")
        self.dataset_folder_btn.setToolTip(
            f"{platform_support.open_folder_phrase()}打开该缓存项的目录"
        )
        self.dataset_folder_btn.clicked.connect(self._open_dataset_folder)
        path_head.addWidget(self.dataset_folder_btn)
        right_layout.addLayout(path_head)

        self.dataset_path_box = QLineEdit()
        self.dataset_path_box.setReadOnly(True)
        self.dataset_path_box.setObjectName("valueBox")
        self.dataset_path_box.setFont(theme.mono_font(11))
        self.dataset_path_box.setCursorPosition(0)
        self.dataset_path_box.setStyleSheet(_path_box_style())
        right_layout.addWidget(self.dataset_path_box)

        splits_head = QHBoxLayout()
        splits_head.setSpacing(8)
        splits_title = QLabel("数据分片")
        splits_title.setObjectName("sectionLabel")
        splits_head.addWidget(splits_title)
        self.dataset_splits_count = QLabel("0")
        self.dataset_splits_count.setStyleSheet(_count_pill_style())
        splits_head.addWidget(self.dataset_splits_count)
        splits_head.addStretch(1)
        right_layout.addLayout(splits_head)

        self.dataset_splits_label = QLabel("—")
        self.dataset_splits_label.setObjectName("mutedNote")
        self.dataset_splits_label.setWordWrap(True)
        self.dataset_splits_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        right_layout.addWidget(self.dataset_splits_label)

        files_head = QHBoxLayout()
        files_head.setSpacing(8)
        files_title = QLabel("文件列表")
        files_title.setObjectName("sectionLabel")
        files_head.addWidget(files_title)
        self.dataset_files_count = QLabel("0")
        self.dataset_files_count.setStyleSheet(_count_pill_style())
        files_head.addWidget(self.dataset_files_count)
        files_head.addStretch(1)
        self.dataset_delete_file_btn = QPushButton("删除所选文件")
        self.dataset_delete_file_btn.setObjectName("compactDangerButton")
        self.dataset_delete_file_btn.setToolTip(
            "删除该缓存项中的单个文件（不可恢复）"
        )
        self.dataset_delete_file_btn.clicked.connect(
            self._confirm_delete_dataset_file
        )
        files_head.addWidget(self.dataset_delete_file_btn)
        right_layout.addLayout(files_head)

        self.dataset_files_table = QTableWidget(0, 2)
        self._configure_table(
            self.dataset_files_table,
            ["文件", "大小"],
            {1: 92},
            {0: ALIGN_LEFT, 1: ALIGN_RIGHT},
            row_height=32,
            flex_column=0,
            pill_column=None,
        )
        self.dataset_files_table.itemSelectionChanged.connect(
            self._on_dataset_file_selection_changed
        )
        self.dataset_files_table.hide()
        right_layout.addWidget(self.dataset_files_table)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.dataset_delete_entry_btn = QPushButton("删除整个缓存项")
        self.dataset_delete_entry_btn.setObjectName("dangerOutlineButton")
        self.dataset_delete_entry_btn.setToolTip(
            "删除该缓存项的全部文件（不可恢复）"
        )
        self.dataset_delete_entry_btn.clicked.connect(
            self._confirm_delete_dataset_entry
        )
        actions.addWidget(self.dataset_delete_entry_btn)
        actions.addStretch(1)
        right_layout.addLayout(actions)

        self.dataset_detail_note = QLabel(DATASETS_HELP)
        self.dataset_detail_note.setObjectName("mutedNote")
        self.dataset_detail_note.setWordWrap(True)
        right_layout.addWidget(self.dataset_detail_note)
        right_layout.addStretch(1)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 0)
        splitter.setSizes([760, 420])
        configure_splitter(splitter)
        page_layout.addWidget(splitter, 1)
        self._clear_dataset_detail()
        return page

    def _build_online_tab(self) -> QWidget:
        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 4, 0, 0)
        page_layout.setSpacing(0)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        # ---- left: online search results
        left = QFrame()
        left.setObjectName("panel")
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(14, 12, 14, 12)
        left_layout.setSpacing(9)

        header = QHBoxLayout()
        header.setSpacing(8)
        title = QLabel("在线模型与数据集")
        title.setObjectName("panelTitle")
        hint = QLabel("按下载量排序")
        hint.setObjectName("panelHint")
        header.addWidget(title)
        header.addSpacing(2)
        header.addWidget(hint)
        header.addStretch(1)
        left_layout.addLayout(header)

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.online_search = QLineEdit()
        self.online_search.setObjectName("searchBox")
        self.online_search.setPlaceholderText(
            "搜索模型或数据集，例如 Qwen、llama、dataset…"
        )
        self.online_search.setClearButtonEnabled(True)
        self.online_search.addAction(
            search_icon(), QLineEdit.ActionPosition.LeadingPosition
        )
        self.online_search.returnPressed.connect(
            self._on_online_search_requested
        )
        controls.addWidget(self.online_search, 1)

        self.kind_combo = StyledComboBox()
        for label, key in KIND_OPTIONS:
            self.kind_combo.addItem(label, key)
        self.kind_combo.setMinimumWidth(92)
        self.kind_combo.setToolTip("搜索全部 / 仅模型 / 仅数据集")
        self.kind_combo.currentIndexChanged.connect(
            self._on_online_filter_changed
        )
        controls.addWidget(self.kind_combo)

        self.task_combo = StyledComboBox()
        for label, key in TASK_FILTER_OPTIONS:
            self.task_combo.addItem(label, key)
            if key:
                self.task_combo.setItemData(
                    self.task_combo.count() - 1,
                    f"任务标签：{key}",
                    Qt.ItemDataRole.ToolTipRole,
                )
        self.task_combo.setMinimumWidth(122)
        self.task_combo.setMaxVisibleItems(16)
        self.task_combo.setToolTip(
            "按 HuggingFace 任务标签筛选搜索结果（如 text-generation）"
        )
        self.task_combo.currentIndexChanged.connect(
            self._on_online_filter_changed
        )
        controls.addWidget(self.task_combo)

        self.search_btn = QPushButton("搜索")
        self.search_btn.setObjectName("primaryButton")
        self.search_btn.setToolTip("搜索 HuggingFace Hub 上的公共仓库")
        self.search_btn.clicked.connect(self._on_online_search_requested)
        controls.addWidget(self.search_btn)
        left_layout.addLayout(controls)

        self.online_note = QLabel(ONLINE_HELP)
        self.online_note.setObjectName("mutedNote")
        self.online_note.setWordWrap(True)
        left_layout.addWidget(self.online_note)

        self.online_table = QTableWidget(0, 7)
        self._configure_table(
            self.online_table,
            ["仓库", "类型", "大小", "下载量", "喜欢", "任务 / 标签", "更新时间"],
            {1: 70, 2: 112, 3: 106, 4: 76, 5: 150, 6: 138},
            {
                0: ALIGN_LEFT, 1: ALIGN_CENTER, 2: ALIGN_RIGHT,
                3: ALIGN_RIGHT, 4: ALIGN_RIGHT, 5: ALIGN_LEFT,
                6: ALIGN_LEFT,
            },
            flex_column=0,
        )
        self.online_table.setSortingEnabled(True)
        self.online_table.horizontalHeader().setSortIndicator(
            3, Qt.SortOrder.DescendingOrder
        )
        self.online_table.itemSelectionChanged.connect(
            self._on_online_selection_changed
        )
        left_layout.addWidget(self.online_table, 1)
        self.online_empty = EmptyOverlay(
            self.online_table.viewport(), "搜索以查找在线模型与数据集"
        )
        self.online_empty.set_shown(True)

        pager = QHBoxLayout()
        pager.setSpacing(8)
        self.online_page_label = QLabel("")
        self.online_page_label.setObjectName("mutedNote")
        self.online_page_label.setToolTip(
            f"每页显示 {ONLINE_PAGE_SIZE} 个结果；最多加载前 "
            f"{ONLINE_FETCH_LIMIT} 个模型与 {ONLINE_FETCH_LIMIT} 个数据集"
        )
        pager.addWidget(self.online_page_label)
        pager.addStretch(1)
        self.online_prev_btn = QPushButton("上一页")
        self.online_prev_btn.setObjectName("compactButton")
        self.online_prev_btn.setToolTip("查看上一页搜索结果")
        self.online_prev_btn.clicked.connect(self._show_prev_online_page)
        pager.addWidget(self.online_prev_btn)
        self.online_next_btn = QPushButton("下一页")
        self.online_next_btn.setObjectName("compactButton")
        self.online_next_btn.setToolTip("查看下一页搜索结果")
        self.online_next_btn.clicked.connect(self._show_next_online_page)
        pager.addWidget(self.online_next_btn)
        left_layout.addLayout(pager)
        self._update_online_pager()

        # ---- right: online repo download form
        right = QFrame()
        right.setObjectName("panel")
        right.setMinimumWidth(380)
        right_outer = QVBoxLayout(right)
        right_outer.setContentsMargins(0, 0, 0, 0)
        right_outer.setSpacing(0)

        self.online_scroll = QScrollArea()
        self.online_scroll.setWidgetResizable(True)
        self.online_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.online_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.online_scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
        )
        online_content = QWidget()
        online_content.setObjectName("hfOnlineDetailContent")
        online_content.setStyleSheet(
            "QWidget#hfOnlineDetailContent { background: transparent; }"
        )
        right_layout = QVBoxLayout(online_content)
        right_layout.setContentsMargins(18, 16, 18, 16)
        right_layout.setSpacing(11)
        self.online_scroll.setWidget(online_content)
        self.online_scroll.viewport().setAutoFillBackground(False)
        right_outer.addWidget(self.online_scroll)

        identity = QHBoxLayout()
        identity.setSpacing(10)
        self.online_avatar = QLabel("H")
        self.online_avatar.setFixedSize(38, 38)
        self.online_avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.online_avatar.setStyleSheet(_avatar_style("unknown"))
        identity.addWidget(
            self.online_avatar, 0, Qt.AlignmentFlag.AlignTop
        )
        identity_text = QVBoxLayout()
        identity_text.setSpacing(2)
        self.online_title = QLabel("选择一个在线仓库")
        self.online_title.setObjectName("panelTitle")
        self.online_title.setWordWrap(True)
        self.online_title.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.online_subtitle = QLabel("从左侧搜索结果选择仓库以下载")
        self.online_subtitle.setObjectName("panelHint")
        self.online_subtitle.setWordWrap(True)
        self.online_subtitle.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        identity_text.addWidget(self.online_title)
        identity_text.addWidget(self.online_subtitle)
        identity.addLayout(identity_text, 1)
        self.online_badges = QLabel("")
        self.online_badges.setTextFormat(Qt.TextFormat.RichText)
        identity.addWidget(
            self.online_badges, 0, Qt.AlignmentFlag.AlignTop
        )
        right_layout.addLayout(identity)

        endpoint = QFrame()
        endpoint.setObjectName("infoCard")
        endpoint_grid = QGridLayout(endpoint)
        endpoint_grid.setContentsMargins(14, 10, 14, 11)
        endpoint_grid.setHorizontalSpacing(22)
        endpoint_grid.setVerticalSpacing(2)
        self.online_meta_labels: dict[str, QWidget] = {}

        def add_online_meta(
            column: int, row: int, key: str, caption: str,
            value_style: str = "", col_span: int = 1,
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
            endpoint_grid.addWidget(cap, row * 2, column, 1, col_span)
            endpoint_grid.addWidget(
                value, row * 2 + 1, column, 1, col_span
            )
            self.online_meta_labels[key] = value
            return value

        add_online_meta(0, 0, "作者", "作者")
        add_online_meta(
            1, 0, "最近修改", "最近修改",
            f"font-size: 11px; color: {theme.TEXT_SOFT};",
        )
        add_online_meta(
            0, 1, "下载量", "下载量",
            "font-family: Menlo; font-size: 15px; font-weight: 700;",
        )
        add_online_meta(
            1, 1, "喜欢", "喜欢",
            "font-family: Menlo; font-size: 15px; font-weight: 700;",
        )
        add_online_meta(
            0, 2, "大小", "大小（Hub 仓库 / 权重估算）",
            "font-family: Menlo; font-size: 14px; font-weight: 700;",
            col_span=2,
        )
        endpoint_grid.setColumnStretch(0, 1)
        endpoint_grid.setColumnStretch(1, 1)
        right_layout.addWidget(endpoint)

        tags_title = QLabel("任务 / 标签")
        tags_title.setObjectName("sectionLabel")
        right_layout.addWidget(tags_title)
        self.online_tags = QLabel("—")
        self.online_tags.setWordWrap(True)
        self.online_tags.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.online_tags.setStyleSheet(
            f"color: {theme.TEXT_SECONDARY}; font-size: 12px;"
        )
        right_layout.addWidget(self.online_tags)

        link_head = QHBoxLayout()
        link_head.setSpacing(8)
        link_title = QLabel("原链接")
        link_title.setObjectName("sectionLabel")
        link_head.addWidget(link_title)
        link_head.addStretch(1)
        self.online_link_copy_btn = QPushButton("复制链接")
        self.online_link_copy_btn.setObjectName("compactButton")
        self.online_link_copy_btn.setToolTip("复制所选仓库的 HuggingFace 原链接")
        self.online_link_copy_btn.setEnabled(False)
        self.online_link_copy_btn.clicked.connect(self._copy_online_link)
        link_head.addWidget(self.online_link_copy_btn)
        self.online_link_open_btn = QPushButton("打开原链接")
        self.online_link_open_btn.setObjectName("compactButton")
        self.online_link_open_btn.setToolTip(
            "在浏览器中打开所选仓库的 HuggingFace 页面"
        )
        self.online_link_open_btn.setEnabled(False)
        self.online_link_open_btn.clicked.connect(self._open_online_link)
        link_head.addWidget(self.online_link_open_btn)
        right_layout.addLayout(link_head)

        self.online_link_box = QLineEdit()
        self.online_link_box.setReadOnly(True)
        self.online_link_box.setObjectName("valueBox")
        self.online_link_box.setFont(theme.mono_font(11))
        self.online_link_box.setStyleSheet(_path_box_style())
        self.online_link_box.setMinimumWidth(0)
        self.online_link_box.setPlaceholderText(
            "选择仓库后显示 HuggingFace Hub 原链接"
        )
        right_layout.addWidget(self.online_link_box)

        form_card = QFrame()
        form_card.setObjectName("infoCard")
        form_layout = QVBoxLayout(form_card)
        form_layout.setContentsMargins(14, 10, 14, 12)
        form_layout.setSpacing(8)
        download_title = QLabel("下载到本地缓存")
        download_title.setObjectName("sectionLabel")
        form_layout.addWidget(download_title)

        form_grid = QGridLayout()
        form_grid.setHorizontalSpacing(10)
        form_grid.setVerticalSpacing(7)
        form_grid.setColumnStretch(1, 1)

        rev_label = QLabel("修订版本")
        rev_label.setObjectName("fieldLabel")
        self.revision_edit = QLineEdit()
        self.revision_edit.setPlaceholderText("main（分支 / 标签 / commit）")
        self.revision_edit.setToolTip("分支、标签或 commit hash，默认 main")
        form_grid.addWidget(rev_label, 0, 0)
        form_grid.addWidget(self.revision_edit, 0, 1)

        pat_label = QLabel("文件过滤")
        pat_label.setObjectName("fieldLabel")
        self.patterns_edit = QLineEdit()
        self.patterns_edit.setPlaceholderText(
            "留空下载全部，如 *.safetensors, *.json"
        )
        self.patterns_edit.setToolTip(
            "可选 allow_patterns：用逗号或空格分隔，留空下载全部文件"
        )
        form_grid.addWidget(pat_label, 1, 0)
        form_grid.addWidget(self.patterns_edit, 1, 1)

        token_label = QLabel("访问令牌")
        token_label.setObjectName("fieldLabel")
        self.token_edit = QLineEdit()
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.token_edit.setPlaceholderText(
            "可选；默认使用 HF_TOKEN 或 hf auth login"
        )
        self.token_edit.setToolTip(
            "受限 / 私有仓库需要 Token；仅用于本次下载，不会保存"
        )
        form_grid.addWidget(token_label, 2, 0)
        form_grid.addWidget(self.token_edit, 2, 1)
        form_layout.addLayout(form_grid)

        token_hint = QLabel(
            "令牌仅保留在当前会话，不会写入设置或磁盘。"
            "留空时使用 HF_TOKEN / HUGGING_FACE_HUB_TOKEN 或 hf auth login 凭据。"
        )
        token_hint.setObjectName("mutedNote")
        token_hint.setWordWrap(True)
        form_layout.addWidget(token_hint)
        right_layout.addWidget(form_card)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.download_btn = QPushButton("下载 / 更新")
        self.download_btn.setObjectName("primaryButton")
        self.download_btn.setToolTip(
            "下载所选仓库到本地 HuggingFace 缓存；已缓存文件自动跳过"
        )
        self.download_btn.clicked.connect(self._start_download)
        actions.addWidget(self.download_btn)
        self.cancel_download_btn = QPushButton("取消下载")
        self.cancel_download_btn.setObjectName("compactButton")
        self.cancel_download_btn.setToolTip("取消正在进行的下载")
        self.cancel_download_btn.clicked.connect(self._cancel_download)
        actions.addWidget(self.cancel_download_btn)
        actions.addStretch(1)
        self.open_cache_btn = QPushButton("打开缓存目录")
        self.open_cache_btn.setObjectName("compactButton")
        self.open_cache_btn.clicked.connect(self._open_cache_dir)
        actions.addWidget(self.open_cache_btn)
        right_layout.addLayout(actions)

        progress_card = QFrame()
        progress_card.setObjectName("infoCard")
        progress_layout = QVBoxLayout(progress_card)
        progress_layout.setContentsMargins(14, 10, 14, 12)
        progress_layout.setSpacing(6)
        progress_title = QLabel("下载进度")
        progress_title.setObjectName("sectionLabel")
        progress_layout.addWidget(progress_title)
        self.download_progress = QProgressBar()
        self.download_progress.setRange(0, 100)
        self.download_progress.setValue(0)
        self.download_progress.setTextVisible(False)
        progress_layout.addWidget(self.download_progress)
        self.download_status = QLabel(
            "选择仓库并点击下载；已缓存的文件会自动跳过。"
        )
        self.download_status.setObjectName("mutedNote")
        self.download_status.setWordWrap(True)
        progress_layout.addWidget(self.download_status)
        self.download_path_label = QLabel("")
        self.download_path_label.setObjectName("mutedNote")
        self.download_path_label.setWordWrap(True)
        self.download_path_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.download_path_label.hide()
        progress_layout.addWidget(self.download_path_label)
        right_layout.addWidget(progress_card)

        self.online_detail_note = QLabel(
            "下载使用标准 HuggingFace Hub 缓存目录，不会自动使用 sudo；"
            "受限仓库需要先在网页接受许可并提供有权限的 Token。"
            if not platform_support.is_windows() else
            "下载使用标准 HuggingFace Hub 缓存目录，不会请求管理员提权；"
            "受限仓库需要先在网页接受许可并提供有权限的 Token。"
        )
        self.online_detail_note.setObjectName("mutedNote")
        self.online_detail_note.setWordWrap(True)
        right_layout.addWidget(self.online_detail_note)
        right_layout.addStretch(1)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 0)
        splitter.setSizes([760, 420])
        configure_splitter(splitter)
        page_layout.addWidget(splitter, 1)
        self._clear_online_detail()
        return page


    # ------------------------------------------------------------- prefs
    def _load_preferences(self) -> None:
        query = str(self._settings.value(ONLINE_QUERY_KEY, "") or "")
        kind = str(self._settings.value(ONLINE_KIND_KEY, "all") or "all").lower()
        task = str(self._settings.value(ONLINE_TASK_KEY, "") or "").strip()
        self.online_search.blockSignals(True)
        self.online_search.setText(query)
        self.online_search.blockSignals(False)
        for combo, value in ((self.kind_combo, kind), (self.task_combo, task)):
            index = combo.findData(value)
            if index < 0:
                index = 0
            combo.blockSignals(True)
            combo.setCurrentIndex(index)
            combo.blockSignals(False)
        revision = str(self._settings.value(DOWNLOAD_REVISION_KEY, "main") or "main")
        patterns = str(self._settings.value(DOWNLOAD_PATTERNS_KEY, "") or "")
        self.revision_edit.setText(revision)
        self.patterns_edit.setText(patterns)
        # Tokens are intentionally never loaded from or written to QSettings.

    def _save_preferences(self) -> None:
        self._settings.setValue(ONLINE_QUERY_KEY, self.online_search.text().strip())
        self._settings.setValue(
            ONLINE_KIND_KEY, str(self.kind_combo.currentData() or "all")
        )
        self._settings.setValue(
            ONLINE_TASK_KEY, str(self.task_combo.currentData() or "")
        )
        self._settings.setValue(
            DOWNLOAD_REVISION_KEY,
            self.revision_edit.text().strip() or "main",
        )
        self._settings.setValue(
            DOWNLOAD_PATTERNS_KEY, self.patterns_edit.text().strip()
        )
        self._settings.sync()

    @staticmethod
    def _token_for(repo_type: str, repo_id: str) -> str:
        return f"{repo_type}:{repo_id.lower()}"

    def _set_note_style(self, label: QLabel, token: str) -> None:
        label._note_token = token
        label.setStyleSheet(f"color: {theme.color(token)}; font-size: 11px;")

    def apply_app_theme(self) -> None:
        if hasattr(self, "cache_dir_box"):
            self.cache_dir_box.setStyleSheet(_path_box_style())
        if hasattr(self, "path_box"):
            self.path_box.setStyleSheet(_path_box_style())
        if hasattr(self, "online_link_box"):
            self.online_link_box.setStyleSheet(_path_box_style())
        if hasattr(self, "dataset_dir_box"):
            self.dataset_dir_box.setStyleSheet(_path_box_style())
        if hasattr(self, "dataset_path_box"):
            self.dataset_path_box.setStyleSheet(_path_box_style())
        for label in (
            getattr(self, "revision_count", None),
            getattr(self, "files_count", None),
            getattr(self, "dataset_splits_count", None),
            getattr(self, "dataset_files_count", None),
        ):
            if label is not None:
                label.setStyleSheet(_count_pill_style())
        if hasattr(self, "online_tags"):
            self.online_tags.setStyleSheet(
                f"color: {theme.TEXT_SECONDARY}; font-size: 12px;"
            )
        if hasattr(self, "meta_labels"):
            for key in ("文件数", "最近修改"):
                widget = self.meta_labels.get(key)
                if widget is not None:
                    widget.setStyleSheet(
                        f"font-size: 11px; color: {theme.TEXT_SOFT};"
                    )
                    widget.setFont(theme.mono_font(11))
        if hasattr(self, "dataset_meta_labels"):
            for key, widget in self.dataset_meta_labels.items():
                if key in ("构建器", "版本", "配置", "最近修改", "文件数"):
                    widget.setStyleSheet(
                        f"font-size: 11px; color: {theme.TEXT_SOFT};"
                    )
                    if key in ("版本", "最近修改", "文件数"):
                        widget.setFont(theme.mono_font(11))
        if hasattr(self, "online_meta_labels"):
            widget = self.online_meta_labels.get("最近修改")
            if widget is not None:
                widget.setStyleSheet(
                    f"font-size: 11px; color: {theme.TEXT_SOFT};"
                )
                widget.setFont(theme.mono_font(11))
        for name in (
            "action_note", "scan_note", "online_note", "download_status",
            "dataset_action_note", "dataset_scan_note",
        ):
            label = getattr(self, name, None)
            token = getattr(label, "_note_token", None) if label is not None else None
            if token:
                label.setStyleSheet(f"color: {theme.color(token)}; font-size: 11px;")
        if hasattr(self, "identity_avatar"):
            repo = self._selected_repo() if hasattr(self, "table") else None
            self.identity_avatar.setStyleSheet(
                _avatar_style(repo.repo_type if repo is not None else "unknown")
            )
        if hasattr(self, "dataset_identity_avatar"):
            self.dataset_identity_avatar.setStyleSheet(
                _avatar_style("dataset")
            )
        if hasattr(self, "online_avatar"):
            online = (
                self._selected_online_repo()
                if hasattr(self, "online_table")
                else None
            )
            self.online_avatar.setStyleSheet(
                _avatar_style(online.repo_type if online is not None else "unknown")
            )
        if hasattr(self, "table") and getattr(self, "_snapshot", None) is not None:
            self._rebuild_cache_table(preferred_key=self._selected_repo_key)
        if hasattr(self, "dataset_table"):
            self._rebuild_dataset_table(
                preferred_id=self._selected_dataset_id
            )
        if hasattr(self, "online_table"):
            self._rebuild_online_table(preferred_key=self._selected_online_key)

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
            self._is_active()
            and self._snapshot is None
            and not self._scan_in_flight
            and not self._deleting
        ):
            self.refresh_cache(manual=False)

    def refresh_cache(self, manual: bool = False) -> None:
        if self._deleting:
            return
        if self._scan_in_flight:
            self._scan_pending = True
            return
        self._scan_in_flight = True
        self._request_id += 1
        request_id = self._request_id
        self.refresh_btn.setEnabled(False)
        self.refresh_btn.setText("扫描中…")
        self.dataset_refresh_btn.setEnabled(False)
        self.dataset_refresh_btn.setText("扫描中…")
        task = _HFCacheScanTask(
            request_id, self._cache_dir, self._datasets_dir
        )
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
        self.dataset_refresh_btn.setText("刷新")
        if isinstance(payload, HFCacheSnapshot):
            self.apply_cache_snapshot(payload)
        elif isinstance(payload, _TaskError):
            self.refresh_btn.setEnabled(True)
            self.dataset_refresh_btn.setEnabled(True)
            self._show_scan_error(payload.message)
        else:
            self.refresh_btn.setEnabled(True)
            self.dataset_refresh_btn.setEnabled(True)
            self._show_scan_error("扫描 HuggingFace 缓存失败：返回了未知数据")
        if self._scan_pending:
            self._scan_pending = False
            self.refresh_cache(manual=False)
        else:
            self._update_delete_buttons()

    def _show_scan_error(self, message: str) -> None:
        self._set_note_style(self.scan_note, "AMBER")
        self.scan_note.setText(message)
        self.scan_note.setToolTip(message)
        self.scan_note.show()
        if self._snapshot is None:
            self.list_note.setText("尚未读取到缓存信息")
            self.table_empty.setText("无法读取 HuggingFace 缓存")
            self.table_empty.set_shown(True)
            self.dir_open_btn.setEnabled(self._cache_dir.is_dir())
        if self._dataset_snapshot is None:
            self.dataset_list_note.setText("尚未读取到 datasets 缓存信息")
            self.dataset_empty.setText("无法读取 datasets 库缓存")
            self.dataset_empty.set_shown(True)
            self.dataset_dir_open_btn.setEnabled(self._datasets_dir.is_dir())

    def apply_cache_snapshot(self, snapshot: HFCacheSnapshot) -> None:
        """Apply a scan result (also used by offscreen tests)."""
        self._snapshot = snapshot
        self._repos = list(snapshot.repos)
        self.card_repos.set_value(str(snapshot.repo_count))
        value, unit = split_card_size(snapshot.total_bytes)
        self.card_size.set_value(value, unit)
        self.card_models.set_value(str(snapshot.model_count))
        self.card_datasets.set_value(str(snapshot.dataset_count))

        if snapshot.exists:
            self._base_summary = translate(
                "共 {0} 个仓库 · 模型 {1} / 数据集 {2} · 占用 {3} · 扫描于 {4}"
            ).format(
                snapshot.repo_count, snapshot.model_count,
                snapshot.dataset_count, format_bytes(snapshot.total_bytes),
                _time_text(snapshot.scanned_at),
            )
        else:
            self._base_summary = translate(
                "缓存目录尚不存在；下载仓库后会自动创建。"
            )
        self.dir_open_btn.setEnabled(self._cache_dir.is_dir())

        warnings = [warning for warning in snapshot.warnings if warning]
        if warnings:
            translated = [translate(warning) for warning in warnings]
            self._set_note_style(self.scan_note, "AMBER")
            self.scan_note.setText(
                translate("提示：{0}").format(
                    join_clauses(translated[:3])
                )
            )
            self.scan_note.setToolTip(join_clauses(translated))
            self.scan_note.show()
        else:
            self.scan_note.hide()

        if snapshot.incomplete_files:
            self.incomplete_label.setText(
                translate(
                    "发现 {0} 个未完成下载文件，占用约 {1}"
                ).format(
                    len(snapshot.incomplete_files),
                    format_bytes(snapshot.incomplete_bytes),
                )
            )
            self.incomplete_frame.show()
        else:
            self.incomplete_label.setText("")
            self.incomplete_frame.hide()

        self._rebuild_cache_table(preferred_key=self._selected_repo_key)
        self._apply_datasets_snapshot(snapshot.datasets)
        online_repo = self._selected_online_repo()
        if online_repo is not None:
            self._render_online_detail(online_repo)
        self._update_delete_buttons()

    def _apply_datasets_snapshot(
        self, snapshot: DatasetsCacheSnapshot | None
    ) -> None:
        self._dataset_snapshot = snapshot
        self._dataset_entries = (
            list(snapshot.entries) if snapshot is not None else []
        )
        if snapshot is None:
            self._dataset_base_summary = translate(
                "尚未读取 datasets 缓存信息。"
            )
            self.dataset_scan_note.hide()
        elif snapshot.exists:
            self._dataset_base_summary = translate(
                "共 {0} 个缓存项 · {1} 个文件 · 占用 {2} · 扫描于 {3}"
            ).format(
                snapshot.entry_count,
                snapshot.total_files,
                format_bytes(snapshot.total_bytes),
                _time_text(snapshot.scanned_at),
            )
        else:
            self._dataset_base_summary = translate(
                "datasets 缓存目录尚不存在；加载数据集后会自动创建。"
            )
        datasets_dir = (
            snapshot.cache_dir if snapshot is not None else self._datasets_dir
        )
        self.dataset_dir_box.setToolTip(str(datasets_dir))
        self.dataset_dir_box.setText(_short_path(datasets_dir))
        self.dataset_dir_box.setCursorPosition(0)
        self.dataset_dir_open_btn.setEnabled(datasets_dir.is_dir())
        warnings = (
            [warning for warning in snapshot.warnings if warning]
            if snapshot is not None else []
        )
        if warnings:
            translated = [translate(warning) for warning in warnings]
            self._set_note_style(self.dataset_scan_note, "AMBER")
            self.dataset_scan_note.setText(
                translate("提示：{0}").format(
                    join_clauses(translated[:3])
                )
            )
            self.dataset_scan_note.setToolTip(join_clauses(translated))
            self.dataset_scan_note.show()
        else:
            self.dataset_scan_note.hide()
        self._rebuild_dataset_table(preferred_id=self._selected_dataset_id)

    def apply_language(self) -> None:
        """Rebuild data-driven display text after a live language switch."""
        if not hasattr(self, "table"):
            return
        if self._snapshot is not None:
            self.apply_cache_snapshot(self._snapshot)
        else:
            self._rebuild_cache_table(preferred_key=self._selected_repo_key)
        repo = self._selected_repo()
        if repo is not None:
            self._render_cache_detail(repo)
        else:
            self._clear_cache_detail()
        self._rebuild_dataset_table(preferred_id=self._selected_dataset_id)
        dataset_entry = self._selected_dataset_entry()
        if dataset_entry is not None:
            self._render_dataset_detail(dataset_entry)
        else:
            self._clear_dataset_detail()
        self._rebuild_online_table(preferred_key=self._selected_online_key)
        online_repo = self._selected_online_repo()
        if online_repo is not None:
            self._render_online_detail(online_repo)
        else:
            self._clear_online_detail()
        self._refresh_online_language_texts()
        self._refresh_download_language_texts()
        self._refresh_action_note_language_texts()
        self._refresh_dataset_action_note_language_texts()

    # ----------------------------------------------------------- local cache
    def _visible_repos(self) -> list[CachedRepo]:
        kind = str(self.kind_filter.currentData() or "all")
        query = self.search.text().strip().lower()
        visible: list[CachedRepo] = []
        for repo in self._repos:
            if kind != "all" and repo.repo_type != kind:
                continue
            if query:
                pieces = [repo.repo_id, repo.repo_type, repo.type_label]
                for revision in repo.revisions:
                    pieces.extend((revision.commit_hash, revision.short_hash))
                    pieces.extend(revision.refs)
                    pieces.extend(file.relative_path for file in revision.files)
                if query not in " ".join(pieces).lower():
                    continue
            visible.append(repo)
        return visible

    def _on_cache_search_changed(self, *_args) -> None:
        self._rebuild_cache_table()

    def _on_cache_filter_changed(self, *_args) -> None:
        self._rebuild_cache_table()

    def _reset_cache_filters(self) -> None:
        widgets = (self.search, self.kind_filter)
        for widget in widgets:
            widget.blockSignals(True)
        self.search.clear()
        self.kind_filter.setCurrentIndex(0)
        for widget in widgets:
            widget.blockSignals(False)
        self._rebuild_cache_table(preferred_key=self._selected_repo_key)

    def _rebuild_cache_table(
        self, *_args, preferred_key: tuple[str, str] | None = None
    ) -> None:
        if preferred_key is None:
            preferred_key = self._selected_repo_key
        visible = self._visible_repos()
        table = self.table
        header = table.horizontalHeader()
        sort_column = header.sortIndicatorSection()
        sort_order = header.sortIndicatorOrder()
        table.blockSignals(True)
        try:
            table.setSortingEnabled(False)
            table.setRowCount(0)
            table.setRowCount(len(visible))
            for row, repo in enumerate(visible):
                self._fill_cache_row(row, repo)
            table.setSortingEnabled(True)
            if sort_column >= 0:
                table.sortItems(sort_column, sort_order)
        finally:
            table.blockSignals(False)

        if self._snapshot is None:
            empty_text = "正在读取 HuggingFace 缓存…"
        elif not self._snapshot.exists:
            empty_text = "缓存目录尚不存在"
        elif not self._repos:
            empty_text = "尚未缓存任何 HuggingFace 仓库"
        else:
            empty_text = "没有匹配的缓存仓库"
        self.table_empty.setText(empty_text)
        self.table_empty.set_shown(not visible and self._snapshot is not None)

        visible_keys = {repo.key for repo in visible}
        target = preferred_key if preferred_key in visible_keys else None
        if target is None and visible:
            target = visible[0].key
        if target is not None:
            self._select_repo_key(target)
        else:
            self._selected_repo_key = None
            self._selected_revision_hash = None
            table.clearSelection()
            self._clear_cache_detail()

        if self._base_summary:
            if len(visible) == len(self._repos):
                self.list_note.setText(self._base_summary)
            else:
                self.list_note.setText(
                    translate("当前显示 {0} 个 · {1}").format(
                        len(visible), self._base_summary
                    )
                )

    def _fill_cache_row(self, row: int, repo: CachedRepo) -> None:
        token = self._token_for(repo.repo_type, repo.repo_id)
        repo_item = make_item(
            repo.repo_id,
            sort_value=repo.repo_id.lower(),
            align=ALIGN_LEFT,
            tooltip=f"{repo.repo_id}\n{_short_path(repo.repo_path)}",
        )
        font = repo_item.font()
        font.setBold(True)
        repo_item.setFont(font)
        repo_item.setData(Qt.ItemDataRole.UserRole, token)

        type_display = translate(repo.type_label)
        type_item = make_item(
            type_display,
            sort_value=repo.type_label,
            align=ALIGN_CENTER,
            tooltip=parenthetical(type_display, repo.repo_type),
        )
        size_item = make_item(
            format_bytes(repo.size_bytes),
            sort_value=repo.size_bytes,
            align=ALIGN_RIGHT,
            color=theme.TEXT_SECONDARY,
            tooltip=translate("{0} 字节").format(f"{repo.size_bytes:,}"),
        )
        files_item = make_item(
            str(repo.file_count),
            sort_value=repo.file_count,
            align=ALIGN_RIGHT,
            color=theme.TEXT_SECONDARY,
            tooltip=translate("{0} 个文件").format(repo.file_count),
        )
        rev_lines = [
            f"{rev.short_hash} · {_refs_display(rev)} · {format_bytes(rev.size_bytes)}"
            for rev in repo.revisions[:6]
        ]
        rev_tip = translate("最新修订：\n{0}").format("\n".join(rev_lines))
        revs_item = make_item(
            str(len(repo.revisions)),
            sort_value=len(repo.revisions),
            align=ALIGN_RIGHT,
            color=theme.TEXT_SECONDARY,
            tooltip=rev_tip,
        )
        full_modified = format_timestamp(repo.last_modified)
        modified_item = make_item(
            full_modified,
            sort_value=repo.last_modified,
            align=ALIGN_LEFT,
            color=theme.TEXT_SECONDARY,
            tooltip=translate("最近修改：{0}").format(full_modified),
        )
        for item in (size_item, files_item, revs_item, modified_item):
            item.setFont(theme.mono_font(11))
        self.table.setItem(row, 0, repo_item)
        self.table.setItem(row, 1, type_item)
        self.table.setItem(row, 2, size_item)
        self.table.setItem(row, 3, files_item)
        self.table.setItem(row, 4, revs_item)
        self.table.setItem(row, 5, modified_item)

    def _select_repo_key(self, key: tuple[str, str]) -> None:
        token = self._token_for(key[0], key[1])
        for row in range(self.table.rowCount()):
            cell = self.table.item(row, 0)
            if cell is not None and cell.data(Qt.ItemDataRole.UserRole) == token:
                self.table.selectRow(row)
                return

    def _selected_repo(self) -> CachedRepo | None:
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
            (
                repo for repo in self._repos
                if self._token_for(repo.repo_type, repo.repo_id) == token
            ),
            None,
        )

    def _on_cache_selection_changed(self) -> None:
        repo = self._selected_repo()
        if repo is None:
            self._selected_repo_key = None
            self._selected_revision_hash = None
            self._clear_cache_detail()
            return
        same_repo = self._selected_repo_key == repo.key
        hashes = {rev.commit_hash for rev in repo.revisions}
        if not same_repo or self._selected_revision_hash not in hashes:
            self._selected_revision_hash = (
                repo.latest_revision.commit_hash
                if repo.latest_revision is not None else None
            )
        self._selected_repo_key = repo.key
        self._render_cache_detail(repo)

    def _selected_revision(
        self, repo: CachedRepo | None = None
    ) -> CachedRevision | None:
        if repo is None:
            repo = self._selected_repo()
        if repo is None:
            return None
        commit_hash = self.revision_combo.currentData()
        return next(
            (rev for rev in repo.revisions if rev.commit_hash == commit_hash),
            None,
        )

    def _selected_file(self) -> CachedFile | None:
        repo = self._selected_repo()
        revision = self._selected_revision(repo)
        if repo is None or revision is None:
            return None
        row = self.files_table.currentRow()
        if row < 0:
            return None
        cell = self.files_table.item(row, 0)
        if cell is None:
            return None
        relative = cell.data(Qt.ItemDataRole.UserRole)
        return next(
            (
                file for file in revision.files
                if file.relative_path == relative
            ),
            None,
        )

    def _clear_cache_detail(self) -> None:
        self.detail_title.setText("选择一个缓存仓库")
        self.detail_subtitle.setText("从左侧列表选择仓库查看详情")
        self.identity_avatar.setText("H")
        self.identity_avatar.setStyleSheet(_avatar_style("unknown"))
        self.detail_badges.setText("")
        for key, widget in self.meta_labels.items():
            if widget is self.path_box:
                widget.clear()
            else:
                widget.setText("—")
        self.path_box.setToolTip("")
        combo = self.revision_combo
        combo.blockSignals(True)
        combo.clear()
        combo.setEnabled(False)
        combo.blockSignals(False)
        self.revision_count.setText("0")
        self.revision_info.setText("—")
        self.revision_info.setToolTip("")
        self.files_table.blockSignals(True)
        self.files_table.setRowCount(0)
        self.files_table.blockSignals(False)
        self.files_table.hide()
        self.files_count.setText("0")
        self._selected_revision_hash = None
        self.delete_repo_btn.setEnabled(False)
        self.delete_file_btn.setEnabled(False)
        self.path_copy_btn.setEnabled(False)
        self.folder_btn.setEnabled(False)
        self.copy_repo_btn.setEnabled(False)

    def _update_delete_buttons(self) -> None:
        snapshot = self._snapshot
        has_repo = self._selected_repo() is not None
        self.delete_repo_btn.setEnabled(not self._deleting and has_repo)
        self.delete_file_btn.setEnabled(
            not self._deleting and self._selected_file() is not None
        )
        self.clean_incomplete_btn.setEnabled(
            not self._deleting
            and snapshot is not None
            and bool(snapshot.incomplete_files)
        )
        busy = self._scan_in_flight or self._deleting
        self.refresh_btn.setEnabled(not busy)
        self.dataset_refresh_btn.setEnabled(not busy)
        self._update_dataset_buttons()

    def _render_cache_detail(self, repo: CachedRepo) -> None:
        type_display = translate(repo.type_label)
        self.detail_title.setText(repo.repo_id)
        self.detail_subtitle.setText(
            translate("{0}仓库 · 最近修改 {1}").format(
                type_display, format_timestamp(repo.last_modified)
            )
        )
        self.identity_avatar.setText(repo.avatar)
        self.identity_avatar.setStyleSheet(_avatar_style(repo.repo_type))
        self.detail_badges.setText(" ".join((
            _type_badge(type_display, repo.repo_type),
            _badge(translate("{0} 个修订").format(len(repo.revisions))),
            _badge(translate("已缓存"), theme.source_color("GREEN")),
        )))
        values = {
            "类型": type_display,
            "占用空间": format_bytes(repo.size_bytes),
            "文件数": str(repo.file_count),
            "最近修改": format_timestamp(repo.last_modified),
        }
        for key, text in values.items():
            _set_text(self.meta_labels[key], text)

        path_text = str(repo.repo_path)
        self.path_box.setText(path_text)
        self.path_box.setToolTip(path_text)
        self.path_box.setCursorPosition(0)
        self.path_copy_btn.setEnabled(True)
        self.folder_btn.setEnabled(repo.repo_path.is_dir())
        self.copy_repo_btn.setEnabled(True)

        combo = self.revision_combo
        combo.blockSignals(True)
        combo.clear()
        target_index = 0
        for index, revision in enumerate(repo.revisions):
            refs = _refs_display(revision)
            combo.addItem(
                f"{revision.short_hash} · {refs}",
                revision.commit_hash,
            )
            combo.setItemData(
                index,
                translate("提交 {0}\n{1}\n{2} · 修改于 {3}").format(
                    revision.commit_hash,
                    refs,
                    format_bytes(revision.size_bytes),
                    format_timestamp(revision.last_modified),
                ),
                Qt.ItemDataRole.ToolTipRole,
            )
            if revision.commit_hash == self._selected_revision_hash:
                target_index = index
        if combo.count():
            combo.setCurrentIndex(target_index)
        combo.setEnabled(combo.count() > 0)
        combo.blockSignals(False)

        self.revision_count.setText(str(len(repo.revisions)))
        revision = self._selected_revision(repo)
        if revision is not None:
            self._selected_revision_hash = revision.commit_hash
            self._render_revision_files(repo, revision)
        else:
            self._selected_revision_hash = None
            self.files_table.setRowCount(0)
            self.files_table.hide()
            self.files_count.setText("0")
            self.revision_info.setText("—")
            self.revision_info.setToolTip("")
        self._update_delete_buttons()

    def _on_revision_changed(self, *_args) -> None:
        repo = self._selected_repo()
        revision = self._selected_revision(repo)
        if repo is None or revision is None:
            return
        self._selected_revision_hash = revision.commit_hash
        self._render_revision_files(repo, revision)
        self._update_delete_buttons()

    def _render_revision_files(
        self, repo: CachedRepo, revision: CachedRevision
    ) -> None:
        table = self.files_table
        table.blockSignals(True)
        try:
            table.setRowCount(0)
            table.setRowCount(len(revision.files))
            for row, file in enumerate(revision.files):
                path_item = make_item(
                    file.relative_path,
                    sort_value=file.relative_path.lower(),
                    align=ALIGN_LEFT,
                    tooltip=file.relative_path,
                    color=theme.TEXT_SECONDARY,
                )
                path_item.setFont(theme.mono_font(11))
                path_item.setData(
                    Qt.ItemDataRole.UserRole, file.relative_path
                )
                size_item = make_item(
                    format_bytes(file.size_bytes),
                    sort_value=file.size_bytes,
                    align=ALIGN_RIGHT,
                    tooltip=translate("{0} 字节").format(
                        f"{file.size_bytes:,}"
                    ),
                    color=theme.TEXT_SECONDARY,
                )
                size_item.setFont(theme.mono_font(11))
                table.setItem(row, 0, path_item)
                table.setItem(row, 1, size_item)
        finally:
            table.blockSignals(False)
        table.clearSelection()
        self.files_count.setText(str(len(revision.files)))
        info = translate(
            "提交 {0} · {1} · {2} 个文件 · {3} · 修改于 {4}"
        ).format(
            revision.commit_hash,
            _refs_display(revision),
            len(revision.files),
            format_bytes(revision.size_bytes),
            format_timestamp(revision.last_modified),
        )
        self.revision_info.setText(info)
        self.revision_info.setToolTip(info)
        self._resize_files_table()
        self.delete_file_btn.setEnabled(False)

    def _resize_files_table(self) -> None:
        rows = self.files_table.rowCount()
        if rows <= 0:
            self.files_table.hide()
            return
        header_height = self.files_table.horizontalHeader().sizeHint().height()
        height = header_height + rows * 32 + 4
        self.files_table.setFixedHeight(min(max(height, 70), 252))
        self.files_table.show()

    def _on_file_selection_changed(self) -> None:
        self.delete_file_btn.setEnabled(
            not self._deleting and self._selected_file() is not None
        )

    # -------------------------------------------------------------- actions
    def _copy_cache_dir(self) -> None:
        QApplication.clipboard().setText(str(self._cache_dir))

    def _open_cache_dir(self) -> None:
        folder = self._cache_dir
        if not folder.is_dir():
            folder = folder.parent
        if folder.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _copy_repo_id(self) -> None:
        repo = self._selected_repo()
        if repo is not None:
            QApplication.clipboard().setText(repo.repo_id)

    def _copy_repo_path(self) -> None:
        repo = self._selected_repo()
        if repo is not None:
            QApplication.clipboard().setText(str(repo.repo_path))

    def _open_repo_folder(self) -> None:
        repo = self._selected_repo()
        if repo is not None and repo.repo_path.is_dir():
            QDesktopServices.openUrl(
                QUrl.fromLocalFile(str(repo.repo_path))
            )

    def _show_cache_context_menu(self, position) -> None:
        row = self.table.rowAt(position.y())
        if row >= 0:
            self.table.selectRow(row)
        repo = self._selected_repo()
        if repo is None:
            return
        menu = QMenu(self)
        copy_id = menu.addAction("复制仓库 ID")
        copy_id.triggered.connect(self._copy_repo_id)
        copy_path = menu.addAction("复制缓存路径")
        copy_path.triggered.connect(self._copy_repo_path)
        open_folder = menu.addAction("打开缓存目录")
        open_folder.setEnabled(repo.repo_path.is_dir())
        open_folder.triggered.connect(self._open_repo_folder)
        menu.addSeparator()
        delete_repo = menu.addAction("删除整个仓库…")
        delete_repo.setEnabled(not self._deleting)
        delete_repo.triggered.connect(self._confirm_delete_repo)
        menu.exec(self.table.viewport().mapToGlobal(position))

    def _apply_action_note(self, text: str, *, error: bool = False) -> None:
        self.action_note.setText(text)
        self.action_note.setToolTip(text)
        self._set_note_style(self.action_note, "RED" if error else "GREEN")
        self.action_note.show()

    def _show_action_note(self, text: str, *, error: bool = False) -> None:
        self._action_note_renderer = None
        self._action_note_error = bool(error)
        self._apply_action_note(text, error=error)

    def _set_action_note_state(
        self, renderer: Callable[[], str], *, error: bool = False
    ) -> None:
        self._action_note_renderer = renderer
        self._action_note_error = bool(error)
        self._apply_action_note(renderer(), error=error)

    def _refresh_action_note_language_texts(self) -> None:
        renderer = getattr(self, "_action_note_renderer", None)
        if renderer is None or self.action_note.isHidden():
            return
        self._apply_action_note(
            renderer(), error=getattr(self, "_action_note_error", False)
        )

    # ------------------------------------------------------------- deleting
    def _confirm_delete_repo(self) -> None:
        repo = self._selected_repo()
        if repo is None or self._deleting:
            return
        message = translate(
            "确定删除整个本地缓存仓库吗？\n\n"
            "{0}（{1}）\n"
            "将移除 {2} 个修订、{3} 个文件，释放约 {4}。\n\n此操作不可恢复。"
        ).format(
            repo.repo_id, translate(repo.type_label),
            len(repo.revisions), repo.file_count,
            format_bytes(repo.size_bytes),
        )
        answer = QMessageBox.question(
            self,
            "删除缓存仓库",
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._start_delete("repo", (repo.repo_id, repo.repo_type))

    def _confirm_delete_file(self) -> None:
        repo = self._selected_repo()
        revision = self._selected_revision(repo)
        file = self._selected_file()
        if (
            repo is None or revision is None or file is None
            or self._deleting
        ):
            return
        message = translate(
            "确定删除这个缓存文件吗？\n\n"
            "{0}\n大小：{1} · 仓库：{2} · 修订：{3}\n\n"
            "如果该文件仍被其他修订或仓库引用，对应的共享 blob 会继续保留。"
            "此操作不可恢复。"
        ).format(
            file.relative_path, format_bytes(file.size_bytes),
            repo.repo_id, revision.short_hash,
        )
        answer = QMessageBox.question(
            self,
            "删除缓存文件",
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._start_delete(
            "file",
            (
                repo.repo_id, repo.repo_type,
                revision.commit_hash, file.relative_path,
            ),
        )

    def _confirm_clean_incomplete(self) -> None:
        snapshot = self._snapshot
        if (
            snapshot is None or not snapshot.incomplete_files
            or self._deleting
        ):
            return
        message = translate(
            "确定清理未完成下载文件吗？\n\n"
            "将删除 {0} 个 .incomplete 残留文件，释放约 {1}。\n"
            "不会影响已完成的缓存仓库。此操作不可恢复。"
        ).format(
            len(snapshot.incomplete_files),
            format_bytes(snapshot.incomplete_bytes),
        )
        answer = QMessageBox.question(
            self,
            "清理未完成下载文件",
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._start_delete("incomplete", ())

    def _start_delete(self, action: str, payload: tuple) -> None:
        if self._deleting:
            return
        self._deleting = True
        self._delete_request_id += 1
        request_id = self._delete_request_id
        self._delete_scope = (
            "dataset"
            if action in ("dataset_entry", "dataset_file") else "hub"
        )
        if self._delete_scope == "dataset":
            self._dataset_action_note_renderer = None
            self.dataset_action_note.hide()
        else:
            self._action_note_renderer = None
            self.action_note.hide()
        self._update_delete_buttons()
        task = _HFDeleteTask(
            request_id, action, payload, self._cache_dir,
            datasets_dir=self._datasets_dir,
        )
        task.signals.done.connect(self._on_delete_done)
        self._delete_tasks[request_id] = task
        QThreadPool.globalInstance().start(task)

    @Slot(int, object)
    def _on_delete_done(self, request_id: int, payload: object) -> None:
        self._delete_tasks.pop(request_id, None)
        if request_id != self._delete_request_id:
            return
        self._deleting = False
        is_dataset = getattr(self, "_delete_scope", "hub") == "dataset"
        if isinstance(payload, _TaskError):
            message = payload.message
            renderer = lambda m=message: translate("删除失败：{0}").format(
                _hf_message_text(m)
            )
            if is_dataset:
                self._set_dataset_action_note_state(renderer, error=True)
            else:
                self._set_action_note_state(renderer, error=True)
            self._update_delete_buttons()
            return
        if isinstance(payload, DeleteOutcome):
            outcome_message = payload.message
            renderer = lambda m=outcome_message: translate(m)
            if is_dataset:
                self._set_dataset_action_note_state(renderer, error=False)
            else:
                self._set_action_note_state(renderer, error=False)
        else:
            renderer = lambda: translate("删除完成，但返回了未知结果")
            if is_dataset:
                self._set_dataset_action_note_state(renderer, error=True)
            else:
                self._set_action_note_state(renderer, error=True)
            self._update_delete_buttons()
            return
        self._update_delete_buttons()
        self.refresh_cache(manual=False)

    # --------------------------------------------------- datasets library cache
    @staticmethod
    def _dataset_display(entry: CachedDatasetEntry) -> str:
        return entry.display_name or entry.entry_id

    @staticmethod
    def _dataset_splits_text(entry: CachedDatasetEntry) -> str:
        if not entry.splits:
            return translate("未提供分片信息")
        lines: list[str] = []
        for split in entry.splits:
            if split.num_examples is not None and split.num_bytes is not None:
                lines.append(
                    translate("{0} · {1} 条样本 · {2}").format(
                        split.name,
                        f"{split.num_examples:,}",
                        format_bytes(split.num_bytes),
                    )
                )
            elif split.num_examples is not None:
                lines.append(
                    translate("{0} · {1} 条样本").format(
                        split.name, f"{split.num_examples:,}"
                    )
                )
            elif split.num_bytes is not None:
                lines.append(
                    translate("{0} · {1}").format(
                        split.name, format_bytes(split.num_bytes)
                    )
                )
            else:
                lines.append(split.name)
        return "\n".join(lines)

    def _visible_dataset_entries(self) -> list[CachedDatasetEntry]:
        query = self.dataset_search.text().strip().lower()
        if not query:
            return list(self._dataset_entries)
        visible: list[CachedDatasetEntry] = []
        for entry in self._dataset_entries:
            pieces = [
                entry.entry_id, entry.dataset_name, entry.builder_name,
                entry.config_name, entry.config_label, entry.version,
                entry.fingerprint, entry.display_name,
            ]
            pieces.extend(split.name for split in entry.splits)
            pieces.extend(file.relative_path for file in entry.files)
            if query not in " ".join(pieces).lower():
                continue
            visible.append(entry)
        return visible

    def _on_dataset_search_changed(self, *_args) -> None:
        self._rebuild_dataset_table()

    def _rebuild_dataset_table(
        self, *_args, preferred_id: str | None = None
    ) -> None:
        if preferred_id is None:
            preferred_id = self._selected_dataset_id
        visible = self._visible_dataset_entries()
        table = self.dataset_table
        header = table.horizontalHeader()
        sort_column = header.sortIndicatorSection()
        sort_order = header.sortIndicatorOrder()
        table.blockSignals(True)
        try:
            table.setSortingEnabled(False)
            table.setRowCount(0)
            table.setRowCount(len(visible))
            for row, entry in enumerate(visible):
                self._fill_dataset_row(row, entry)
            table.setSortingEnabled(True)
            if sort_column >= 0:
                table.sortItems(sort_column, sort_order)
        finally:
            table.blockSignals(False)

        if self._dataset_snapshot is None:
            if self._snapshot is None:
                empty_text = "正在读取 datasets 库缓存…"
            else:
                empty_text = "尚未读取 datasets 缓存信息"
        elif not self._dataset_snapshot.exists:
            empty_text = "datasets 缓存目录尚不存在"
        elif not self._dataset_entries:
            empty_text = "尚未缓存任何 datasets 库数据集"
        else:
            empty_text = "没有匹配的 datasets 缓存项"
        self.dataset_empty.setText(empty_text)
        self.dataset_empty.set_shown(
            not visible
            and (self._snapshot is not None or self._dataset_snapshot is not None)
        )

        visible_ids = {entry.entry_id for entry in visible}
        target = preferred_id if preferred_id in visible_ids else None
        if target is None and visible:
            target = visible[0].entry_id
        if target is not None:
            self._selected_dataset_id = target
            self._select_dataset_id(target)
            entry = self._selected_dataset_entry()
            if entry is not None and entry.entry_id == target:
                self._render_dataset_detail(entry)
            else:
                self._clear_dataset_detail()
        else:
            self._selected_dataset_id = None
            table.clearSelection()
            self._clear_dataset_detail()

        if self._dataset_base_summary:
            if len(visible) == len(self._dataset_entries):
                self.dataset_list_note.setText(self._dataset_base_summary)
            else:
                self.dataset_list_note.setText(
                    translate("当前显示 {0} 个 · {1}").format(
                        len(visible), self._dataset_base_summary
                    )
                )
        self._update_dataset_buttons()

    def _fill_dataset_row(self, row: int, entry: CachedDatasetEntry) -> None:
        title = self._dataset_display(entry)
        title_item = make_item(
            title,
            sort_value=title.lower(),
            align=ALIGN_LEFT,
            tooltip=f"{entry.entry_id}\n{_short_path(entry.cache_path)}",
        )
        font = title_item.font()
        font.setBold(True)
        title_item.setFont(font)
        title_item.setData(Qt.ItemDataRole.UserRole, entry.entry_id)
        builder_item = make_item(
            entry.builder_name,
            sort_value=entry.builder_name.lower(),
            align=ALIGN_CENTER,
            tooltip=translate("构建器：{0}").format(entry.builder_name),
        )
        version_item = make_item(
            entry.version,
            sort_value=entry.version,
            align=ALIGN_RIGHT,
            color=theme.TEXT_SECONDARY,
            tooltip=translate("版本：{0}").format(entry.version),
        )
        size_item = make_item(
            format_bytes(entry.size_bytes),
            sort_value=entry.size_bytes,
            align=ALIGN_RIGHT,
            color=theme.TEXT_SECONDARY,
            tooltip=translate("{0} 字节").format(f"{entry.size_bytes:,}"),
        )
        files_item = make_item(
            str(entry.file_count),
            sort_value=entry.file_count,
            align=ALIGN_RIGHT,
            color=theme.TEXT_SECONDARY,
            tooltip=translate("{0} 个文件").format(entry.file_count),
        )
        full_modified = format_timestamp(entry.last_modified)
        modified_item = make_item(
            full_modified,
            sort_value=entry.last_modified,
            align=ALIGN_LEFT,
            color=theme.TEXT_SECONDARY,
            tooltip=translate("最近修改：{0}").format(full_modified),
        )
        for item in (version_item, size_item, files_item, modified_item):
            item.setFont(theme.mono_font(11))
        self.dataset_table.setItem(row, 0, title_item)
        self.dataset_table.setItem(row, 1, builder_item)
        self.dataset_table.setItem(row, 2, version_item)
        self.dataset_table.setItem(row, 3, size_item)
        self.dataset_table.setItem(row, 4, files_item)
        self.dataset_table.setItem(row, 5, modified_item)

    def _select_dataset_id(self, entry_id: str) -> None:
        for row in range(self.dataset_table.rowCount()):
            cell = self.dataset_table.item(row, 0)
            if cell is not None and cell.data(Qt.ItemDataRole.UserRole) == entry_id:
                self.dataset_table.selectRow(row)
                return

    def _selected_dataset_entry(self) -> CachedDatasetEntry | None:
        if not hasattr(self, "dataset_table"):
            return None
        row = self.dataset_table.currentRow()
        if row < 0:
            return None
        cell = self.dataset_table.item(row, 0)
        if cell is None:
            return None
        entry_id = cell.data(Qt.ItemDataRole.UserRole)
        if not isinstance(entry_id, str):
            return None
        return next(
            (
                entry for entry in self._dataset_entries
                if entry.entry_id == entry_id
            ),
            None,
        )

    def _on_dataset_selection_changed(self) -> None:
        entry = self._selected_dataset_entry()
        if entry is None:
            self._selected_dataset_id = None
            self._clear_dataset_detail()
            return
        self._selected_dataset_id = entry.entry_id
        self._render_dataset_detail(entry)

    def _selected_dataset_file(self) -> CachedFile | None:
        if not hasattr(self, "dataset_files_table"):
            return None
        entry = self._selected_dataset_entry()
        if entry is None:
            return None
        row = self.dataset_files_table.currentRow()
        if row < 0:
            return None
        cell = self.dataset_files_table.item(row, 0)
        if cell is None:
            return None
        relative = cell.data(Qt.ItemDataRole.UserRole)
        return next(
            (
                file for file in entry.files
                if file.relative_path == relative
            ),
            None,
        )

    def _clear_dataset_detail(self) -> None:
        self.dataset_detail_title.setText("选择一个 datasets 缓存项")
        self.dataset_detail_subtitle.setText("从左侧列表选择缓存项查看详情")
        self.dataset_identity_avatar.setText("D")
        self.dataset_identity_avatar.setStyleSheet(_avatar_style("dataset"))
        self.dataset_detail_badges.setText("")
        for key, widget in self.dataset_meta_labels.items():
            widget.setText("—")
            if key in ("构建器", "版本", "配置", "最近修改", "占用空间"):
                widget.setToolTip("")
        self.dataset_path_box.clear()
        self.dataset_path_box.setToolTip("")
        self.dataset_splits_count.setText("0")
        self.dataset_splits_label.setText("—")
        self.dataset_splits_label.setToolTip("")
        self.dataset_files_table.blockSignals(True)
        self.dataset_files_table.setRowCount(0)
        self.dataset_files_table.blockSignals(False)
        self.dataset_files_table.hide()
        self.dataset_files_count.setText("0")
        self.dataset_delete_entry_btn.setEnabled(False)
        self.dataset_delete_file_btn.setEnabled(False)
        self.dataset_path_copy_btn.setEnabled(False)
        self.dataset_folder_btn.setEnabled(False)

    def _update_dataset_buttons(self) -> None:
        if not hasattr(self, "dataset_delete_entry_btn"):
            return
        entry = self._selected_dataset_entry()
        self.dataset_delete_entry_btn.setEnabled(
            not self._deleting and entry is not None
        )
        self.dataset_delete_file_btn.setEnabled(
            not self._deleting and self._selected_dataset_file() is not None
        )

    def _render_dataset_detail(self, entry: CachedDatasetEntry) -> None:
        title = self._dataset_display(entry)
        self.dataset_detail_title.setText(title)
        self.dataset_detail_subtitle.setText(
            translate("构建器 {0} · 最近修改 {1}").format(
                entry.builder_name, format_timestamp(entry.last_modified)
            )
        )
        self.dataset_identity_avatar.setText("D")
        self.dataset_identity_avatar.setStyleSheet(_avatar_style("dataset"))
        self.dataset_detail_badges.setText(" ".join((
            _type_badge(translate("datasets 缓存"), "dataset"),
            _badge(translate("版本 {0}").format(entry.version)),
            _badge(translate("指纹 {0}").format(entry.short_fingerprint)),
        )))
        values = {
            "构建器": entry.builder_name,
            "版本": entry.version,
            "配置": entry.config_label or entry.config_name,
            "最近修改": format_timestamp(entry.last_modified),
            "占用空间": format_bytes(entry.size_bytes),
            "文件数": str(entry.file_count),
        }
        for key, text in values.items():
            _set_text(self.dataset_meta_labels[key], text)
        self.dataset_meta_labels["配置"].setToolTip(entry.config_name)
        path_text = str(entry.cache_path)
        self.dataset_path_box.setText(path_text)
        self.dataset_path_box.setToolTip(path_text)
        self.dataset_path_box.setCursorPosition(0)
        self.dataset_path_copy_btn.setEnabled(True)
        self.dataset_folder_btn.setEnabled(entry.cache_path.is_dir())
        self.dataset_splits_count.setText(str(len(entry.splits)))
        splits_text = self._dataset_splits_text(entry)
        self.dataset_splits_label.setText(splits_text)
        self.dataset_splits_label.setToolTip(splits_text)
        self._render_dataset_files(entry)
        self._update_dataset_buttons()

    def _render_dataset_files(self, entry: CachedDatasetEntry) -> None:
        table = self.dataset_files_table
        table.blockSignals(True)
        try:
            table.setRowCount(0)
            table.setRowCount(len(entry.files))
            for row, file in enumerate(entry.files):
                path_item = make_item(
                    file.relative_path,
                    sort_value=file.relative_path.lower(),
                    align=ALIGN_LEFT,
                    tooltip=file.relative_path,
                    color=theme.TEXT_SECONDARY,
                )
                path_item.setFont(theme.mono_font(11))
                path_item.setData(
                    Qt.ItemDataRole.UserRole, file.relative_path
                )
                size_item = make_item(
                    format_bytes(file.size_bytes),
                    sort_value=file.size_bytes,
                    align=ALIGN_RIGHT,
                    tooltip=translate("{0} 字节").format(
                        f"{file.size_bytes:,}"
                    ),
                    color=theme.TEXT_SECONDARY,
                )
                size_item.setFont(theme.mono_font(11))
                table.setItem(row, 0, path_item)
                table.setItem(row, 1, size_item)
        finally:
            table.blockSignals(False)
        table.clearSelection()
        self.dataset_files_count.setText(str(len(entry.files)))
        self._resize_dataset_files_table()
        self.dataset_delete_file_btn.setEnabled(False)

    def _resize_dataset_files_table(self) -> None:
        rows = self.dataset_files_table.rowCount()
        if rows <= 0:
            self.dataset_files_table.hide()
            return
        header_height = (
            self.dataset_files_table.horizontalHeader().sizeHint().height()
        )
        height = header_height + rows * 32 + 4
        self.dataset_files_table.setFixedHeight(min(max(height, 70), 252))
        self.dataset_files_table.show()

    def _on_dataset_file_selection_changed(self) -> None:
        self.dataset_delete_file_btn.setEnabled(
            not self._deleting and self._selected_dataset_file() is not None
        )

    def _copy_datasets_dir(self) -> None:
        QApplication.clipboard().setText(str(self._datasets_dir))

    def _open_datasets_dir(self) -> None:
        folder = self._datasets_dir
        if self._dataset_snapshot is not None:
            folder = self._dataset_snapshot.cache_dir
        if not folder.is_dir():
            folder = folder.parent
        if folder.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _copy_dataset_path(self) -> None:
        entry = self._selected_dataset_entry()
        if entry is not None:
            QApplication.clipboard().setText(str(entry.cache_path))

    def _open_dataset_folder(self) -> None:
        entry = self._selected_dataset_entry()
        if entry is not None and entry.cache_path.is_dir():
            QDesktopServices.openUrl(
                QUrl.fromLocalFile(str(entry.cache_path))
            )

    def _show_dataset_context_menu(self, position) -> None:
        row = self.dataset_table.rowAt(position.y())
        if row >= 0:
            self.dataset_table.selectRow(row)
        entry = self._selected_dataset_entry()
        if entry is None:
            return
        menu = QMenu(self)
        copy_path = menu.addAction("复制缓存路径")
        copy_path.triggered.connect(self._copy_dataset_path)
        open_folder = menu.addAction("打开缓存目录")
        open_folder.setEnabled(entry.cache_path.is_dir())
        open_folder.triggered.connect(self._open_dataset_folder)
        menu.addSeparator()
        delete_entry = menu.addAction("删除整个缓存项…")
        delete_entry.setEnabled(not self._deleting)
        delete_entry.triggered.connect(self._confirm_delete_dataset_entry)
        menu.exec(self.dataset_table.viewport().mapToGlobal(position))

    def _apply_dataset_action_note(
        self, text: str, *, error: bool = False
    ) -> None:
        self.dataset_action_note.setText(text)
        self.dataset_action_note.setToolTip(text)
        self._set_note_style(
            self.dataset_action_note, "RED" if error else "GREEN"
        )
        self.dataset_action_note.show()

    def _set_dataset_action_note_state(
        self, renderer: Callable[[], str], *, error: bool = False
    ) -> None:
        self._dataset_action_note_renderer = renderer
        self._dataset_action_note_error = bool(error)
        self._apply_dataset_action_note(renderer(), error=error)

    def _refresh_dataset_action_note_language_texts(self) -> None:
        renderer = getattr(self, "_dataset_action_note_renderer", None)
        if renderer is None or self.dataset_action_note.isHidden():
            return
        self._apply_dataset_action_note(
            renderer(),
            error=getattr(self, "_dataset_action_note_error", False),
        )

    def _confirm_delete_dataset_entry(self) -> None:
        entry = self._selected_dataset_entry()
        if entry is None or self._deleting:
            return
        message = translate(
            "确定删除这个 datasets 缓存项吗？\n\n"
            "{0}\n构建器：{1} · 版本：{2} · 指纹：{3}\n"
            "将移除 {4} 个文件，释放约 {5}。\n\n此操作不可恢复。"
        ).format(
            self._dataset_display(entry),
            entry.builder_name,
            entry.version,
            entry.short_fingerprint,
            entry.file_count,
            format_bytes(entry.size_bytes),
        )
        answer = QMessageBox.question(
            self,
            "删除 datasets 缓存项",
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._start_delete("dataset_entry", (entry.entry_id,))

    def _confirm_delete_dataset_file(self) -> None:
        entry = self._selected_dataset_entry()
        file = self._selected_dataset_file()
        if entry is None or file is None or self._deleting:
            return
        message = translate(
            "确定删除这个 datasets 缓存文件吗？\n\n"
            "{0}\n大小：{1} · 缓存项：{2}\n\n"
            "删除单个文件可能导致该缓存项不完整，下次加载时需要重新生成。"
            "此操作不可恢复。"
        ).format(
            file.relative_path,
            format_bytes(file.size_bytes),
            self._dataset_display(entry),
        )
        answer = QMessageBox.question(
            self,
            "删除 datasets 缓存文件",
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._start_delete(
            "dataset_file", (entry.entry_id, file.relative_path)
        )

    # --------------------------------------------------------- online search
    def _on_online_search_requested(self) -> None:
        self.search_online(manual=True)

    def _on_online_filter_changed(self, *_args) -> None:
        """Re-run the search immediately when kind / task filters change."""
        self.search_online(manual=True)

    def search_online(self, manual: bool = True) -> None:
        if self._online_searching:
            self._online_pending = True
            return
        self._save_preferences()
        query = self.online_search.text().strip()
        kind = str(self.kind_combo.currentData() or "all")
        task_filter = str(self.task_combo.currentData() or "")
        token = self.token_edit.text().strip() or None
        self._online_searching = True
        self._online_request_id += 1
        request_id = self._online_request_id
        self._online_request_meta[request_id] = (query, kind, task_filter)
        self._online_note_mode = "searching"
        self._online_searching_meta = (query, kind, task_filter)
        self._update_online_controls()
        self._set_note_style(self.online_note, "TEXT_MUTED")
        text = _online_searching_text(query, task_filter)
        self.online_note.setText(text)
        self.online_note.setToolTip(text)
        worker = _HFSearchTask(
            request_id, query, kind, token, task=task_filter
        )
        worker.signals.done.connect(self._on_online_search_done)
        self._online_tasks[request_id] = worker
        QThreadPool.globalInstance().start(worker)

    @Slot(int, object)
    def _on_online_search_done(self, request_id: int, payload: object) -> None:
        self._online_tasks.pop(request_id, None)
        query, kind, task_filter = self._online_request_meta.pop(
            request_id, ("", "all", "")
        )
        if request_id != self._online_request_id:
            return
        self._online_searching = False
        if isinstance(payload, _TaskError):
            self._set_note_style(self.online_note, "AMBER")
            self._online_note_mode = "error"
            self._online_error_message = payload.message
            self._online_error_unknown = False
            message = _online_error_text(payload.message)
            self.online_note.setText(message)
            self.online_note.setToolTip(message)
            if not self._online_results:
                self.online_empty.setText(
                    translate("搜索失败，请检查网络或代理后重试")
                )
                self.online_empty.set_shown(True)
        elif isinstance(payload, (list, tuple)):
            results = [
                item for item in payload if isinstance(item, OnlineRepo)
            ]
            self._online_searched = True
            self._apply_online_results(
                results, query, kind, task_filter
            )
        else:
            self._set_note_style(self.online_note, "AMBER")
            self._online_note_mode = "error"
            self._online_error_message = ""
            self._online_error_unknown = True
            message = _online_error_text("", unknown=True)
            self.online_note.setText(message)
            self.online_note.setToolTip(message)
        self._update_online_controls()
        if self._online_pending:
            self._online_pending = False
            self.search_online(manual=False)

    def _apply_online_results(
        self,
        results: list[OnlineRepo],
        query: str,
        kind: str,
        task: str = "",
    ) -> None:
        """Apply search results (also used by offscreen tests)."""
        raw_models = sum(1 for repo in results if repo.repo_type == "model")
        raw_datasets = sum(
            1 for repo in results if repo.repo_type == "dataset"
        )
        self._online_truncated = (
            (kind in ("all", "model") and raw_models >= ONLINE_FETCH_LIMIT)
            or (
                kind in ("all", "dataset")
                and raw_datasets >= ONLINE_FETCH_LIMIT
            )
        )
        if task:
            results = [
                repo for repo in results if repo_matches_task(repo, task)
            ]
        self._online_results = list(results)
        self._online_page = 0
        self._online_note_mode = "results"
        self._online_results_query = query
        self._online_results_task = task
        self._online_error_message = ""
        self._online_error_unknown = False
        summary = _online_results_summary(
            query, task, self._online_results, self._online_truncated
        )
        self._set_note_style(self.online_note, "TEXT_MUTED")
        self.online_note.setText(summary)
        self.online_note.setToolTip(summary)
        self._online_searched = True
        self._rebuild_online_table(preferred_key=self._selected_online_key)
        if not results:
            self.online_empty.setText(
                translate("没有找到匹配的在线仓库")
                if (query or task)
                else translate("没有找到在线仓库")
            )
            self.online_empty.set_shown(True)
        self._update_online_controls()

    def _refresh_online_language_texts(self) -> None:
        mode = getattr(self, "_online_note_mode", "help")
        if mode == "searching" and self._online_searching_meta:
            query, _kind, task = self._online_searching_meta
            text = _online_searching_text(query, task)
            self._set_note_style(self.online_note, "TEXT_MUTED")
            self.online_note.setText(text)
            self.online_note.setToolTip(text)
        elif mode == "error":
            text = _online_error_text(
                self._online_error_message,
                unknown=self._online_error_unknown,
            )
            self._set_note_style(self.online_note, "AMBER")
            self.online_note.setText(text)
            self.online_note.setToolTip(text)
            if not self._online_results:
                self.online_empty.setText(
                    translate("搜索失败，请检查网络或代理后重试")
                )
                self.online_empty.set_shown(True)
        elif mode == "results":
            summary = _online_results_summary(
                self._online_results_query, self._online_results_task,
                self._online_results, self._online_truncated,
            )
            self._set_note_style(self.online_note, "TEXT_MUTED")
            self.online_note.setText(summary)
            self.online_note.setToolTip(summary)
            if not self._online_results:
                self.online_empty.setText(
                    translate("没有找到匹配的在线仓库")
                    if (self._online_results_query or self._online_results_task)
                    else translate("没有找到在线仓库")
                )
                self.online_empty.set_shown(True)
            else:
                self.online_empty.set_shown(False)
        else:
            self.online_note.setText(ONLINE_HELP)
            self.online_note.setToolTip("")

    def _online_page_count(self) -> int:
        return max(
            1,
            (len(self._online_results) + ONLINE_PAGE_SIZE - 1)
            // ONLINE_PAGE_SIZE,
        )

    def _update_online_pager(self) -> None:
        pages = self._online_page_count()
        page = min(max(0, self._online_page), pages - 1)
        total = len(self._online_results)
        text = f"第 {page + 1} / {pages} 页 · 每页 {ONLINE_PAGE_SIZE} 条"
        if total:
            text += f" · 共 {total} 个结果"
        if self._online_truncated:
            text += " · 可缩小搜索范围查看更多"
        self.online_page_label.setText(text)
        self.online_prev_btn.setEnabled(page > 0)
        self.online_next_btn.setEnabled(page + 1 < pages)

    def _show_prev_online_page(self) -> None:
        if self._online_page > 0:
            self._online_page -= 1
            self._rebuild_online_table(preferred_key=None)

    def _show_next_online_page(self) -> None:
        if self._online_page + 1 < self._online_page_count():
            self._online_page += 1
            self._rebuild_online_table(preferred_key=None)

    def _rebuild_online_table(
        self,
        *_args,
        preferred_key: tuple[str, str] | None = None,
    ) -> None:
        if preferred_key is None:
            preferred_key = self._selected_online_key
        results = self._online_results
        pages = self._online_page_count()
        self._online_page = min(max(0, self._online_page), pages - 1)
        start = self._online_page * ONLINE_PAGE_SIZE
        page_results = results[start:start + ONLINE_PAGE_SIZE]
        table = self.online_table
        header = table.horizontalHeader()
        sort_column = header.sortIndicatorSection()
        sort_order = header.sortIndicatorOrder()
        table.blockSignals(True)
        try:
            table.setSortingEnabled(False)
            table.setRowCount(0)
            table.setRowCount(len(page_results))
            for row, repo in enumerate(page_results):
                self._fill_online_row(row, repo)
            table.setSortingEnabled(True)
            if sort_column >= 0:
                table.sortItems(sort_column, sort_order)
        finally:
            table.blockSignals(False)

        if results:
            self.online_empty.set_shown(False)
        else:
            self.online_empty.setText(
                "没有找到匹配的在线仓库"
                if self._online_searched
                else "搜索以查找在线模型与数据集"
            )
            self.online_empty.set_shown(True)

        keys = {repo.key for repo in page_results}
        target = preferred_key if preferred_key in keys else None
        if target is None and page_results:
            target = page_results[0].key
        if target is not None:
            self._select_online_key(target)
        else:
            self._selected_online_key = None
            table.clearSelection()
            self._clear_online_detail()
        self._update_online_pager()

    def _fill_online_row(self, row: int, repo: OnlineRepo) -> None:
        token = self._token_for(repo.repo_type, repo.repo_id)
        repo_url = hf_repo_url(repo.repo_id, repo.repo_type)
        author_text = repo.author or translate("未知作者")
        size_value_text = (
            format_bytes(repo.size_bytes)
            if repo.size_bytes is not None else translate("未知")
        )
        repo_item = make_item(
            repo.repo_id,
            sort_value=repo.repo_id.lower(),
            align=ALIGN_LEFT,
            tooltip="\n".join([
                repo.repo_id,
                author_text,
                key_value(translate("原链接"), repo_url),
                key_value(translate("大小"), size_value_text),
            ]),
        )
        font = repo_item.font()
        font.setBold(True)
        repo_item.setFont(font)
        repo_item.setData(Qt.ItemDataRole.UserRole, token)

        online_type_display = translate(repo.type_label)
        type_item = make_item(
            online_type_display,
            sort_value=repo.type_label,
            align=ALIGN_CENTER,
            tooltip=parenthetical(online_type_display, repo.repo_type),
        )
        size_text = "—"
        size_tip = "Hub 未返回仓库大小"
        if repo.size_bytes is not None:
            size_text = f"{'≈ ' if repo.size_estimated else ''}{format_bytes(repo.size_bytes)}"
            if repo.size_estimated:
                size_tip = (
                    f"约 {repo.size_bytes:,} 字节：根据 Hub 返回的权重文件信息"
                    "估算，实际下载可能包含更多文件"
                )
            elif repo.repo_type == "dataset":
                size_tip = (
                    f"{repo.size_bytes:,} 字节（Hub 返回的数据集主文件大小）"
                )
            else:
                size_tip = (
                    f"{repo.size_bytes:,} 字节（HuggingFace Hub 仓库大小）"
                )
        size_item = make_item(
            size_text,
            sort_value=(
                repo.size_bytes if repo.size_bytes is not None else -1
            ),
            align=ALIGN_RIGHT,
            color=theme.TEXT_SECONDARY,
            tooltip=size_tip,
        )
        downloads_item = make_item(
            f"{repo.downloads:,}",
            sort_value=repo.downloads,
            align=ALIGN_RIGHT,
            color=theme.TEXT_SECONDARY,
            tooltip=f"{repo.downloads:,} 次下载",
        )
        likes_item = make_item(
            f"{repo.likes:,}",
            sort_value=repo.likes,
            align=ALIGN_RIGHT,
            color=theme.TEXT_SECONDARY,
            tooltip=f"{repo.likes:,} 个喜欢",
        )
        tags_text = repo_tag_summary(repo) or "—"
        tags_tip = " · ".join(repo.tags) if repo.tags else tags_text
        tags_item = make_item(
            tags_text,
            sort_value=tags_text.lower(),
            align=ALIGN_LEFT,
            color=theme.TEXT_SECONDARY,
            tooltip=tags_tip,
        )
        full_updated = format_timestamp(repo.last_modified)
        updated_item = make_item(
            full_updated,
            sort_value=repo.last_modified or 0.0,
            align=ALIGN_LEFT,
            color=theme.TEXT_SECONDARY,
            tooltip=f"最近修改：{full_updated}",
        )
        for item in (size_item, downloads_item, likes_item, updated_item):
            item.setFont(theme.mono_font(11))
        self.online_table.setItem(row, 0, repo_item)
        self.online_table.setItem(row, 1, type_item)
        self.online_table.setItem(row, 2, size_item)
        self.online_table.setItem(row, 3, downloads_item)
        self.online_table.setItem(row, 4, likes_item)
        self.online_table.setItem(row, 5, tags_item)
        self.online_table.setItem(row, 6, updated_item)

    def _select_online_key(self, key: tuple[str, str]) -> None:
        token = self._token_for(key[0], key[1])
        for row in range(self.online_table.rowCount()):
            cell = self.online_table.item(row, 0)
            if cell is not None and cell.data(Qt.ItemDataRole.UserRole) == token:
                self.online_table.selectRow(row)
                return

    def _selected_online_repo(self) -> OnlineRepo | None:
        row = self.online_table.currentRow()
        if row < 0:
            return None
        cell = self.online_table.item(row, 0)
        if cell is None:
            return None
        token = cell.data(Qt.ItemDataRole.UserRole)
        if not isinstance(token, str):
            return None
        return next(
            (
                repo for repo in self._online_results
                if self._token_for(repo.repo_type, repo.repo_id) == token
            ),
            None,
        )

    def _on_online_selection_changed(self) -> None:
        repo = self._selected_online_repo()
        if repo is None:
            self._selected_online_key = None
            self._clear_online_detail()
            return
        self._selected_online_key = repo.key
        self._render_online_detail(repo)

    def _copy_online_link(self) -> None:
        repo = self._selected_online_repo()
        if repo is not None:
            url = hf_repo_url(repo.repo_id, repo.repo_type)
            if url:
                QApplication.clipboard().setText(url)

    def _open_online_link(self) -> None:
        repo = self._selected_online_repo()
        if repo is not None:
            url = hf_repo_url(repo.repo_id, repo.repo_type)
            if url:
                QDesktopServices.openUrl(QUrl(url))

    def _clear_online_detail(self) -> None:
        self.online_title.setText("选择一个在线仓库")
        self.online_subtitle.setText("从左侧搜索结果选择仓库以下载")
        self.online_avatar.setText("H")
        self.online_avatar.setStyleSheet(_avatar_style("unknown"))
        self.online_badges.setText("")
        for widget in self.online_meta_labels.values():
            widget.setText("—")
            widget.setToolTip("")
        self.online_tags.setText("—")
        self.online_tags.setToolTip("")
        self.online_link_box.clear()
        self.online_link_box.setToolTip("")
        self.online_link_copy_btn.setEnabled(False)
        self.online_link_open_btn.setEnabled(False)
        self._update_online_controls()

    def _render_online_detail(self, repo: OnlineRepo) -> None:
        online_type_display = translate(repo.type_label)
        self.online_title.setText(repo.repo_id)
        self.online_subtitle.setText(
            f"{online_type_display} · "
            f"{repo.author or translate('未知作者')}"
        )
        self.online_avatar.setText(repo.avatar)
        self.online_avatar.setStyleSheet(_avatar_style(repo.repo_type))

        snapshot = self._snapshot
        cached = snapshot is not None and repo.key in snapshot.cached_keys()
        badges = [
            _type_badge(online_type_display, repo.repo_type),
            _badge(
                translate("已缓存") if cached else translate("未缓存"),
                theme.source_color("GREEN" if cached else "SLATE"),
            ),
        ]
        if repo.gated:
            badges.append(
                _badge(translate("受限"), theme.source_color("AMBER"))
            )
        if repo.private:
            badges.append(
                _badge(translate("私有"), theme.source_color("RED"))
            )
        self.online_badges.setText(" ".join(badges))

        values = {
            "作者": repo.author or "—",
            "最近修改": format_timestamp(repo.last_modified),
            "下载量": f"{repo.downloads:,}",
            "喜欢": f"{repo.likes:,}",
            "大小": (
                f"{'≈ ' if repo.size_estimated else ''}"
                f"{format_bytes(repo.size_bytes)}"
                if repo.size_bytes is not None
                else "—"
            ),
        }
        for key, text in values.items():
            _set_text(self.online_meta_labels[key], text)
        size_tip = ""
        if repo.size_bytes is not None:
            if repo.size_estimated:
                size_tip = (
                    "根据 Hub 返回的权重文件信息估算，"
                    "实际下载可能包含更多文件。"
                )
            elif repo.repo_type == "dataset":
                size_tip = "Hub 返回的数据集主文件大小。"
            else:
                size_tip = "HuggingFace Hub 返回的仓库大小。"
        self.online_meta_labels["大小"].setToolTip(size_tip)

        tags = repo_tag_summary(repo, max_tags=8) or "—"
        self.online_tags.setText(tags)
        if repo.tags:
            self.online_tags.setToolTip(" · ".join(repo.tags))
        elif repo.pipeline_tag:
            self.online_tags.setToolTip(repo.pipeline_tag)
        else:
            self.online_tags.setToolTip("")

        repo_url = hf_repo_url(repo.repo_id, repo.repo_type)
        self.online_link_box.setText(repo_url)
        self.online_link_box.setToolTip(repo_url)
        self.online_link_box.setCursorPosition(0)
        self.online_link_copy_btn.setEnabled(bool(repo_url))
        self.online_link_open_btn.setEnabled(bool(repo_url))
        self._update_online_controls()

    def _update_online_controls(self) -> None:
        has_repo = self._selected_online_repo() is not None
        self.download_btn.setEnabled(has_repo and not self._downloading)
        self.cancel_download_btn.setEnabled(self._downloading)
        self.search_btn.setEnabled(not self._online_searching)
        self.search_btn.setText("搜索中…" if self._online_searching else "搜索")
        self._update_online_pager()

    # ------------------------------------------------------------ downloading
    def _set_download_status_state(
        self, renderer: Callable[[], str], token: str
    ) -> None:
        self._download_status_renderer = renderer
        self._download_status_token = token
        self._apply_download_status()

    def _apply_download_status(self) -> None:
        renderer = getattr(self, "_download_status_renderer", None)
        if renderer is None:
            return
        token = getattr(self, "_download_status_token", "TEXT_SECONDARY")
        if token:
            self._set_note_style(self.download_status, token)
        text = renderer()
        self.download_status.setText(text)
        self.download_status.setToolTip(text)

    def _refresh_download_language_texts(self) -> None:
        if getattr(self, "_download_status_renderer", None) is not None:
            self._apply_download_status()
        done_path = getattr(self, "_download_done_path", None)
        if done_path and not self.download_path_label.isHidden():
            self.download_path_label.setText(
                translate("缓存位置：") + done_path
            )

    def _start_download(self) -> None:
        repo = self._selected_online_repo()
        if repo is None or self._downloading:
            return
        self._save_preferences()
        revision = self.revision_edit.text().strip() or "main"
        if self.revision_edit.text().strip() != revision:
            self.revision_edit.setText(revision)
        patterns = self.patterns_edit.text().strip() or None
        token = self.token_edit.text().strip() or None
        self._downloading = True
        self._download_request_id += 1
        request_id = self._download_request_id
        self._download_repo_id = repo.repo_id
        cancel_event = threading.Event()
        self._download_cancel = cancel_event
        self._set_download_status_state(
            lambda rid=repo.repo_id: translate(
                "正在准备下载 {0}…"
            ).format(rid),
            "TEXT_SECONDARY",
        )
        self._download_done_path = None
        self.download_path_label.hide()
        self.download_path_label.setText("")
        self.download_progress.setRange(0, 0)
        self.download_progress.setValue(0)
        self._update_online_controls()

        task = _HFDownloadTask(
            request_id,
            repo_id=repo.repo_id,
            repo_type=repo.repo_type,
            cache_dir=self._cache_dir,
            revision=revision,
            allow_patterns=patterns,
            token=token,
            cancel_event=cancel_event,
        )
        task.signals.progress.connect(self._on_download_progress)
        task.signals.done.connect(self._on_download_done)
        self._download_task = task
        QThreadPool.globalInstance().start(task)

    def _cancel_download(self) -> None:
        if not self._downloading or self._download_cancel is None:
            return
        self._download_cancel.set()
        self.cancel_download_btn.setEnabled(False)
        self._set_download_status_state(
            lambda: translate("正在取消下载…（等待当前分块结束）"),
            "AMBER",
        )

    @Slot(int, object)
    def _on_download_progress(self, request_id: int, payload: object) -> None:
        if request_id != self._download_request_id or not self._downloading:
            return
        if not isinstance(payload, DownloadProgress):
            return
        if payload.phase == "planning":
            self.download_progress.setRange(0, 0)
            self._set_download_status_state(
                lambda rid=payload.repo_id: translate(
                    "正在获取 {0} 的文件列表…"
                ).format(rid),
                "TEXT_SECONDARY",
            )
            return
        percent = payload.percent
        if payload.bytes_total > 0 or payload.files_total > 0:
            self.download_progress.setRange(0, 100)
            self.download_progress.setValue(int(percent or 0))
        else:
            self.download_progress.setRange(0, 0)
        if (
            payload.files_needed == 0 and payload.files_total > 0
            and payload.bytes_done >= payload.bytes_total
        ):
            self._set_download_status_state(
                lambda rid=payload.repo_id: translate(
                    "文件均已在本地缓存，正在校验 {0}…"
                ).format(rid),
                "TEXT_SECONDARY",
            )
        elif payload.bytes_total > 0:
            done_text = format_bytes(payload.bytes_done)
            total_text = format_bytes(payload.bytes_total)
            self._set_download_status_state(
                lambda rid=payload.repo_id, done=done_text,
                total=total_text, fd=payload.files_done,
                ft=payload.files_total, need=payload.files_needed: translate(
                    "正在下载 {0} · {1} / {2} · 文件 {3}/{4} · 需下载 {5} 个"
                ).format(rid, done, total, fd, ft, need),
                "TEXT_SECONDARY",
            )
        else:
            self._set_download_status_state(
                lambda rid=payload.repo_id, fd=payload.files_done,
                ft=payload.files_total: translate(
                    "正在下载 {0} · 文件 {1}/{2}"
                ).format(rid, fd, ft),
                "TEXT_SECONDARY",
            )

    @Slot(int, object)
    def _on_download_done(self, request_id: int, payload: object) -> None:
        if request_id != self._download_request_id:
            return
        self._downloading = False
        self._download_cancel = None
        self._download_task = None
        repo_id = getattr(self, "_download_repo_id", "")

        if isinstance(payload, DownloadResult):
            self.download_progress.setRange(0, 100)
            self.download_progress.setValue(100)
            if payload.files_needed == 0:
                self._set_download_status_state(
                    lambda rid=payload.repo_id,
                    total=payload.files_total: translate(
                        "下载完成：{0} 已是最新（{1} 个文件均已在本地缓存）"
                    ).format(rid, total),
                    "GREEN",
                )
            else:
                bytes_text = format_bytes(payload.bytes_downloaded)
                self._set_download_status_state(
                    lambda rid=payload.repo_id,
                    total=payload.files_total,
                    needed=payload.files_needed,
                    sz=bytes_text: translate(
                        "下载完成：{0} · {1} 个文件（{2} 个已下载，{3}）"
                    ).format(rid, total, needed, sz),
                    "GREEN",
                )
            self._download_done_path = payload.path
            self.download_path_label.setText(
                translate("缓存位置：") + payload.path
            )
            self.download_path_label.setToolTip(payload.path)
            self.download_path_label.show()
            downloaded_text = format_bytes(payload.bytes_downloaded)
            self._set_action_note_state(
                lambda rid=payload.repo_id,
                needed=payload.files_needed,
                sz=downloaded_text: translate(
                    "已下载 / 更新 {0}：{1} 个文件，{2}"
                ).format(rid, needed, sz),
                error=False,
            )
            self._update_online_controls()
            self.refresh_cache(manual=False)
            return

        self._download_done_path = None
        self.download_path_label.hide()
        if isinstance(payload, _TaskError):
            if payload.cancelled:
                self.download_progress.setRange(0, 100)
                self._set_download_status_state(
                    lambda rid=repo_id: translate(
                        "已取消下载 {0}；未完成的临时文件可在「本地缓存」页清理。"
                    ).format(rid),
                    "AMBER",
                )
            else:
                self.download_progress.setRange(0, 100)
                self.download_progress.setValue(0)
                error_message = payload.message
                self._set_download_status_state(
                    lambda msg=error_message: translate(
                        "下载失败：{0}"
                    ).format(_hf_message_text(msg)),
                    "RED",
                )
        else:
            self.download_progress.setRange(0, 100)
            self.download_progress.setValue(0)
            self._set_download_status_state(
                lambda: translate("下载失败：返回了未知结果"), "RED"
            )
        self._update_online_controls()

    def shutdown(self) -> None:
        """Best-effort cancellation hook used when the app closes."""
        if self._download_cancel is not None:
            self._download_cancel.set()


if __name__ == "__main__":
    import sys

    app = QApplication(sys.argv)
    widget = HFCacheMonitorWidget()
    widget.resize(1200, 760)
    widget.show()
    sys.exit(app.exec())

