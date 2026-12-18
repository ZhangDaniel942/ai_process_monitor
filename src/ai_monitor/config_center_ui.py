"""macOS Configuration Center UI widget."""

from __future__ import annotations

import html
import os
import re
import stat
import time
from pathlib import Path
from urllib.parse import quote, unquote

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import (
    QColor, QFont, QSyntaxHighlighter, QTextCharFormat, QTextCursor,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton,
    QSplitter, QTabWidget, QTableWidget, QTableWidgetItem, QTextBrowser,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .config_center import (
    ConfigAnalysis, ConfigEntry, ConfigHistoryStore, ConfigVersion,
    analyze_entry, analyze_workspace, default_store_dir, detect_format,
    display_content, discover_configs, format_mode, format_size, format_time,
    infer_change_source, make_diff, read_bytes_limited, redact_text,
    restore_version, should_mask_path, write_file_atomic,
)
from .theme import (
    ACCENT, ACCENT_SOFT, AMBER, BLUE, GREEN, RED, SLATE, TEXT,
    TEXT_MUTED, TEXT_SECONDARY, VIOLET, category_color, mono_font,
)
from .widgets import ALIGN_LEFT, ALIGN_RIGHT, MetricCard

CATEGORY_ORDER = [
    "AI 工具配置",
    "Shell 环境配置",
    "开发环境配置",
    "Python 环境配置",
    "网络与代理配置",
    "应用程序配置",
]


# --------------------------------------------------------------------------
# Syntax highlighting
# --------------------------------------------------------------------------

def _fmt(color: str, *, bold: bool = False, italic: bool = False) -> QTextCharFormat:
    f = QTextCharFormat()
    f.setForeground(QColor(color))
    if bold:
        f.setFontWeight(QFont.Weight.Bold)
    if italic:
        f.setFontItalic(True)
    return f


class ConfigHighlighter(QSyntaxHighlighter):
    """Lightweight regex highlighter for common config formats."""

    def __init__(self, document, fmt: str):
        super().__init__(document)
        self.rules: list[tuple[re.Pattern, QTextCharFormat]] = []
        self._build(fmt)

    def _add(self, pattern: str, color: str, *, flags=0, bold=False, italic=False):
        self.rules.append((re.compile(pattern, flags), _fmt(color, bold=bold, italic=italic)))

    def _build(self, fmt: str) -> None:
        comment = _fmt("#94A3B8", italic=True)
        string = _fmt("#059669")
        number = _fmt("#D97706")
        keyword = _fmt("#1D4ED8", bold=True)
        key = _fmt("#1D4ED8", bold=True)
        purple = _fmt("#7C3AED")
        base = fmt.lower()
        if base in {"json", "jsonc"}:
            self._add(r'"(?:\\.|[^"\\])*"(?=\s*:)', "#1D4ED8", bold=True)
            self._add(r'"(?:\\.|[^"\\])*"', "#059669")
            self._add(r"-?\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b", "#D97706")
            self._add(r"\b(?:true|false|null)\b", "#7C3AED")
            if base == "jsonc":
                self.rules.append((re.compile(r"//.*"), comment))
                self.rules.append((re.compile(r"/\*.*?\*/"), comment))
        elif base in {"toml", "ini", "keyvalue", "gitconfig"}:
            self.rules.append((re.compile(r"[#;].*"), comment))
            self._add(r"^\s*\[[^\]]+\]", "#1D4ED8", bold=True)
            self._add(r"^\s*[\w.-]+\s*(?==|:)", "#1D4ED8", bold=True)
            self._add(r'"(?:\\.|[^"\\])*"', "#059669")
            self._add(r"'[^']*'", "#059669")
            self._add(r"-?\b\d+(?:\.\d+)?\b", "#D97706")
            self._add(r"\b(?:true|false)\b", "#7C3AED")
        elif base == "yaml":
            self.rules.append((re.compile(r"#.*"), comment))
            self._add(r"^\s*-\s*[\w.-]+\s*(?=:)", "#1D4ED8", bold=True)
            self._add(r"^\s*[\w.-]+\s*(?=:)", "#1D4ED8", bold=True)
            self._add(r'"(?:\\.|[^"\\])*"', "#059669")
            self._add(r"'[^']*'", "#059669")
            self._add(r"-?\b\d+(?:\.\d+)?\b", "#D97706")
            self._add(r"\b(?:true|false|null|yes|no)\b", "#7C3AED")
            self._add(r"^\s*-\s+", "#2563EB")
        elif base in {"shell", "ssh"}:
            self.rules.append((re.compile(r"#.*"), comment))
            self._add(r"\b(?:export|source|if|then|else|elif|fi|for|do|done|case|esac|"
                      r"function|alias|unalias|local|return|set|unset|typeset|readonly)\b",
                      "#1D4ED8", bold=True)
            self._add(r"\$\{?[A-Za-z_][A-Za-z0-9_]*\}?", "#7C3AED")
            self._add(r'"(?:\\.|[^"\\])*"', "#059669")
            self._add(r"'[^']*'", "#059669")
            self._add(r"-?\b\d+(?:\.\d+)?\b", "#D97706")
            if base == "ssh":
                self._add(r"^\s*(?:Host|HostName|User|Port|IdentityFile|ProxyJump|"
                          r"ForwardAgent|ServerAliveInterval|AddKeysToAgent)\b",
                          "#1D4ED8", bold=True)
        elif base == "markdown":
            self._add(r"^#{1,6}\s.*$", "#1D4ED8", bold=True)
            self._add(r"\*\*[^*]+\*\*", "#7C3AED", bold=True)
            self._add(r"`[^`]+`", "#059669")
            self._add(r"\[[^\]]+\]\([^)]+\)", "#7C3AED")
            self._add(r"^\s*[-*+]\s+", "#2563EB", bold=True)
            self._add(r"^```.*$", "#94A3B8", italic=True)
            self._add(r"^>\s+.*$", "#64748B", italic=True)
        elif base == "python":
            self.rules.append((re.compile(r"#.*"), comment))
            self._add(r"\b(?:def|class|import|from|as|if|elif|else|for|while|in|"
                      r"try|except|finally|with|return|yield|pass|lambda|None|True|False|"
                      r"and|or|not|is|async|await)\b", "#1D4ED8", bold=True)
            self._add(r'"""(?:.|\n)*?"""', "#059669")
            self._add(r"'''[^']*'''", "#059669")
            self._add(r'"(?:\\.|[^"\\])*"', "#059669")
            self._add(r"'[^']*'", "#059669")
            self._add(r"@\w+", "#7C3AED")
            self._add(r"^\s*#.*", "#94A3B8", italic=True)
        else:
            self.rules.append((re.compile(r"#.*"), comment))
            self._add(r"^\s*[\w.-]+\s*(?==|:)", "#1D4ED8", bold=True)
            self._add(r"\b(?:true|false|null)\b", "#7C3AED")

    def highlightBlock(self, text: str) -> None:
        for pattern, fmt in self.rules:
            for match in pattern.finditer(text):
                self.setFormat(match.start(), match.end() - match.start(), fmt)


# --------------------------------------------------------------------------
# Diff dialog
# --------------------------------------------------------------------------

class DiffDialog(QDialog):
    def __init__(self, title: str, old_text: str, new_text: str,
                 old_label: str = "历史版本", new_label: str = "当前内容",
                 parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(940, 640)
        layout = QVBoxLayout(self)
        diff = make_diff(old_text, new_text, old_label, new_label)
        view = QTextBrowser()
        view.setLineWrapMode(QTextBrowser.LineWrapMode.NoWrap)
        view.setStyleSheet(
            "QTextBrowser { background: #FBFCFE; border: 1px solid #E4E8F0; "
            "border-radius: 10px; padding: 8px; font-size: 12px; }"
        )
        if not diff.strip():
            html_text = (
                "<div style='color:#64748B; padding:16px;'>两段内容完全相同，没有差异。</div>"
            )
        else:
            rows: list[str] = []
            for line in diff.splitlines():
                escaped = html.escape(line).replace(" ", "&nbsp;")
                if line.startswith("+++") or line.startswith("---"):
                    style = "color:#475569;font-weight:700;"
                elif line.startswith("@@"):
                    style = "background:#EFF6FF;color:#1D4ED8;font-weight:700;"
                elif line.startswith("+"):
                    style = "background:#ECFDF5;color:#047857;"
                elif line.startswith("-"):
                    style = "background:#FEF2F2;color:#B91C1C;"
                else:
                    style = "color:#334155;"
                rows.append(f"<div style='{style}white-space:pre;font-family:Menlo,monospace;'>{escaped}</div>")
            html_text = "".join(rows)
        view.setHtml(html_text)
        layout.addWidget(view, 1)
        close = QPushButton("关闭")
        close.clicked.connect(self.accept)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(close)
        layout.addLayout(row)


# --------------------------------------------------------------------------
# Main Configuration Center widget
# --------------------------------------------------------------------------

class ConfigCenterWidget(QWidget):
    """Discover, monitor, inspect, edit, backup and restore config files."""

    def __init__(self, parent=None, store_dir: Path | None = None):
        super().__init__(parent)
        self.store = ConfigHistoryStore(store_dir)
        self._entries: dict[str, ConfigEntry] = {}
        self._deleted: dict[str, ConfigEntry] = {}
        self._snapshots: dict[str, dict] = {}
        self._cached_bytes: dict[str, bytes | None] = {}
        self._analyses: dict[str, ConfigAnalysis] = {}
        self._selected_path: str | None = None
        self._editing = False
        self._editing_original_sha = ""
        self._reveal_sensitive = False
        self._initial_scan_done = False
        self._tree_sig = None
        self._highlighter: ConfigHighlighter | None = None

        self._build_ui()
        self._timer = QTimer(self)
        self._timer.setInterval(2000)
        self._timer.timeout.connect(lambda: self.refresh_scan(manual=False))
        self._timer.start()
        QTimer.singleShot(150, lambda: self.refresh_scan(manual=False))

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 10, 0, 0)
        layout.setSpacing(12)

        cards = QHBoxLayout()
        cards.setSpacing(10)
        self.card_discovered = MetricCard(
            "已发现配置", accent=BLUE, unit="个", caption="按类别自动发现的配置文件",
        )
        self.card_monitored = MetricCard(
            "正在监控", accent=GREEN, unit="个", caption="自动检测新增 / 修改 / 删除",
        )
        self.card_recent_modified = MetricCard(
            "最近修改", accent=VIOLET, unit="个", caption="最近 24 小时更新过的配置",
        )
        self.card_unbacked = MetricCard(
            "尚未备份", accent=AMBER, unit="个", caption="尚未生成历史版本的配置",
        )
        self.card_risk = MetricCard(
            "有风险配置", accent=RED, unit="个", caption="语法 / 敏感 / 权限 / 重复问题",
        )
        self.card_changes = MetricCard(
            "最近变化", accent=SLATE, unit="次", caption="最近 24 小时配置变化",
        )
        for card in (self.card_discovered, self.card_monitored,
                     self.card_recent_modified, self.card_unbacked,
                     self.card_risk, self.card_changes):
            cards.addWidget(card, 1)
        layout.addLayout(cards)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        # ---- left: list panel
        left = QFrame()
        left.setObjectName("panel")
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(14, 12, 14, 12)
        left_layout.setSpacing(10)
        header = QHBoxLayout()
        header.setSpacing(8)
        title = QLabel("配置文件")
        title.setObjectName("panelTitle")
        hint = QLabel("自动监控 · 修改前备份 · 可回滚")
        hint.setObjectName("panelHint")
        header.addWidget(title)
        header.addSpacing(2)
        header.addWidget(hint)
        header.addStretch(1)
        self.scan_btn = QPushButton("重新扫描")
        self.scan_btn.setToolTip("立即重新发现并比对配置文件")
        self.scan_btn.clicked.connect(lambda: self.refresh_scan(manual=True))
        header.addWidget(self.scan_btn)
        left_layout.addLayout(header)

        self.search = QLineEdit()
        self.search.setObjectName("filterBox")
        self.search.setPlaceholderText("搜索配置文件名、路径或类别…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._rebuild_tree)
        left_layout.addWidget(self.search)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)
        self.status_filter = QComboBox()
        self.status_filter.addItems(["全部状态", "可编辑", "只读 / 敏感", "有风险", "未备份", "已删除"])
        self.status_filter.currentIndexChanged.connect(self._rebuild_tree)
        self.category_filter = QComboBox()
        self.category_filter.addItem("全部分类")
        for cat in CATEGORY_ORDER:
            self.category_filter.addItem(cat)
        self.category_filter.currentIndexChanged.connect(self._rebuild_tree)
        filter_row.addWidget(self.status_filter, 1)
        filter_row.addWidget(self.category_filter, 1)
        left_layout.addLayout(filter_row)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels(["配置文件", "状态", "最近修改"])
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setRootIsDecorated(True)
        self.tree.setIndentation(16)
        header_view = self.tree.header()
        header_view.setStretchLastSection(False)
        header_view.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header_view.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header_view.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        self.tree.setColumnWidth(1, 150)
        self.tree.setColumnWidth(2, 128)
        self.tree.itemSelectionChanged.connect(self._on_selection_changed)
        left_layout.addWidget(self.tree, 1)
        self.list_note = QLabel("")
        self.list_note.setObjectName("mutedNote")
        left_layout.addWidget(self.list_note)

        # ---- right: detail
        right = QFrame()
        right.setObjectName("panel")
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(16, 12, 16, 12)
        right_layout.setSpacing(10)

        head_row = QHBoxLayout()
        head_row.setSpacing(8)
        self.detail_title = QLabel("请选择一个配置文件")
        self.detail_title.setObjectName("panelTitle")
        self.detail_badges = QLabel("")
        self.detail_badges.setTextFormat(Qt.TextFormat.RichText)
        head_row.addWidget(self.detail_title)
        head_row.addWidget(self.detail_badges)
        head_row.addStretch(1)
        right_layout.addLayout(head_row)

        self.detail_path = QLabel("")
        self.detail_path.setObjectName("panelHint")
        self.detail_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        right_layout.addWidget(self.detail_path)

        meta_frame = QFrame()
        meta_frame.setObjectName("infoCard")
        meta_grid = QGridLayout(meta_frame)
        meta_grid.setContentsMargins(12, 9, 12, 9)
        meta_grid.setHorizontalSpacing(18)
        meta_grid.setVerticalSpacing(4)
        self.meta_labels: dict[str, QLabel] = {}
        fields = ["大小", "权限", "创建时间", "最后修改", "监控", "备份", "类别 / 格式"]
        for idx, name in enumerate(fields):
            lab = QLabel(name)
            lab.setObjectName("fieldLabel")
            val = QLabel("—")
            val.setObjectName("fieldValue")
            val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            row = idx // 2
            col = (idx % 2) * 2
            meta_grid.addWidget(lab, row, col)
            meta_grid.addWidget(val, row, col + 1)
            self.meta_labels[name] = val
        meta_grid.setColumnStretch(1, 1)
        meta_grid.setColumnStretch(3, 1)
        right_layout.addWidget(meta_frame)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.edit_btn = QPushButton("编辑")
        self.edit_btn.setToolTip("在软件内编辑此配置；保存前自动备份")
        self.edit_btn.clicked.connect(self._start_edit)
        self.save_btn = QPushButton("保存")
        self.save_btn.setObjectName("primaryButton")
        self.save_btn.setToolTip("保存修改（自动创建修改前备份）")
        self.save_btn.clicked.connect(self._save_edit)
        self.cancel_btn = QPushButton("取消")
        self.cancel_btn.clicked.connect(self._cancel_edit)
        self.backup_btn = QPushButton("备份当前版本")
        self.backup_btn.clicked.connect(self._manual_backup)
        self.diff_btn = QPushButton("与上次备份对比")
        self.diff_btn.clicked.connect(self._diff_latest)
        self.reveal_btn = QPushButton("显示敏感内容")
        self.reveal_btn.clicked.connect(self._toggle_reveal)
        for btn in (self.edit_btn, self.save_btn, self.cancel_btn,
                    self.backup_btn, self.diff_btn, self.reveal_btn):
            actions.addWidget(btn)
        actions.addStretch(1)
        right_layout.addLayout(actions)

        self.notice_label = QLabel("")
        self.notice_label.setObjectName("mutedNote")
        self.notice_label.setWordWrap(True)
        self.notice_label.hide()
        right_layout.addWidget(self.notice_label)

        self.detail_tabs = QTabWidget()
        # content
        content_tab = QWidget()
        content_layout = QVBoxLayout(content_tab)
        content_layout.setContentsMargins(0, 8, 0, 0)
        self.editor = QPlainTextEdit()
        self.editor.setReadOnly(True)
        self.editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.editor.setFont(mono_font(12))
        self.editor.setStyleSheet(
            "QPlainTextEdit { background: #FBFCFE; border: 1px solid #E4E8F0; "
            "border-radius: 10px; padding: 10px 12px; color: #1E293B; font-size: 12px; }"
        )
        content_layout.addWidget(self.editor, 1)
        self.detail_tabs.addTab(content_tab, "文件内容")
        # analysis
        self.analysis_view = QTextBrowser()
        self.analysis_view.setOpenLinks(False)
        self.analysis_view.anchorClicked.connect(self._on_analysis_link)
        self.analysis_view.setStyleSheet(
            "QTextBrowser { background: transparent; border: none; font-size: 12px; }"
        )
        self.detail_tabs.addTab(self.analysis_view, "分析")
        # history
        history_tab = QWidget()
        history_layout = QVBoxLayout(history_tab)
        history_layout.setContentsMargins(0, 8, 0, 0)
        history_layout.setSpacing(8)
        self.history_table = QTableWidget(0, 4)
        self.history_table.setHorizontalHeaderLabels(["时间", "原因", "大小", "来源"])
        self.history_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.history_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.history_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.history_table.verticalHeader().setVisible(False)
        self.history_table.verticalHeader().setDefaultSectionSize(34)
        hh = self.history_table.horizontalHeader()
        hh.setStretchLastSection(True)
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        self.history_table.setColumnWidth(0, 150)
        self.history_table.setColumnWidth(1, 200)
        self.history_table.setColumnWidth(2, 84)
        self.history_table.itemSelectionChanged.connect(self._update_history_buttons)
        history_layout.addWidget(self.history_table, 1)
        h_actions = QHBoxLayout()
        h_actions.setSpacing(6)
        self.restore_btn = QPushButton("恢复此版本")
        self.restore_btn.setToolTip("用所选历史版本覆盖当前文件（恢复前会再次备份当前内容）")
        self.restore_btn.clicked.connect(self._restore_selected_version)
        self.compare_ver_btn = QPushButton("与当前内容对比")
        self.compare_ver_btn.clicked.connect(self._compare_selected_version)
        self.cleanup_btn = QPushButton("清理旧备份")
        self.cleanup_btn.setToolTip("每个文件保留最近 20 个版本，90 天前的版本会被清理")
        self.cleanup_btn.clicked.connect(self._cleanup_backups)
        for btn in (self.restore_btn, self.compare_ver_btn, self.cleanup_btn):
            h_actions.addWidget(btn)
        h_actions.addStretch(1)
        history_layout.addLayout(h_actions)
        self.detail_tabs.addTab(history_tab, "历史版本")
        # events
        events_tab = QWidget()
        events_layout = QVBoxLayout(events_tab)
        events_layout.setContentsMargins(0, 8, 0, 0)
        self.events_table = QTableWidget(0, 4)
        self.events_table.setHorizontalHeaderLabels(["时间", "配置文件", "变化", "来源 / 说明"])
        self.events_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.events_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.events_table.verticalHeader().setVisible(False)
        self.events_table.verticalHeader().setDefaultSectionSize(32)
        eh = self.events_table.horizontalHeader()
        eh.setStretchLastSection(True)
        eh.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        eh.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        eh.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        self.events_table.setColumnWidth(0, 150)
        self.events_table.setColumnWidth(1, 280)
        self.events_table.setColumnWidth(2, 100)
        events_layout.addWidget(self.events_table, 1)
        self.detail_tabs.addTab(events_tab, "变更记录")
        right_layout.addWidget(self.detail_tabs, 1)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([430, 1100])
        layout.addWidget(splitter, 1)

    # ------------------------------------------------------------------ scanning
    def _snapshot_of(self, path: str) -> dict:
        try:
            st = os.stat(path)
            content, _err = read_bytes_limited(Path(path))
            if content is not None and b"\x00" in content[:4096]:
                content = None
            if content is not None:
                import hashlib
                sha = hashlib.sha256(content).hexdigest()
            else:
                sha = f"meta:{st.st_size}:{st.st_mtime_ns}"
            return {"exists": True, "mtime": st.st_mtime, "mtime_ns": st.st_mtime_ns,
                    "size": st.st_size, "mode": stat.S_IMODE(st.st_mode), "sha": sha}
        except OSError:
            return {"exists": False}

    def refresh_scan(self, manual: bool = False, force: bool = False) -> None:
        if self._editing:
            return
        try:
            discovered = discover_configs()
        except Exception as exc:
            self.list_note.setText(f"扫描失败：{exc}")
            return
        current = {e.path: e for e in discovered}
        first = not self._initial_scan_done
        events_added = False
        previous_paths = set(self._entries)

        # Detect deletions of previously tracked existing files
        for path, snap in list(self._snapshots.items()):
            if snap.get("exists") and path not in current:
                old_entry = self._entries.get(path)
                old_bytes = self._cached_bytes.get(path)
                if old_entry is not None:
                    if old_bytes is not None:
                        self.store.backup(
                            path, old_bytes, reason="文件删除前自动备份",
                            source="监控检测", mode=old_entry.mode, deleted=True,
                        )
                    deleted_entry = ConfigEntry(
                        path=old_entry.path, name=old_entry.name,
                        category=old_entry.category, fmt=old_entry.fmt,
                        exists=False, deleted=True, editable=False,
                        read_only=True, generated=old_entry.generated,
                        sensitive=old_entry.sensitive, size=old_entry.size,
                        ctime=old_entry.ctime, mtime=old_entry.mtime,
                        mode=old_entry.mode, sha256=old_entry.sha256,
                        content=old_bytes, binary=old_entry.binary,
                        analysis=analyze_entry(old_entry),
                    )
                    self._deleted[path] = deleted_entry
                    self.store.add_event(path, "删除配置", "监控检测", "文件已从磁盘删除，可从历史版本恢复")
                    events_added = True
                self._snapshots[path] = {"exists": False}
                self._cached_bytes.pop(path, None)

        # Detect new / modified / restored files
        for path, entry in current.items():
            snap = self._snapshot_of(path)
            prev = self._snapshots.get(path)
            content_bytes = entry.content
            new_bytes = content_bytes
            if prev is None:
                if path in self._deleted:
                    self._deleted.pop(path, None)
                    self.store.add_event(path, "恢复文件", "监控检测", "配置文件重新出现")
                    events_added = True
                elif not first:
                    self.store.add_event(path, "新增配置", "监控检测", "发现新的配置文件")
                    events_added = True
            elif not prev.get("exists"):
                self._deleted.pop(path, None)
                self.store.add_event(path, "恢复文件", "监控检测", "配置文件重新出现")
                events_added = True
            else:
                changed_content = prev.get("sha") != snap.get("sha")
                changed_mode = prev.get("mode") != snap.get("mode")
                if changed_content:
                    old_bytes = self._cached_bytes.get(path)
                    if old_bytes is not None and old_bytes != new_bytes:
                        self.store.backup(
                            path, old_bytes, reason="外部修改前自动备份",
                            source="监控检测", mode=prev.get("mode", entry.mode),
                        )
                    source = infer_change_source(path)
                    self.store.add_event(path, "修改配置", source,
                                         f"内容发生变化（{format_size(entry.size)}）")
                    events_added = True
                elif changed_mode:
                    self.store.add_event(path, "权限变更", "监控检测",
                                         f"权限变为 {snap.get('mode', 0) & 0o777:03o}")
                    events_added = True
            self._snapshots[path] = snap
            self._cached_bytes[path] = new_bytes
            entry.exists = True
            entry.deleted = False

        # For files newly discovered after first scan, keep a snapshot even if unchanged.
        for path, entry in current.items():
            if path not in self._snapshots:
                snap = self._snapshot_of(path)
                self._snapshots[path] = snap
                self._cached_bytes[path] = entry.content

        dirty = force or first or events_added or (set(current) != previous_paths)
        if not dirty and self._analyses:
            if manual:
                backed_up = self.store.all_backed_up_paths()
                self.list_note.setText(
                    f"扫描完成：发现 {len(current)} 个配置，历史记录 {len(backed_up)} 个文件"
                )
            else:
                self.list_note.setText(
                    f"监控中 · 最近扫描 {time.strftime('%H:%M:%S')} · 每 2 秒检测一次变化"
                )
            return

        self._entries = current
        self._initial_scan_done = True

        # Analyses (including deleted entries)
        analyses = analyze_workspace(list(current.values()))
        for path, an in analyses.items():
            if path in current:
                current[path].analysis = an
        for path, entry in self._deleted.items():
            if path not in analyses:
                entry.analysis = analyze_entry(entry)
                analyses[path] = entry.analysis

        backed_up = self.store.all_backed_up_paths()
        for entry in list(current.values()) + list(self._deleted.values()):
            entry.has_backup = entry.path in backed_up
        self._analyses = analyses

        self._update_cards(events_added)
        self._rebuild_tree(force=True, preserve_selection=True)
        self._refresh_events_table()
        if self._selected_path:
            self._populate_detail(self._selected_path, keep_editor=False)
        if manual:
            self.list_note.setText(
                f"扫描完成：发现 {len(current)} 个配置，历史记录 {len(backed_up)} 个文件"
            )
        else:
            self.list_note.setText(
                f"监控中 · 最近扫描 {time.strftime('%H:%M:%S')} · 每 2 秒检测一次变化"
            )

    def _update_cards(self, events_changed: bool = False) -> None:
        existing = [e for e in self._entries.values() if e.exists]
        now = time.time()
        recent = [e for e in existing if e.mtime and now - e.mtime <= 86400]
        unbacked = [e for e in existing if not e.has_backup]
        risky = [e for e in existing if e.analysis and e.analysis.risk]
        events = self.store.events()
        recent_events = [ev for ev in events if now - ev.get("ts", 0) <= 86400]

        self.card_discovered.set_value(str(len(existing)))
        self.card_monitored.set_value(str(len(existing)))
        self.card_recent_modified.set_value(str(len(recent)))
        self.card_unbacked.set_value(str(len(unbacked)))
        self.card_risk.set_value(str(len(risky)))
        self.card_changes.set_value(str(len(recent_events)))

        if recent:
            latest = max(recent, key=lambda e: e.mtime)
            self.card_recent_modified.caption.setText(
                f"最近：{latest.name} · {format_time(latest.mtime)[5:16]}"
            )
        else:
            self.card_recent_modified.caption.setText("最近 24 小时没有配置更新")
        if events:
            ev = events[0]
            name = Path(ev.get("path", "")).name or ev.get("path", "")
            self.card_changes.caption.setText(
                f"最近：{name} · {ev.get('change', '')} · "
                f"{format_time(ev.get('ts', 0))[5:16]}"
            )
        else:
            self.card_changes.caption.setText("尚无配置变化记录")

    # ------------------------------------------------------------------ tree
    def _all_display_entries(self) -> list[ConfigEntry]:
        return list(self._entries.values()) + list(self._deleted.values())

    def _filtered_entries(self) -> dict[str, list[ConfigEntry]]:
        query = self.search.text().strip().lower()
        status = self.status_filter.currentText()
        category = self.category_filter.currentText()
        grouped: dict[str, list[ConfigEntry]] = {}
        for entry in self._all_display_entries():
            if category not in ("全部分类", entry.category):
                continue
            if query and query not in entry.path.lower() and query not in entry.category.lower():
                continue
            an = entry.analysis
            if status == "可编辑" and (not entry.editable or entry.deleted):
                continue
            if status == "只读 / 敏感" and not (entry.read_only or entry.sensitive):
                continue
            if status == "有风险" and not (an and an.risk):
                continue
            if status == "未备份" and (entry.has_backup or entry.deleted):
                continue
            if status == "已删除" and not entry.deleted:
                continue
            grouped.setdefault(entry.category, []).append(entry)
        return grouped

    def _entry_status_text(self, entry: ConfigEntry) -> str:
        tags: list[str] = []
        if entry.deleted:
            tags.append("已删除")
        elif entry.read_only:
            tags.append("只读")
        elif entry.editable:
            tags.append("可编辑")
        if entry.sensitive:
            tags.append("敏感")
        if entry.analysis and entry.analysis.risk:
            tags.append("有风险")
        if not entry.has_backup and not entry.deleted:
            tags.append("未备份")
        if entry.generated:
            tags.append("自动生成")
        return " · ".join(tags) if tags else "正常"

    def _tree_signature(self) -> tuple:
        items = []
        for e in self._all_display_entries():
            risk = bool(e.analysis and e.analysis.risk)
            items.append((e.path, e.exists, e.deleted, e.editable, e.read_only,
                          e.sensitive, e.has_backup, risk, int(e.mtime or 0)))
        return tuple(sorted(items))

    def _rebuild_tree(self, *_args, force: bool = False, preserve_selection: bool = True) -> None:
        sig = (self._tree_signature(), self.search.text(), self.status_filter.currentText(),
               self.category_filter.currentText())
        if not force and sig == self._tree_sig:
            return
        self._tree_sig = sig
        selected = self._selected_path
        grouped = self._filtered_entries()
        self.tree.blockSignals(True)
        self.tree.clear()
        categories = [c for c in CATEGORY_ORDER if c in grouped]
        categories += sorted(c for c in grouped if c not in CATEGORY_ORDER)
        for category in categories:
            items = sorted(grouped[category], key=lambda e: (e.deleted, (e.name or "").lower()))
            group = QTreeWidgetItem([f"{category}  ({len(items)})", "", ""])
            group.setFlags(group.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            font = group.font(0)
            font.setBold(True)
            group.setFont(0, font)
            group.setForeground(0, QColor(TEXT_SECONDARY))
            group.setData(0, Qt.ItemDataRole.UserRole, None)
            self.tree.addTopLevelItem(group)
            group.setFirstColumnSpanned(True)
            target_item = None
            for entry in items:
                child = QTreeWidgetItem([
                    entry.display_name,
                    self._entry_status_text(entry),
                    format_time(entry.mtime)[5:16] if entry.mtime else "—",
                ])
                child.setData(0, Qt.ItemDataRole.UserRole, entry.path)
                child.setToolTip(0, entry.path)
                child.setToolTip(1, self._entry_status_text(entry))
                if entry.deleted:
                    child.setForeground(0, QColor(TEXT_MUTED))
                if entry.analysis and entry.analysis.risk:
                    child.setForeground(1, QColor(RED))
                elif entry.sensitive or entry.read_only:
                    child.setForeground(1, QColor(AMBER))
                elif entry.editable:
                    child.setForeground(1, QColor(GREEN))
                group.addChild(child)
                if preserve_selection and entry.path == selected:
                    target_item = child
            group.setExpanded(True)
            if target_item is not None:
                self.tree.setCurrentItem(target_item)
                target_item.setSelected(True)
        if not preserve_selection or selected is None:
            pass
        elif self.tree.currentItem() is None and selected:
            # selection was hidden by filter; clear detail selection
            self._selected_path = None
            self._clear_detail()
        self.tree.blockSignals(False)
        if self.tree.currentItem() is not None:
            # make sure detail reflects current selection
            path = self.tree.currentItem().data(0, Qt.ItemDataRole.UserRole)
            if path and path != self._selected_path:
                self._selected_path = path
                self._populate_detail(path)

    def select_path(self, path: str) -> None:
        self.search.setText("")
        self.status_filter.setCurrentIndex(0)
        self.category_filter.setCurrentIndex(0)
        self._rebuild_tree(force=True, preserve_selection=False)
        for i in range(self.tree.topLevelItemCount()):
            group = self.tree.topLevelItem(i)
            for j in range(group.childCount()):
                child = group.child(j)
                if child.data(0, Qt.ItemDataRole.UserRole) == path:
                    group.setExpanded(True)
                    self.tree.setCurrentItem(child)
                    child.setSelected(True)
                    self.tree.scrollToItem(child)
                    return

    # ------------------------------------------------------------------ selection
    def _on_selection_changed(self) -> None:
        item = self.tree.currentItem()
        if item is None:
            return
        path = item.data(0, Qt.ItemDataRole.UserRole)
        if not path:
            return
        if self._editing:
            self._cancel_edit(notify=False)
        self._selected_path = path
        self._reveal_sensitive = False
        self._populate_detail(path)

    def _clear_detail(self) -> None:
        self.detail_title.setText("请选择一个配置文件")
        self.detail_badges.setText("")
        self.detail_path.setText("")
        for label in self.meta_labels.values():
            label.setText("—")
        self.editor.clear()
        self.analysis_view.clear()
        self.history_table.setRowCount(0)
        self.notice_label.hide()
        self._set_action_state(None)

    def _get_entry(self, path: str) -> ConfigEntry | None:
        return self._entries.get(path) or self._deleted.get(path)

    def _populate_detail(self, path: str, keep_editor: bool = False) -> None:
        entry = self._get_entry(path)
        if entry is None:
            self._clear_detail()
            return
        self.detail_title.setText(Path(entry.path).name + ("  (已删除)" if entry.deleted else ""))
        badges: list[str] = []
        if entry.deleted:
            badges.append("已删除")
        elif entry.read_only:
            badges.append("只读")
        elif entry.editable:
            badges.append("可编辑")
        if entry.sensitive:
            badges.append("敏感")
        if entry.analysis and entry.analysis.risk:
            badges.append("有风险")
        if entry.has_backup:
            badges.append("已备份")
        else:
            badges.append("未备份")
        colors = {
            "可编辑": ("#047857", "#ECFDF5", "#A7F3D0"),
            "只读": ("#475569", "#F1F5F9", "#E2E8F0"),
            "敏感": ("#B45309", "#FFFBEB", "#FDE68A"),
            "有风险": ("#B91C1C", "#FEF2F2", "#FECACA"),
            "已备份": ("#0369A1", "#F0F9FF", "#BAE6FD"),
            "未备份": ("#92400E", "#FFFBEB", "#FDE68A"),
            "已删除": ("#B91C1C", "#FEF2F2", "#FECACA"),
        }
        badge_html = " ".join(
            f"<span style='color:{colors.get(b, ('#475569', '#F1F5F9', '#E2E8F0'))[0]};"
            f"background:{colors.get(b, ('#475569', '#F1F5F9', '#E2E8F0'))[1]};"
            f"border:1px solid {colors.get(b, ('#475569', '#F1F5F9', '#E2E8F0'))[2]};"
            f"border-radius:9px;padding:2px 8px;font-size:11px;font-weight:600;'>{html.escape(b)}</span>"
            for b in badges
        )
        self.detail_badges.setText(badge_html)
        self.detail_path.setText(entry.path)

        self.meta_labels["大小"].setText(format_size(entry.size) if entry.size is not None else "—")
        self.meta_labels["权限"].setText(format_mode(entry.mode))
        self.meta_labels["创建时间"].setText(format_time(entry.ctime))
        self.meta_labels["最后修改"].setText(format_time(entry.mtime))
        self.meta_labels["监控"].setText("是" if entry.exists else "文件已删除")
        self.meta_labels["备份"].setText("是" if entry.has_backup else "否（保存修改前会自动备份）")
        self.meta_labels["类别 / 格式"].setText(f"{entry.category} · {entry.fmt}")

        self._set_action_state(entry)
        if not keep_editor:
            self._set_editor_format(entry.fmt)
            if entry.deleted:
                self.editor.setPlainText("[文件已删除] 请切换到「历史版本」标签页恢复历史备份。")
            else:
                self.editor.setPlainText(
                    display_content(entry, reveal_sensitive=self._reveal_sensitive)
                )
            self.editor.setReadOnly(True)
            if entry.sensitive and not self._reveal_sensitive:
                self._show_notice(
                    "该配置包含敏感信息，内容默认脱敏显示；点击「显示敏感内容」并确认后可查看原文。",
                    warn=True,
                )
            elif entry.binary:
                self._show_notice("二进制文件：仅展示元数据，不提供文本编辑。", warn=False)
            elif entry.content is None and not entry.deleted:
                self._show_notice("文件超过大小限制，仅监控元数据。", warn=False)
            else:
                self.notice_label.hide()
        self._populate_analysis(entry)
        self._populate_history(entry)

    def _set_editor_format(self, fmt: str) -> None:
        if self._highlighter is not None:
            try:
                self._highlighter.setDocument(None)
            except Exception:
                pass
        self._highlighter = ConfigHighlighter(self.editor.document(), fmt)

    def _set_action_state(self, entry: ConfigEntry | None) -> None:
        if entry is None:
            for btn in (self.edit_btn, self.save_btn, self.cancel_btn, self.backup_btn,
                        self.diff_btn, self.reveal_btn):
                btn.setEnabled(False)
            self.edit_btn.setToolTip("")
            return
        can_edit = (not entry.deleted and not entry.binary
                    and entry.content is not None)
        self.edit_btn.setEnabled(can_edit and not self._editing)
        if entry.read_only or entry.sensitive:
            self.edit_btn.setToolTip("该文件为只读/敏感配置，编辑前需要额外确认")
        else:
            self.edit_btn.setToolTip("在软件内编辑此配置；保存前自动备份")
        self.save_btn.setEnabled(self._editing)
        self.cancel_btn.setEnabled(self._editing)
        self.backup_btn.setEnabled(not entry.deleted and entry.content is not None)
        self.diff_btn.setEnabled(bool(self.store.versions(entry.path)))
        self.reveal_btn.setEnabled(bool(entry.sensitive) and not entry.deleted)
        self.reveal_btn.setText("隐藏敏感内容" if self._reveal_sensitive else "显示敏感内容")

    def _show_notice(self, message: str, *, warn: bool = False) -> None:
        self.notice_label.setText(message)
        self.notice_label.setStyleSheet(
            "color:#B45309; background:#FFFBEB; border:1px solid #FDE68A; "
            "border-radius:8px; padding:6px 10px; font-size:11px;"
            if warn else
            "color:#475569; background:#F8FAFC; border:1px solid #E4E8F0; "
            "border-radius:8px; padding:6px 10px; font-size:11px;"
        )
        self.notice_label.show()

    # ------------------------------------------------------------------ analysis
    def _populate_analysis(self, entry: ConfigEntry) -> None:
        an = entry.analysis or self._analyses.get(entry.path) or analyze_entry(entry)
        parts: list[str] = []
        color = {
            "error": "#B91C1C", "warn": "#B45309", "info": "#475569",
        }
        label = {"error": "错误", "warn": "警告", "info": "提示"}

        # health issues
        parts.append("<h3 style='margin:4px 0 8px 0;'>配置健康检查</h3>")
        if an.issues:
            rows = []
            for issue in an.issues:
                rows.append(
                    f"<li style='margin:3px 0;color:{color.get(issue.severity, '#475569')};'>"
                    f"<b>[{label.get(issue.severity, issue.severity)}] {html.escape(issue.kind)}</b>："
                    f"{html.escape(issue.message)}</li>"
                )
            parts.append("<ul style='margin:0 0 10px 16px;padding:0;'>" + "".join(rows) + "</ul>")
        else:
            parts.append("<div style='color:#047857;margin-bottom:10px;'>✓ 未发现明显问题</div>")

        # syntax
        parts.append("<h3 style='margin:10px 0 6px 0;'>语法检查</h3>")
        if an.syntax_ok:
            parts.append("<div style='color:#047857;'>✓ 语法有效（" + html.escape(entry.fmt) + "）</div>")
        else:
            parts.append("<div style='color:#B91C1C;'>✗ "
                         + html.escape("；".join(an.syntax_errors) or "语法错误") + "</div>")

        # sensitive
        parts.append("<h3 style='margin:12px 0 6px 0;'>敏感信息</h3>")
        if entry.sensitive and an.sensitive_hits:
            rows = [f"<li>第 {ln} 行：{html.escape(kind)}</li>" for ln, kind in an.sensitive_hits[:12]]
            parts.append("<ul style='margin:0 0 8px 16px;padding:0;color:#B45309;'>"
                         + "".join(rows) + "</ul>")
        elif entry.sensitive:
            parts.append("<div style='color:#B45309;'>该文件按敏感文件规则脱敏（私钥 / 凭据 / 历史等）。</div>")
        else:
            parts.append("<div style='color:#64748B;'>未检测到明显敏感凭据</div>")

        # recognized env vars
        parts.append("<h3 style='margin:12px 0 6px 0;'>识别到的环境变量</h3>")
        if an.env_vars:
            rows = []
            for key, val in list(an.env_vars.items())[:30]:
                descr = an.env_var_descriptions.get(key, "环境变量")
                masked_val = val if key.upper() not in {"OPENAI_API_KEY", "ANTHROPIC_API_KEY",
                                                          "DEEPSEEK_API_KEY", "TOKEN"} else "••••••"
                rows.append(
                    f"<tr><td style='padding:2px 10px 2px 0;color:#1D4ED8;font-weight:600;'>"
                    f"{html.escape(key)}</td>"
                    f"<td style='padding:2px 10px 2px 0;color:#64748B;'>{html.escape(descr)}</td>"
                    f"<td style='padding:2px 0;color:#334155;'>{html.escape(masked_val[:120])}</td></tr>"
                )
            parts.append("<table style='border-collapse:collapse;margin-bottom:8px;'>"
                         + "".join(rows) + "</table>")
            if any(k in an.env_vars for k in ("PATH", "HTTP_PROXY", "HTTPS_PROXY")):
                keys = [k for k in ("PATH", "HTTP_PROXY", "HTTPS_PROXY") if k in an.env_vars]
                parts.append("<div style='color:#475569;margin-bottom:8px;'>重点识别："
                             + "、".join(f"{k}（{an.env_var_descriptions.get(k, '环境变量')}）"
                                        for k in keys) + "</div>")
        else:
            parts.append("<div style='color:#64748B;'>未识别到 KEY=VALUE 形式的环境变量</div>")

        # duplicates
        if an.duplicates:
            parts.append("<h3 style='margin:12px 0 6px 0;'>重复配置</h3>")
            parts.append("<ul style='margin:0 0 8px 16px;padding:0;color:#B45309;'>"
                         + "".join(f"<li>{html.escape(d)}</li>" for d in an.duplicates)
                         + "</ul>")

        # relations
        parts.append("<h3 style='margin:12px 0 6px 0;'>配置文件关联关系</h3>")
        if an.relations:
            rows = []
            for other_path, kind in an.relations[:30]:
                other = self._get_entry(other_path)
                label = other.display_name if other is not None else other_path
                href = "cfg:" + quote(other_path)
                rows.append(
                    f"<li style='margin:3px 0;'><a href='{href}' style='color:#2563EB;'>"
                    f"{html.escape(label)}</a> "
                    f"<span style='color:#64748B;'>· {html.escape(kind)}</span></li>"
                )
            parts.append("<ul style='margin:0 0 8px 16px;padding:0;'>" + "".join(rows) + "</ul>")
        else:
            parts.append("<div style='color:#64748B;'>未发现与其他配置文件的引用或共享关系</div>")

        if an.sensitive_hits:
            parts.append("<h3 style='margin:12px 0 6px 0;'>脱敏预览</h3>")
            preview = redact_text(entry.text or "")[:3000]
            parts.append("<pre style='white-space:pre-wrap;background:#F8FAFC;padding:8px;"
                         "border:1px solid #E4E8F0;border-radius:8px;font-size:11px;'>"
                         + html.escape(preview) + "</pre>")
        self.analysis_view.setHtml("".join(parts))

    def _on_analysis_link(self, url: QUrl) -> None:
        raw = url.toString()
        if raw.startswith("cfg:"):
            path = unquote(raw[4:])
            if self._get_entry(path) is not None:
                self.select_path(path)

    # ------------------------------------------------------------------ history / events
    def _populate_history(self, entry: ConfigEntry) -> None:
        versions = self.store.versions(entry.path)
        self.history_table.blockSignals(True)
        self.history_table.setRowCount(0)
        for version in versions:
            row = self.history_table.rowCount()
            self.history_table.insertRow(row)
            item0 = QTableWidgetItem(version.time_text())
            item0.setData(Qt.ItemDataRole.UserRole, version.id)
            self.history_table.setItem(row, 0, item0)
            self.history_table.setItem(row, 1, QTableWidgetItem(version.reason))
            item2 = QTableWidgetItem(version.size_text())
            item2.setTextAlignment(int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter))
            self.history_table.setItem(row, 2, item2)
            self.history_table.setItem(row, 3, QTableWidgetItem(version.source))
        self.history_table.blockSignals(False)
        self._update_history_buttons()

    def _update_history_buttons(self) -> None:
        has_sel = self.history_table.currentRow() >= 0 and bool(self._selected_path)
        self.restore_btn.setEnabled(has_sel)
        self.compare_ver_btn.setEnabled(has_sel)

    def _refresh_events_table(self) -> None:
        events = self.store.events()
        self.events_table.setRowCount(0)
        for ev in events[:200]:
            row = self.events_table.rowCount()
            self.events_table.insertRow(row)
            self.events_table.setItem(row, 0, QTableWidgetItem(format_time(ev.get("ts", 0))))
            path = ev.get("path", "")
            entry = self._get_entry(path)
            label = entry.display_name if entry is not None else path
            item = QTableWidgetItem(label)
            item.setToolTip(path)
            item.setData(Qt.ItemDataRole.UserRole, path)
            self.events_table.setItem(row, 1, item)
            self.events_table.setItem(row, 2, QTableWidgetItem(ev.get("change", "")))
            detail = ev.get("source", "")
            if ev.get("detail"):
                detail = f"{detail} · {ev['detail']}" if detail else ev.get("detail", "")
            self.events_table.setItem(row, 3, QTableWidgetItem(detail))

    # ------------------------------------------------------------------ editing
    def _start_edit(self) -> None:
        if not self._selected_path:
            return
        entry = self._get_entry(self._selected_path)
        if entry is None or entry.deleted or entry.content is None or entry.binary:
            return
        if entry.read_only or entry.sensitive:
            reason = "只读目录" if entry.read_only else "敏感信息"
            ret = QMessageBox.warning(
                self, "确认编辑敏感 / 只读配置",
                f"该配置文件被标记为「{reason}」：\n{entry.path}\n\n"
                "继续编辑需要再次确认；保存前会自动备份当前内容。\n是否继续？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ret != QMessageBox.StandardButton.Yes:
                return
        self._reveal_sensitive = True  # raw text in editor while editing
        self._editing = True
        self._editing_original_sha = entry.sha256
        self.editor.setReadOnly(False)
        self.editor.setPlainText(entry.text or "")
        self.editor.setFocus()
        self.editor.moveCursor(QTextCursor.MoveOperation.Start)
        self._set_action_state(entry)
        self.reveal_btn.setText("隐藏敏感内容")
        self._show_notice("正在编辑。保存时会自动创建修改前备份；权限与语法会在保存前检查。", warn=False)
        self.detail_tabs.setCurrentIndex(0)

    def _cancel_edit(self, notify: bool = True) -> None:
        if not self._editing:
            return
        self._editing = False
        self._reveal_sensitive = False
        if self._selected_path:
            self._populate_detail(self._selected_path)
        if notify:
            self._show_notice("已取消编辑，未保存任何修改。", warn=False)

    def _save_edit(self) -> None:
        if not self._editing or not self._selected_path:
            return
        path = Path(self._selected_path)
        entry = self._get_entry(self._selected_path)
        if entry is None:
            return
        new_text = self.editor.toPlainText()
        new_bytes = new_text.encode("utf-8")

        # permission checks
        if not path.exists():
            QMessageBox.warning(self, "保存失败", "文件已不存在，无法保存。请从历史版本恢复。")
            return
        if not os.access(path, os.W_OK):
            QMessageBox.warning(
                self, "权限不足",
                f"当前用户对该文件没有写权限（{format_mode(stat.S_IMODE(path.stat().st_mode))}）。\n"
                "请先在终端调整权限后再保存。",
            )
            return

        # concurrent modification check
        try:
            disk_bytes = path.read_bytes()
        except OSError as exc:
            QMessageBox.warning(self, "保存失败", f"读取当前文件失败：{exc}")
            return
        import hashlib
        disk_sha = hashlib.sha256(disk_bytes).hexdigest()
        if disk_sha != self._editing_original_sha:
            ret = QMessageBox.question(
                self, "文件已被外部修改",
                "该文件在编辑期间已被其他程序修改。\n是否用当前编辑器内容覆盖磁盘上的新内容？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ret != QMessageBox.StandardButton.Yes:
                return

        # syntax check
        probe = ConfigEntry(
            path=entry.path, name=entry.name, category=entry.category,
            fmt=entry.fmt, content=new_bytes, sensitive=entry.sensitive,
            mode=entry.mode,
        )
        probe_analysis = analyze_entry(probe)
        if not probe_analysis.syntax_ok:
            detail = "；".join(probe_analysis.syntax_errors[:3]) or "语法检查未通过"
            ret = QMessageBox.question(
                self, "语法检查未通过",
                f"检测到配置语法问题：\n{detail}\n\n仍要保存吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ret != QMessageBox.StandardButton.Yes:
                return

        # automatic backup before write
        self.store.backup(
            entry.path, disk_bytes, reason="应用内编辑前自动备份",
            source="配置中心", mode=entry.mode,
        )
        try:
            write_file_atomic(path, new_bytes, mode=entry.mode or None)
        except OSError as exc:
            QMessageBox.critical(self, "保存失败", f"写入配置文件失败：{exc}")
            return
        self.store.add_event(entry.path, "保存配置", "配置中心编辑",
                             f"已保存（{format_size(len(new_bytes))}）")
        self._editing = False
        self._reveal_sensitive = False
        # Update caches so the watcher does not report this as an external change
        self._snapshots[entry.path] = self._snapshot_of(entry.path)
        self._cached_bytes[entry.path] = new_bytes
        self._tree_sig = None
        self.refresh_scan(manual=False, force=True)
        self._populate_detail(entry.path)
        self._show_notice("已保存修改，并在修改前自动生成了备份版本。", warn=False)

    def _manual_backup(self) -> None:
        if not self._selected_path:
            return
        entry = self._get_entry(self._selected_path)
        if entry is None or entry.deleted:
            return
        try:
            content = Path(entry.path).read_bytes()
        except OSError as exc:
            QMessageBox.warning(self, "备份失败", f"读取文件失败：{exc}")
            return
        version = self.store.backup(
            entry.path, content, reason="手动备份", source="配置中心",
            mode=entry.mode, allow_duplicate=True,
        )
        if version is None:
            QMessageBox.warning(self, "备份失败", "无法写入备份存储。")
            return
        self.store.add_event(entry.path, "手动备份", "配置中心",
                             f"已备份 {format_size(len(content))}")
        self._tree_sig = None
        self.refresh_scan(manual=False, force=True)
        self._populate_detail(entry.path)
        self._show_notice(f"已创建备份版本：{version.time_text()}", warn=False)

    def _toggle_reveal(self) -> None:
        if not self._selected_path:
            return
        entry = self._get_entry(self._selected_path)
        if entry is None:
            return
        if not self._reveal_sensitive:
            ret = QMessageBox.warning(
                self, "显示敏感内容",
                "该文件包含敏感信息（私钥 / API Key / Token / 凭据等）。\n"
                "确认要在界面中显示原始内容吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ret != QMessageBox.StandardButton.Yes:
                return
            self._reveal_sensitive = True
        else:
            self._reveal_sensitive = False
        self._populate_detail(self._selected_path)

    def _diff_latest(self) -> None:
        if not self._selected_path:
            return
        entry = self._get_entry(self._selected_path)
        if entry is None:
            return
        versions = self.store.versions(entry.path)
        if not versions:
            QMessageBox.information(self, "没有历史备份", "当前配置还没有历史备份版本。")
            return
        latest = versions[0]
        old_bytes = self.store.read_version(latest.id)
        if old_bytes is None:
            QMessageBox.warning(self, "对比失败", "无法读取备份内容。")
            return
        try:
            current_bytes = Path(entry.path).read_bytes() if entry.exists else b""
        except OSError:
            current_bytes = entry.content or b""
        dialog = DiffDialog(
            f"与上次备份对比 — {entry.name}",
            old_bytes.decode("utf-8", errors="replace"),
            current_bytes.decode("utf-8", errors="replace"),
            f"历史版本 {latest.time_text()}", "当前内容", self,
        )
        dialog.exec()

    def _selected_version_id(self) -> str | None:
        row = self.history_table.currentRow()
        if row < 0:
            return None
        item = self.history_table.item(row, 0)
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _restore_selected_version(self) -> None:
        if not self._selected_path:
            return
        version_id = self._selected_version_id()
        if not version_id:
            return
        entry = self._get_entry(self._selected_path)
        if entry is None:
            return
        versions = self.store.versions(entry.path)
        version = next((v for v in versions if v.id == version_id), None)
        if version is None:
            return
        msg = (
            f"确定要将 {entry.name} 恢复到以下历史版本吗？\n\n"
            f"时间：{version.time_text()}\n原因：{version.reason}\n大小：{version.size_text()}\n\n"
            "恢复前会自动备份当前内容。"
        )
        if entry.sensitive or entry.read_only:
            msg += "\n\n注意：该配置为敏感 / 只读配置，请再次确认。"
        ret = QMessageBox.question(
            self, "恢复历史版本", msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ret != QMessageBox.StandardButton.Yes:
            return
        restored = self.store.read_version(version_id)
        ok, message = restore_version(self.store, entry.path, version_id)
        if not ok:
            QMessageBox.warning(self, "恢复失败", message)
            return
        if restored is not None:
            self._snapshots[entry.path] = self._snapshot_of(entry.path)
            self._cached_bytes[entry.path] = restored
        self._deleted.pop(entry.path, None)
        self._tree_sig = None
        self._editing = False
        self._reveal_sensitive = False
        self.refresh_scan(manual=False, force=True)
        self._populate_detail(entry.path)
        self._show_notice(f"{message}（{version.time_text()}）", warn=False)

    def _compare_selected_version(self) -> None:
        if not self._selected_path:
            return
        version_id = self._selected_version_id()
        if not version_id:
            return
        entry = self._get_entry(self._selected_path)
        if entry is None:
            return
        version = next((v for v in self.store.versions(entry.path) if v.id == version_id), None)
        old_bytes = self.store.read_version(version_id)
        if version is None or old_bytes is None:
            return
        try:
            current_bytes = Path(entry.path).read_bytes() if entry.exists else b""
        except OSError:
            current_bytes = entry.content or b""
        dialog = DiffDialog(
            f"版本对比 — {entry.name}",
            old_bytes.decode("utf-8", errors="replace"),
            current_bytes.decode("utf-8", errors="replace"),
            f"历史版本 {version.time_text()}", "当前内容", self,
        )
        dialog.exec()

    def _cleanup_backups(self) -> None:
        ret = QMessageBox.question(
            self, "清理旧备份",
            "将清理超过 90 天或每个文件超过最近 20 个版本的历史备份，是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ret != QMessageBox.StandardButton.Yes:
            return
        removed = self.store.prune()
        self._tree_sig = None
        self.refresh_scan(manual=False, force=True)
        if self._selected_path:
            self._populate_detail(self._selected_path)
        QMessageBox.information(self, "清理完成", f"已清理 {removed} 个旧备份版本。")
