"""Configuration Center UI widget for macOS and Windows."""

from __future__ import annotations

import html
import os
import re
import stat
import time
import weakref
from pathlib import Path
from urllib.parse import quote, unquote

from PySide6.QtCore import QSize, Qt, QTimer, QUrl
from PySide6.QtGui import (
    QColor, QDesktopServices, QFont, QSyntaxHighlighter, QTextCharFormat,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QFrame, QGridLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMenu, QMessageBox, QPlainTextEdit,
    QPushButton, QSizePolicy, QSplitter, QTabWidget, QTableWidget, QTableWidgetItem,
    QTextBrowser, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .config_center import (
    ConfigAnalysis, ConfigEntry, ConfigHistoryStore, ConfigVersion,
    analyze_entry, analyze_workspace, default_store_dir, detect_format,
    display_content, discover_configs, format_mode, format_size, format_time,
    infer_change_source, is_system_config_path, make_diff, read_bytes_limited,
    redact_text, restore_version, should_mask_path, write_file_admin,
    write_file_atomic, _FULL_MASK_PLACEHOLDER,
)
from . import i18n, platform_support, theme
from .dialogs import PasswordDialog
from .i18n import (
    RAW_ROLE, colon_separator, combo_source_text, join_clauses, join_list,
    parenthetical, set_html_raw, set_plain_text_source, translate as tr,
)
from .logos import logo_key_for_category
from .widgets import (
    ALIGN_CENTER, ALIGN_LEFT, ALIGN_RIGHT, LOGO_KEY_ROLE, SORT_ROLE,
    EmptyOverlay, LogoDelegate, SortableTreeWidgetItem, StyledComboBox,
    configure_splitter,
)

FOLDER_ROLE = int(Qt.ItemDataRole.UserRole) + 20
FILE_COUNT_ROLE = int(Qt.ItemDataRole.UserRole) + 21

CATEGORY_ORDER = [
    "AI 工具配置",
    "Shell 环境配置",
    "开发环境配置",
    "Python 环境配置",
    "网络与代理配置",
    "应用程序配置",
    "系统配置文件",
]

FORMAT_LABELS = {
    "json": "JSON",
    "jsonc": "JSONC",
    "toml": "TOML",
    "yaml": "YAML",
    "ini": "INI",
    "keyvalue": "Key-Value",
    "gitconfig": "Git Config",
    "shell": "Shell",
    "powershell": "PowerShell",
    "markdown": "Markdown",
    "python": "Python",
    "ssh": "SSH Config",
    "hosts": "Hosts",
    "text": "Text",
}

CONFIG_APP_TOOLS = {
    "opencode": "OpenCode",
    "codex": "Codex",
    "claude": "Claude Code",
    "gemini": "Gemini CLI",
    "antigravity": "Antigravity",
    "git": "Git",
    "gh": "GitHub CLI",
    "pip": "pip",
    "uv": "uv",
    "iterm2": "iTerm2",
    "raycast": "Raycast",
    "qBittorrent": "qBittorrent",
    "mpv": "mpv",
    "codexbar": "CodexBar",
    "cherrystudio": "Cherry Studio",
}


def config_tool(entry: ConfigEntry) -> str:
    """Best-effort owning tool/application name for display in the table."""
    home = Path.home()
    p = Path(entry.path)
    if is_system_config_path(entry.path):
        # Windows paths are not parsed by PosixPath in tests (and may be
        # normalized differently across platforms), so derive the basename
        # from both separator styles.
        name = str(entry.path).replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].lower()
        low_path = str(p).replace("\\", "/").lower()
        if name == "hosts":
            return "系统 Hosts"
        if "ssh" in name or "/ssh/" in low_path:
            return "SSH"
        if name in {"zshrc", "zshenv", "zprofile"}:
            return "Zsh"
        if name in {"profile", "paths", "shells"}:
            return "Shell / 系统"
        if name == "pf.conf":
            return "PF 防火墙"
        if name == "resolv.conf":
            return "DNS"
        if name == "gitconfig" or (name == "config" and "/git/" in low_path):
            return "Git"
        return "Windows 系统" if platform_support.is_windows() else "macOS 系统"
    # On Windows, %APPDATA% lives under the home directory; try it first so
    # roaming configs keep their owning tool name instead of showing "AppData".
    bases: list[tuple[Path, bool]] = []
    if platform_support.is_windows():
        appdata_env = os.environ.get("APPDATA")
        appdata = (Path(appdata_env) if appdata_env
                   else home / "AppData" / "Roaming")
        bases.append((appdata, True))
    bases.append((home, False))
    rel: Path | None = None
    base_is_appdata = False
    for candidate, is_appdata in bases:
        try:
            rel = p.relative_to(candidate)
        except ValueError:
            continue
        base_is_appdata = is_appdata
        break
    if rel is None:
        return entry.category
    parts = rel.parts
    if not parts:
        return entry.category
    root = parts[0]
    name = rel.name.lower()
    low_parts = [part.lower() for part in parts]
    if base_is_appdata:
        sub = low_parts
        if sub and sub[0] == "pip":
            return "pip"
        if sub and sub[0] == "uv":
            return "uv"
        if sub and sub[0] == "npm":
            return "npm"
        if "claude" in sub:
            return "Claude Desktop"
        return parts[0]
    if name == "profile.ps1" and (
        root == "Documents"
        or (root == "OneDrive" and len(low_parts) > 1
            and low_parts[1] == "documents")
    ):
        if "windowspowershell" in low_parts:
            return "Windows PowerShell"
        return "PowerShell"
    if root == ".condarc":
        return "Conda"
    if root == ".config" and len(parts) > 1:
        return CONFIG_APP_TOOLS.get(parts[1], parts[1])
    if root in {".zshrc", ".zprofile", ".zshenv", ".zlogin", ".zcompdump",
                ".zsh_history", ".zsh_aliases"} or root.startswith(".zcompdump"):
        return "Zsh"
    if root == ".oh-my-zsh":
        return "Oh My Zsh"
    if root in {".bashrc", ".bash_profile", ".bash_history"}:
        return "Bash"
    if root == ".profile":
        return "Shell"
    if root in {".zshrc", ".zprofile"}:
        return "Zsh"
    if root == ".gitconfig":
        return "Git"
    if root == ".npmrc" or root == ".npm":
        return "npm"
    if root == ".nvmrc" or root == ".nvm":
        return "nvm"
    if root == ".ssh":
        return "SSH"
    if root == ".aws":
        return "AWS CLI"
    if root == ".docker":
        return "Docker"
    if root == ".ipython":
        return "IPython"
    if root == ".matplotlib":
        return "Matplotlib"
    if root == ".claude" or root == ".claude.json":
        return "Claude Code"
    if root == ".codex":
        return "Codex"
    if root == ".gemini":
        return "Antigravity" if "antigravity" in str(rel).lower() else "Gemini CLI"
    if root == ".opencode":
        return "OpenCode"
    if root == ".cursor":
        return "Cursor"
    if root == ".cc-switch":
        return "CC-Switch"
    if root == ".dsh":
        return "DeepSeek Harness"
    if root == ".hermes":
        return "Hermes"
    if root == ".openclaw":
        return "OpenClaw"
    if root == ".qoder-cn":
        return "Qoder"
    if root == ".minimax":
        return "MiniMax Code"
    if root == ".kimi-code":
        return "Kimi Code"
    if root == ".trae-cn":
        return "Trae"
    if root == ".cherrystudio":
        return "Cherry Studio"
    if root == ".warp":
        return "Warp"
    if root == ".raycast":
        return "Raycast"
    return root


def config_directory(entry: ConfigEntry) -> str:
    parent = Path(entry.path).parent
    return platform_support.shorten_home(parent)


def _windows_entry_locked(entry: ConfigEntry) -> bool:
    """Windows system/read-only configs are monitored read-only (no UAC write)."""
    if not platform_support.is_windows():
        return False
    return bool(
        is_system_config_path(entry.path)
        or entry.requires_admin
        or not entry.editable
        or entry.read_only
    )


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
        self._fmt = fmt
        self._build(fmt)

    def apply_app_theme(self) -> None:
        self._build(self._fmt)
        self.rehighlight()

    def _add(self, pattern: str, color: str, *, flags=0, bold=False, italic=False):
        self.rules.append((re.compile(pattern, flags), _fmt(color, bold=bold, italic=italic)))

    def _build(self, fmt: str) -> None:
        self.rules.clear()
        self._fmt = fmt
        comment = _fmt(theme.TEXT_MUTED, italic=True)
        string = _fmt(theme.GREEN)
        number = _fmt(theme.AMBER)
        keyword = _fmt(theme.ACCENT_HOVER, bold=True)
        key = _fmt(theme.ACCENT_HOVER, bold=True)
        purple = _fmt(theme.VIOLET)
        base = fmt.lower()
        if base in {"json", "jsonc"}:
            self._add(r'"(?:\\.|[^"\\])*"(?=\s*:)', theme.ACCENT_HOVER, bold=True)
            self._add(r'"(?:\\.|[^"\\])*"', theme.GREEN)
            self._add(r"-?\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b", theme.AMBER)
            self._add(r"\b(?:true|false|null)\b", theme.VIOLET)
            if base == "jsonc":
                self.rules.append((re.compile(r"//.*"), comment))
                self.rules.append((re.compile(r"/\*.*?\*/"), comment))
        elif base in {"toml", "ini", "keyvalue", "gitconfig"}:
            self.rules.append((re.compile(r"[#;].*"), comment))
            self._add(r"^\s*\[[^\]]+\]", theme.ACCENT_HOVER, bold=True)
            self._add(r"^\s*[\w.-]+\s*(?==|:)", theme.ACCENT_HOVER, bold=True)
            self._add(r'"(?:\\.|[^"\\])*"', theme.GREEN)
            self._add(r"'[^']*'", theme.GREEN)
            self._add(r"-?\b\d+(?:\.\d+)?\b", theme.AMBER)
            self._add(r"\b(?:true|false)\b", theme.VIOLET)
        elif base == "yaml":
            self.rules.append((re.compile(r"#.*"), comment))
            self._add(r"^\s*-\s*[\w.-]+\s*(?=:)", theme.ACCENT_HOVER, bold=True)
            self._add(r"^\s*[\w.-]+\s*(?=:)", theme.ACCENT_HOVER, bold=True)
            self._add(r'"(?:\\.|[^"\\])*"', theme.GREEN)
            self._add(r"'[^']*'", theme.GREEN)
            self._add(r"-?\b\d+(?:\.\d+)?\b", theme.AMBER)
            self._add(r"\b(?:true|false|null|yes|no)\b", theme.VIOLET)
            self._add(r"^\s*-\s+", theme.ACCENT)
        elif base in {"shell", "ssh", "powershell"}:
            self.rules.append((re.compile(r"#.*"), comment))
            shell_words = (
                r"export|source|if|then|else|elif|fi|for|do|done|case|esac|"
                r"function|alias|unalias|local|return|set|unset|typeset|readonly"
            )
            if base == "powershell":
                shell_words += (
                    r"|param|begin|process|end|foreach|while|switch|try|catch|"
                    r"finally|throw|using|class|enum"
                )
            self._add(rf"\b(?:{shell_words})\b", theme.ACCENT_HOVER, bold=True)
            if base == "powershell":
                self._add(r"\$env:[A-Za-z_][A-Za-z0-9_]*", theme.VIOLET)
            self._add(r"\$\{?[A-Za-z_][A-Za-z0-9_]*\}?", theme.VIOLET)
            self._add(r'"(?:\\.|[^"\\])*"', theme.GREEN)
            self._add(r"'[^']*'", theme.GREEN)
            self._add(r"-?\b\d+(?:\.\d+)?\b", theme.AMBER)
            if base == "ssh":
                self._add(r"^\s*(?:Host|HostName|User|Port|IdentityFile|ProxyJump|"
                          r"ForwardAgent|ServerAliveInterval|AddKeysToAgent)\b",
                          theme.ACCENT_HOVER, bold=True)
        elif base == "hosts":
            self.rules.append((re.compile(r"#.*"), comment))
            self._add(r"^\s*(?:\d{1,3}\.){3}\d{1,3}", theme.ACCENT_HOVER, bold=True)
            self._add(r"^\s*(?:[0-9a-fA-F]{0,4}:){2,}[0-9a-fA-F:]+", theme.ACCENT_HOVER, bold=True)
        elif base == "markdown":
            self._add(r"^#{1,6}\s.*$", theme.ACCENT_HOVER, bold=True)
            self._add(r"\*\*[^*]+\*\*", theme.VIOLET, bold=True)
            self._add(r"`[^`]+`", theme.GREEN)
            self._add(r"\[[^\]]+\]\([^)]+\)", theme.VIOLET)
            self._add(r"^\s*[-*+]\s+", theme.ACCENT, bold=True)
            self._add(r"^```.*$", theme.TEXT_MUTED, italic=True)
            self._add(r"^>\s+.*$", theme.TEXT_SECONDARY, italic=True)
        elif base == "python":
            self.rules.append((re.compile(r"#.*"), comment))
            self._add(r"\b(?:def|class|import|from|as|if|elif|else|for|while|in|"
                      r"try|except|finally|with|return|yield|pass|lambda|None|True|False|"
                      r"and|or|not|is|async|await)\b", theme.ACCENT_HOVER, bold=True)
            self._add(r'"""(?:.|\n)*?"""', theme.GREEN)
            self._add(r"'''[^']*'''", theme.GREEN)
            self._add(r'"(?:\\.|[^"\\])*"', theme.GREEN)
            self._add(r"'[^']*'", theme.GREEN)
            self._add(r"@\w+", theme.VIOLET)
            self._add(r"^\s*#.*", theme.TEXT_MUTED, italic=True)
        else:
            self.rules.append((re.compile(r"#.*"), comment))
            self._add(r"^\s*[\w.-]+\s*(?==|:)", theme.ACCENT_HOVER, bold=True)
            self._add(r"\b(?:true|false|null)\b", theme.VIOLET)

    def highlightBlock(self, text: str) -> None:
        for pattern, fmt in self.rules:
            for match in pattern.finditer(text):
                self.setFormat(match.start(), match.end() - match.start(), fmt)


# --------------------------------------------------------------------------
# Diff dialog
# --------------------------------------------------------------------------

def _bind_language(widget, callback) -> None:
    """Re-run a dialog's dynamic text composition on live language switches."""
    ref = weakref.ref(widget)

    def listener(_language: str) -> None:
        target = ref()
        if target is None:
            i18n.remove_language_listener(listener)
            return
        try:
            callback(target)
        except RuntimeError:
            pass

    i18n.add_language_listener(listener)


class DiffDialog(QDialog):
    def __init__(self, title: str, old_text: str, new_text: str,
                 old_label: str = "历史版本", new_label: str = "当前内容",
                 parent=None):
        super().__init__(parent)
        self._title_source = title
        self._old_text = old_text
        self._new_text = new_text
        self._old_label_source = old_label
        self._new_label_source = new_label
        self.resize(940, 640)
        layout = QVBoxLayout(self)
        self.view = QTextBrowser()
        self.view.setLineWrapMode(QTextBrowser.LineWrapMode.NoWrap)
        layout.addWidget(self.view, 1)
        self._close_btn = QPushButton("关闭")
        self._close_btn.clicked.connect(self.accept)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self._close_btn)
        layout.addLayout(row)
        self._apply_language()
        self.apply_app_theme()
        _bind_language(self, lambda dialog: dialog._apply_language())
        theme.bind_widget_theme(self, lambda dialog: dialog.apply_app_theme())

    def _render_diff(self) -> None:
        diff = make_diff(
            self._old_text,
            self._new_text,
            tr(self._old_label_source),
            tr(self._new_label_source),
        )
        if not diff.strip():
            html_text = (
                f"<div style='color:{theme.TEXT_SECONDARY}; padding:16px;'>"
                f"{html.escape(tr('两段内容完全相同，没有差异。'))}</div>"
            )
        else:
            rows: list[str] = []
            for line in diff.splitlines():
                escaped = html.escape(line).replace(" ", "&nbsp;")
                if line.startswith("+++") or line.startswith("---"):
                    style = f"color:{theme.TEXT_SOFT};font-weight:700;"
                elif line.startswith("@@"):
                    style = (
                        f"background:{theme.ACCENT_SOFT};"
                        f"color:{theme.ACCENT_HOVER};font-weight:700;"
                    )
                elif line.startswith("+"):
                    fg, bg, _border = theme.tone("green")
                    style = f"background:{bg};color:{fg};"
                elif line.startswith("-"):
                    fg, bg, _border = theme.tone("red")
                    style = f"background:{bg};color:{fg};"
                else:
                    style = f"color:{theme.TEXT_BODY};"
                rows.append(
                    f"<div style='{style}white-space:pre;font-family:monospace;'>"
                    f"{escaped}</div>"
                )
            html_text = "".join(rows)
        # Diff lines are user data: render verbatim (never run text-node
        # translation over file contents).
        set_html_raw(self.view, html_text)

    def _apply_language(self) -> None:
        self.setWindowTitle(self._title_source)
        self._close_btn.setText("关闭")
        self._render_diff()

    def apply_app_theme(self) -> None:
        self.view.setStyleSheet(
            f"QTextBrowser {{ background: {theme.SURFACE_EDITOR};"
            f" border: 1px solid {theme.BORDER};"
            "border-radius: 10px; padding: 8px; font-size: 12px; }"
        )
        self._render_diff()


# --------------------------------------------------------------------------
# Main Configuration Center widget
# --------------------------------------------------------------------------


def _analysis_text(text: str) -> str:
    """Translate an analysis/issue message while keeping user data intact."""
    prefix = "与以下配置内容完全相同（重复配置）："
    if text.startswith(prefix):
        names = text[len(prefix):]
        return tr(prefix + "{0}").format(join_list(names.split("、")))
    return tr(text)


def _event_source_text(source: str) -> str:
    prefix = "外部修改："
    if source.startswith(prefix):
        names = source[len(prefix):]
        return tr("外部修改：") + join_list(names.split("、"))
    return tr(source)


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
        self._checked_paths: set[str] = set()
        self._updating_checks = False
        self._visible_file_count = 0
        self._highlighter: ConfigHighlighter | None = None

        self._build_ui()
        self._last_scan_at = 0.0
        # Watcher timers only run while this tab is actually on screen.
        # Hidden tabs (and a hidden/minimized main window) must not wake the
        # CPU and re-read every config file every two seconds.
        self._timer = QTimer(self)
        self._timer.setInterval(2000)
        self._timer.timeout.connect(self._on_auto_timer)
        self._show_refresh_timer = QTimer(self)
        self._show_refresh_timer.setSingleShot(True)
        self._show_refresh_timer.setInterval(150)
        self._show_refresh_timer.timeout.connect(self._on_show_refresh_timeout)

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 10, 0, 0)
        layout.setSpacing(12)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        # ---- left: config table panel
        left = QFrame()
        left.setObjectName("panel")
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(14, 12, 14, 12)
        left_layout.setSpacing(8)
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
        self.expand_all_btn = QPushButton("折叠全部")
        self.expand_all_btn.setToolTip("折叠或展开所有目录节点")
        self.expand_all_btn.clicked.connect(self._toggle_expand_all)
        header.addWidget(self.expand_all_btn)
        self.reset_filter_btn = QPushButton("重置筛选")
        self.reset_filter_btn.setToolTip("清空搜索与所有筛选条件")
        self.reset_filter_btn.clicked.connect(self._reset_filters)
        header.addWidget(self.reset_filter_btn)
        self.scan_btn = QPushButton("重新扫描")
        self.scan_btn.setToolTip("立即重新发现并比对配置文件")
        self.scan_btn.clicked.connect(lambda: self.refresh_scan(manual=True))
        header.addWidget(self.scan_btn)
        left_layout.addLayout(header)

        self.search = QLineEdit()
        self.search.setObjectName("filterBox")
        self.search.setPlaceholderText("搜索配置文件名、工具、目录、类型…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._rebuild_table)
        left_layout.addWidget(self.search)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)
        self.category_filter = StyledComboBox()
        self.category_filter.addItem("全部分类")
        for cat in CATEGORY_ORDER:
            self.category_filter.addItem(cat)
        self.category_filter.setToolTip("按配置类别筛选")
        self.category_filter.currentIndexChanged.connect(self._rebuild_table)
        self.tool_filter = StyledComboBox()
        self.tool_filter.addItem("全部工具")
        self.tool_filter.setToolTip("按所属工具 / 应用筛选")
        self.tool_filter.currentIndexChanged.connect(self._rebuild_table)
        self.format_filter = StyledComboBox()
        self.format_filter.addItem("全部类型")
        for key in sorted(set(FORMAT_LABELS.values())):
            self.format_filter.addItem(key)
        self.format_filter.setToolTip("按配置格式筛选")
        self.format_filter.currentIndexChanged.connect(self._rebuild_table)
        self.status_filter = StyledComboBox()
        self.status_filter.addItems([
            "全部状态", "可编辑", "需管理员", "只读 / 敏感", "有风险", "未备份", "已删除",
        ])
        self.status_filter.setToolTip("按状态 / 风险筛选")
        self.status_filter.currentIndexChanged.connect(self._rebuild_table)
        for combo in (self.category_filter, self.tool_filter,
                      self.format_filter, self.status_filter):
            combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            filter_row.addWidget(combo, 1)
        left_layout.addLayout(filter_row)

        batch_row = QHBoxLayout()
        batch_row.setSpacing(6)
        self.batch_label = QLabel("未选择")
        self.batch_label.setObjectName("panelHint")
        self.batch_backup_btn = QPushButton("备份所选")
        self.batch_backup_btn.setToolTip("为已勾选（或已选中）的配置批量创建当前版本备份")
        self.batch_backup_btn.clicked.connect(self._batch_backup)
        self.batch_open_btn = QPushButton("打开目录")
        self.batch_open_btn.setToolTip("打开已勾选（或已选中）配置所在的文件夹")
        self.batch_open_btn.clicked.connect(self._open_target_folders)
        self.select_all_btn = QPushButton("全选")
        self.select_all_btn.setToolTip("勾选当前列表中的所有配置")
        self.select_all_btn.clicked.connect(self._check_all_visible)
        self.clear_check_btn = QPushButton("清除勾选")
        self.clear_check_btn.setToolTip("取消所有勾选")
        self.clear_check_btn.clicked.connect(self._clear_checked)
        batch_row.addWidget(self.batch_label)
        batch_row.addStretch(1)
        for btn in (self.batch_backup_btn, self.batch_open_btn,
                    self.select_all_btn, self.clear_check_btn):
            batch_row.addWidget(btn)
        left_layout.addLayout(batch_row)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(10)
        self.tree.setHeaderLabels([
            "配置", "Logo", "所属工具", "类型", "目录", "状态",
            "问题", "备份", "大小", "最近修改",
        ])
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setSortingEnabled(True)
        self.tree.setIndentation(18)
        self.tree.setExpandsOnDoubleClick(True)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._show_table_context_menu)
        self.tree.itemChanged.connect(self._on_tree_item_changed)
        self.tree.itemExpanded.connect(self._on_tree_expansion_changed)
        self.tree.itemCollapsed.connect(self._on_tree_expansion_changed)
        header_view = self.tree.header()
        header_view.setHighlightSections(False)
        header_view.setSectionsClickable(True)
        header_view.setStretchLastSection(True)
        header_view.setMinimumSectionSize(48)
        widths = {0: 230, 1: 54, 2: 112, 3: 80, 4: 160, 5: 170,
                  6: 56, 7: 78, 8: 78}
        for col, width in widths.items():
            header_view.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
            self.tree.setColumnWidth(col, width)
        header_view.setSortIndicator(9, Qt.SortOrder.DescendingOrder)
        aligns = {
            0: ALIGN_LEFT, 1: ALIGN_CENTER, 2: ALIGN_LEFT, 3: ALIGN_LEFT,
            4: ALIGN_LEFT, 5: ALIGN_LEFT, 6: ALIGN_RIGHT, 7: ALIGN_LEFT,
            8: ALIGN_RIGHT, 9: ALIGN_LEFT,
        }
        for col, align in aligns.items():
            item = self.tree.headerItem()
            if item is not None:
                item.setData(col, Qt.ItemDataRole.TextAlignmentRole, align)
        self.tree.setItemDelegateForColumn(1, LogoDelegate(self.tree))
        self.tree.itemSelectionChanged.connect(self._on_selection_changed)
        left_layout.addWidget(self.tree, 1)
        self.table_empty = EmptyOverlay(self.tree.viewport(), "没有匹配的配置文件")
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
        fields = ["大小", "权限", "创建时间", "最后修改", "监控", "备份", "所属工具", "类别 / 格式"]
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
        self.open_folder_btn = QPushButton("打开目录")
        self.open_folder_btn.setToolTip(
            f"{platform_support.open_folder_phrase()}打开当前配置所在文件夹"
        )
        self.open_folder_btn.clicked.connect(self._open_current_folder)
        self.backup_btn = QPushButton("备份当前")
        self.backup_btn.setToolTip("为当前配置创建当前版本备份")
        self.backup_btn.clicked.connect(self._manual_backup)
        self.diff_btn = QPushButton("对比备份")
        self.diff_btn.setToolTip("与最近一次历史备份对比")
        self.diff_btn.clicked.connect(self._diff_latest)
        self.reveal_btn = QPushButton("敏感内容")
        self.reveal_btn.setToolTip("显示 / 隐藏敏感配置的原始内容")
        self.reveal_btn.clicked.connect(self._toggle_reveal)
        for btn in (self.edit_btn, self.save_btn, self.cancel_btn,
                    self.open_folder_btn, self.backup_btn, self.diff_btn,
                    self.reveal_btn):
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
        self.editor.setFont(theme.mono_font(12))
        self._apply_editor_theme()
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
        splitter.setSizes([840, 700])
        configure_splitter(splitter)
        layout.addWidget(splitter, 1)

    # ------------------------------------------------------------------ scanning
    def _is_active(self) -> bool:
        return bool(self.isVisible() and not self.window().isMinimized())

    def sync_activity(self) -> None:
        """Start/stop watcher timers to match real on-screen visibility."""
        if self._is_active():
            if not self._timer.isActive():
                self._timer.start()
            if not self._show_refresh_timer.isActive() and not self._editing:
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

    def _on_auto_timer(self) -> None:
        if self._is_active() and not self._editing:
            self.refresh_scan(manual=False)

    def _on_show_refresh_timeout(self) -> None:
        if not self._is_active() or self._editing:
            return
        # The main window also refreshes on tab switch; skip a second scan if
        # one just happened.
        if not self._initial_scan_done or time.monotonic() - self._last_scan_at >= 1.0:
            self.refresh_scan(manual=False)

    @staticmethod
    def _snapshot_from_entry(entry: ConfigEntry) -> dict:
        """Build a change-detection snapshot from the just-read entry.

        ``discover_configs`` already stat'ed and read (and hashed) every file,
        so re-reading them here would double the watcher's disk/CPU cost.
        """
        if not entry.exists:
            return {"exists": False}
        if entry.content is not None and entry.sha256:
            sha = entry.sha256
        else:
            sha = f"meta:{entry.size}:{entry.mtime_ns}"
        return {
            "exists": True,
            "mtime": entry.mtime,
            "mtime_ns": entry.mtime_ns,
            "size": entry.size,
            "mode": entry.mode,
            "sha": sha,
        }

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
        self._last_scan_at = time.monotonic()
        try:
            discovered = discover_configs(previous=self._entries)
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
                        read_only=True, requires_admin=old_entry.requires_admin,
                        generated=old_entry.generated,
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
            snap = self._snapshot_from_entry(entry)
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
                self._snapshots[path] = self._snapshot_from_entry(entry)
                self._cached_bytes[path] = entry.content

        dirty = force or first or events_added or (set(current) != previous_paths)
        if not dirty and self._analyses:
            self._update_list_note(manual)
            return

        self._entries = current
        self._checked_paths &= (set(self._entries) | set(self._deleted))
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

        self._update_filter_options()
        self._rebuild_table(force=True, preserve_selection=True)
        self._refresh_events_table()
        if self._selected_path:
            self._populate_detail(self._selected_path, keep_editor=False)
        self._update_list_note(manual)

    def _update_list_note(self, manual: bool = False) -> None:
        existing = [e for e in self._entries.values() if e.exists]
        risky = sum(1 for e in existing if e.analysis and e.analysis.risk)
        unbacked = sum(1 for e in existing if not e.has_backup)
        stamp = time.strftime("%H:%M:%S")
        prefix = tr("扫描完成" if manual else "监控中")
        self.list_note.setText(
            tr(
                "{0} · 共 {1} 个配置 · 有风险 {2} · 未备份 {3} · "
                "最近扫描 {4} · 每 2 秒检测变化"
            ).format(prefix, len(existing), risky, unbacked, stamp)
        )

    def _all_display_entries(self) -> list[ConfigEntry]:
        return list(self._entries.values()) + list(self._deleted.values())

    def _update_filter_options(self) -> None:
        tools = sorted({config_tool(e) for e in self._all_display_entries()}, key=str.lower)
        current_tool = combo_source_text(self.tool_filter)
        if [self.tool_filter.itemText(i) for i in range(1, self.tool_filter.count())] != tools:
            self.tool_filter.blockSignals(True)
            self.tool_filter.clear()
            self.tool_filter.addItem("全部工具")
            self.tool_filter.addItems(tools)
            idx = self.tool_filter.findData(current_tool, RAW_ROLE)
            self.tool_filter.setCurrentIndex(idx if idx >= 0 else 0)
            self.tool_filter.blockSignals(False)

    def _filtered_entries(self) -> list[ConfigEntry]:
        query = self.search.text().strip().lower()
        status = combo_source_text(self.status_filter)
        category = combo_source_text(self.category_filter)
        tool = combo_source_text(self.tool_filter)
        fmt = combo_source_text(self.format_filter)
        result: list[ConfigEntry] = []
        for entry in self._all_display_entries():
            tool_name = config_tool(entry)
            fmt_label = FORMAT_LABELS.get(entry.fmt, entry.fmt.upper())
            if category not in ("全部分类", entry.category):
                continue
            if tool not in ("全部工具", tool_name):
                continue
            if fmt not in ("全部类型", fmt_label):
                continue
            haystack = f"{entry.name} {entry.path} {entry.category} {tool_name} {fmt_label}".lower()
            if query and query not in haystack:
                continue
            an = entry.analysis
            if status == "可编辑" and (not entry.editable or entry.deleted):
                continue
            if status == "需管理员" and not entry.requires_admin:
                continue
            if status == "只读 / 敏感" and not (entry.read_only or entry.sensitive):
                continue
            if status == "有风险" and not (an and an.risk):
                continue
            if status == "未备份" and (entry.has_backup or entry.deleted):
                continue
            if status == "已删除" and not entry.deleted:
                continue
            result.append(entry)
        return result

    def _entry_status_text(self, entry: ConfigEntry) -> str:
        tags: list[str] = []
        if entry.deleted:
            tags.append("已删除")
        elif entry.read_only:
            tags.append("只读")
        elif entry.editable:
            tags.append("可编辑")
        if entry.requires_admin:
            tags.append("需管理员")
        if entry.sensitive:
            tags.append("敏感")
        if entry.analysis and entry.analysis.risk:
            tags.append("有风险")
        if entry.generated:
            tags.append("自动生成")
        if not tags:
            return tr("正常")
        return " · ".join(tr(tag) for tag in tags)

    def _risk_issue_text(self, entry: ConfigEntry) -> tuple[str, int, str]:
        if not entry.analysis:
            return "—", 0, ""
        issues = [i for i in entry.analysis.issues if i.severity in ("error", "warn")]
        if not issues:
            return "—", 0, ""
        tooltip = "\n".join(
            f"[{tr(i.kind)}] {_analysis_text(i.message)}" for i in issues[:12]
        )
        return str(len(issues)), len(issues), tooltip

    def _table_signature(self) -> tuple:
        items = []
        for e in self._all_display_entries():
            risk = bool(e.analysis and e.analysis.risk)
            items.append((e.path, e.exists, e.deleted, e.editable, e.read_only,
                          e.requires_admin, e.sensitive, e.has_backup, risk, int(e.mtime or 0),
                          e.size, e.mode, len(e.analysis.issues) if e.analysis else 0))
        return tuple(sorted(items))

    def _iter_tree_items(self):
        def walk(item):
            yield item
            for i in range(item.childCount()):
                yield from walk(item.child(i))
        for i in range(self.tree.topLevelItemCount()):
            yield from walk(self.tree.topLevelItem(i))

    @staticmethod
    def _item_ancestors_expanded(item: QTreeWidgetItem) -> bool:
        parent = item.parent()
        while parent is not None:
            if not parent.isExpanded():
                return False
            parent = parent.parent()
        return True

    def _folder_items_with_children(self) -> list[QTreeWidgetItem]:
        return [
            it for it in self._iter_tree_items()
            if it.data(0, FOLDER_ROLE) is not None and it.childCount() > 0
        ]

    def _update_expand_button(self) -> None:
        folders = self._folder_items_with_children()
        has_expanded = any(it.isExpanded() for it in folders)
        self.expand_all_btn.setText("折叠全部" if has_expanded else "展开全部")
        self.expand_all_btn.setToolTip(
            "折叠所有目录节点" if has_expanded else "展开所有目录节点"
        )

    def _on_tree_expansion_changed(self, *_args) -> None:
        self._update_expand_button()

    def _toggle_expand_all(self) -> None:
        folders = self._folder_items_with_children()
        if not folders:
            return
        expand = not any(it.isExpanded() for it in folders)
        self.tree.setUpdatesEnabled(False)
        for it in folders:
            it.setExpanded(expand)
        self.tree.setUpdatesEnabled(True)
        self._update_expand_button()

    def _file_items_under(self, item) -> list[QTreeWidgetItem]:
        result: list[QTreeWidgetItem] = []
        def walk(it):
            if it.data(0, FOLDER_ROLE) is None and it.data(0, Qt.ItemDataRole.UserRole):
                result.append(it)
            for i in range(it.childCount()):
                walk(it.child(i))
        walk(item)
        return result

    @staticmethod
    def _generic_folder_chain(parent: Path) -> list[tuple[str, str]]:
        parts = parent.parts
        if not parts:
            return [(str(parent), str(parent))]
        anchor = parent.anchor
        if anchor:
            cur = Path(anchor)
            chain = [(str(cur), str(cur))]
            rest = parts[1:]
        else:
            cur = Path(parts[0])
            chain = [(str(cur), str(cur))]
            rest = parts[1:]
        for part in rest:
            cur = cur / part
            chain.append((str(cur), part))
        return chain

    def _folder_chain_for(self, entry: ConfigEntry) -> list[tuple[str, str]]:
        home = Path.home()
        p = Path(entry.path)
        parent = p.parent
        if is_system_config_path(p):
            if platform_support.is_macos() and str(p).startswith("/etc/"):
                chain = [("/etc", "/etc")]
                cur = Path("/etc")
                try:
                    for part in parent.relative_to("/etc").parts:
                        cur = cur / part
                        chain.append((str(cur), part))
                except ValueError:
                    pass
                return chain
            return self._generic_folder_chain(parent)
        try:
            rel_parent = parent.relative_to(home)
        except ValueError:
            return self._generic_folder_chain(parent)
        chain = [(str(home), "~")]
        if str(rel_parent) != ".":
            cur = home
            for part in rel_parent.parts:
                cur = cur / part
                chain.append((str(cur), part))
        return chain

    def _refresh_folder_checks(self) -> None:
        def compute(item) -> tuple[int, int]:
            folder = item.data(0, FOLDER_ROLE)
            if folder is not None:
                total = checked = 0
                for i in range(item.childCount()):
                    t, c = compute(item.child(i))
                    total += t
                    checked += c
                if total:
                    state = (Qt.CheckState.Checked if checked == total else
                             Qt.CheckState.Unchecked if checked == 0 else
                             Qt.CheckState.PartiallyChecked)
                    item.setCheckState(0, state)
                return total, checked
            path = item.data(0, Qt.ItemDataRole.UserRole)
            if path:
                return 1, (1 if item.checkState(0) == Qt.CheckState.Checked else 0)
            return 0, 0
        for i in range(self.tree.topLevelItemCount()):
            compute(self.tree.topLevelItem(i))

    def _rebuild_table(self, *_args, force: bool = False, preserve_selection: bool = True) -> None:
        sig = (
            self._table_signature(), self.search.text(),
            combo_source_text(self.category_filter),
            combo_source_text(self.tool_filter),
            combo_source_text(self.format_filter),
            combo_source_text(self.status_filter),
        )
        if not force and sig == self._tree_sig:
            return
        self._tree_sig = sig
        selected = self._selected_path
        entries = self._filtered_entries()
        tree = self.tree
        header = tree.header()
        sort_section = header.sortIndicatorSection() if header.isSortIndicatorShown() else 9
        sort_order = header.sortIndicatorOrder()

        collapsed_folders: set[str] = set()
        for existing in self._iter_tree_items():
            folder = existing.data(0, FOLDER_ROLE)
            if folder is not None and existing.childCount() and not existing.isExpanded():
                collapsed_folders.add(folder)

        tree.blockSignals(True)
        tree.setUpdatesEnabled(False)
        tree.setSortingEnabled(False)
        tree.clear()
        folder_items: dict[str, QTreeWidgetItem] = {}

        def ensure_folder(chain: list[tuple[str, str]]) -> QTreeWidgetItem:
            parent_item = None
            for folder_path, label in chain:
                item = folder_items.get(folder_path)
                if item is None:
                    item = SortableTreeWidgetItem([
                        label, "", "", "", platform_support.shorten_home(folder_path),
                        "", "", "", "", "",
                    ])
                    for col in range(10):
                        item.setData(
                            col, Qt.ItemDataRole.TextAlignmentRole,
                            ALIGN_LEFT if col not in (6, 8) else ALIGN_RIGHT,
                        )
                    item.setSizeHint(0, QSize(0, 40))
                    item.setData(0, FOLDER_ROLE, folder_path)
                    item.setData(0, SORT_ROLE, (1, label.lower()))
                    item.setData(1, SORT_ROLE, "")
                    item.setData(2, SORT_ROLE, 0)
                    item.setData(3, SORT_ROLE, "")
                    item.setData(4, SORT_ROLE, label.lower())
                    for col in (5, 6, 7, 8, 9):
                        item.setData(col, SORT_ROLE, "")
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    font = item.font(0)
                    font.setBold(True)
                    item.setFont(0, font)
                    item.setForeground(0, QColor(theme.TEXT_SECONDARY))
                    item.setForeground(2, QColor(theme.TEXT_MUTED))
                    item.setForeground(4, QColor(theme.TEXT_MUTED))
                    item.setToolTip(0, folder_path)
                    item.setToolTip(4, folder_path)
                    if parent_item is None:
                        tree.addTopLevelItem(item)
                    else:
                        parent_item.addChild(item)
                    folder_items[folder_path] = item
                parent_item = item
            return parent_item

        for entry in entries:
            folder_item = ensure_folder(self._folder_chain_for(entry))
            tool_name = config_tool(entry)
            tool_display = tr(tool_name)
            fmt_label = FORMAT_LABELS.get(entry.fmt, entry.fmt.upper())
            directory = config_directory(entry)
            status_text = self._entry_status_text(entry)
            issue_text, issue_count, issue_tip = self._risk_issue_text(entry)
            backup_text = (
                tr("已备份") if entry.has_backup
                else ("—" if entry.deleted else tr("未备份"))
            )
            base_name = Path(entry.path).name
            file_label = base_name + (tr("（已删除）") if entry.deleted else "")
            file_tip = entry.path + (
                tr("\n已删除，可从历史版本恢复") if entry.deleted else ""
            )
            cells = [
                (file_label, base_name.lower(), ALIGN_LEFT, file_tip),
                (tool_display, tool_name.lower(), ALIGN_CENTER,
                 tr("所属工具标识：{0}").format(tool_display)),
                (tool_display, tool_name.lower(), ALIGN_LEFT,
                 tr("所属工具：{0}").format(tool_display)),
                (fmt_label, fmt_label, ALIGN_LEFT,
                 tr("格式：{0}").format(entry.fmt)),
                (directory, directory.lower(), ALIGN_LEFT, str(Path(entry.path).parent)),
                (status_text, status_text, ALIGN_LEFT, status_text),
                (issue_text, issue_count, ALIGN_RIGHT,
                 issue_tip or tr("未发现异常")),
                (backup_text, 1 if entry.has_backup else 0, ALIGN_LEFT,
                 tr("已有历史备份") if entry.has_backup
                 else tr("尚无历史备份；保存修改前会自动备份")),
                (format_size(entry.size), entry.size, ALIGN_RIGHT,
                 tr("{0} 字节").format(entry.size)),
                (format_time(entry.mtime), float(entry.mtime or 0), ALIGN_LEFT,
                 format_time(entry.mtime)),
            ]
            item = SortableTreeWidgetItem([c[0] for c in cells])
            item.setSizeHint(0, QSize(0, 40))
            for col, (text, sort_value, align, tip) in enumerate(cells):
                item.setData(col, Qt.ItemDataRole.TextAlignmentRole, align)
                item.setData(col, SORT_ROLE, sort_value)
                item.setToolTip(col, tip)
            item.setData(0, Qt.ItemDataRole.UserRole, entry.path)
            item.setData(1, LOGO_KEY_ROLE, logo_key_for_category(tool_name) or "")
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                0,
                Qt.CheckState.Checked if entry.path in self._checked_paths
                else Qt.CheckState.Unchecked,
            )
            if entry.deleted:
                item.setForeground(0, QColor(theme.TEXT_MUTED))
            if entry.analysis and entry.analysis.risk:
                item.setForeground(5, QColor(theme.RED))
            elif entry.sensitive or entry.read_only:
                item.setForeground(5, QColor(theme.AMBER))
            elif entry.editable:
                item.setForeground(5, QColor(theme.GREEN))
            if issue_count:
                item.setForeground(6, QColor(theme.RED))
            if not entry.has_backup and not entry.deleted:
                item.setForeground(7, QColor(theme.AMBER))
            elif entry.has_backup:
                item.setForeground(7, QColor(theme.tone("sky")[0]))
            if folder_item is None:
                tree.addTopLevelItem(item)
            else:
                folder_item.addChild(item)

        # Fill folder summaries and check states bottom-up.
        def finalize_folder(item) -> tuple[int, int]:
            folder = item.data(0, FOLDER_ROLE)
            if folder is None:
                return 1, (1 if item.checkState(0) == Qt.CheckState.Checked else 0)
            total = checked = 0
            for i in range(item.childCount()):
                t, c = finalize_folder(item.child(i))
                total += t
                checked += c
            item.setText(2, f"{total} 项")
            item.setData(2, SORT_ROLE, total)
            state = (Qt.CheckState.Checked if total and checked == total else
                     Qt.CheckState.Unchecked if checked == 0 else
                     Qt.CheckState.PartiallyChecked)
            item.setCheckState(0, state)
            return total, checked

        for i in range(tree.topLevelItemCount()):
            finalize_folder(tree.topLevelItem(i))

        def set_folder_expansion(item):
            folder = item.data(0, FOLDER_ROLE)
            if folder is not None:
                if item.childCount():
                    item.setExpanded(folder not in collapsed_folders)
                for i in range(item.childCount()):
                    set_folder_expansion(item.child(i))
        for i in range(tree.topLevelItemCount()):
            set_folder_expansion(tree.topLevelItem(i))
        self._update_expand_button()

        tree.setSortingEnabled(True)
        if sort_section >= 0:
            tree.sortItems(sort_section, sort_order)
        tree.setUpdatesEnabled(True)
        tree.blockSignals(False)
        self.table_empty.set_shown(len(entries) == 0)
        self._visible_file_count = len(entries)

        selected_item = None
        if preserve_selection and selected:
            for item in self._iter_tree_items():
                if item.data(0, FOLDER_ROLE) is None and item.data(0, Qt.ItemDataRole.UserRole) == selected:
                    selected_item = item
                    break
            if selected_item is None:
                self._selected_path = None
                self._clear_detail()
            else:
                tree.setCurrentItem(selected_item)
                selected_item.setSelected(True)
                if self._item_ancestors_expanded(selected_item):
                    tree.scrollToItem(selected_item)
        elif selected is None and preserve_selection and entries:
            first_file = next((item for item in self._iter_tree_items()
                               if item.data(0, FOLDER_ROLE) is None
                               and item.data(0, Qt.ItemDataRole.UserRole)), None)
            if first_file is not None:
                tree.setCurrentItem(first_file)
                first_file.setSelected(True)
                if self._item_ancestors_expanded(first_file):
                    tree.scrollToItem(first_file)
        if collapsed_folders:
            tree.blockSignals(True)
            for folder_path in collapsed_folders:
                folder_item = folder_items.get(folder_path)
                if folder_item is not None and folder_item.childCount():
                    folder_item.setExpanded(False)
            tree.blockSignals(False)
            self._update_expand_button()
        self._update_batch_buttons()

    def _on_tree_item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        if column != 0 or self._updating_checks:
            return
        self._updating_checks = True
        try:
            folder = item.data(0, FOLDER_ROLE)
            if folder is not None:
                check_all = item.checkState(0) != Qt.CheckState.Unchecked
                for file_item in self._file_items_under(item):
                    path = file_item.data(0, Qt.ItemDataRole.UserRole)
                    if not path:
                        continue
                    file_item.setCheckState(
                        0, Qt.CheckState.Checked if check_all else Qt.CheckState.Unchecked
                    )
                    if check_all:
                        self._checked_paths.add(path)
                    else:
                        self._checked_paths.discard(path)
                self._refresh_folder_checks()
            else:
                path = item.data(0, Qt.ItemDataRole.UserRole)
                if path:
                    if item.checkState(0) == Qt.CheckState.Checked:
                        self._checked_paths.add(path)
                    else:
                        self._checked_paths.discard(path)
                    self._refresh_folder_checks()
        finally:
            self._updating_checks = False
        self._update_batch_buttons()

    def _selected_table_paths(self) -> list[str]:
        paths: list[str] = []
        for item in self.tree.selectedItems():
            if item.data(0, FOLDER_ROLE) is not None:
                continue
            path = item.data(0, Qt.ItemDataRole.UserRole)
            if path:
                paths.append(path)
        return paths

    def _target_paths(self) -> list[str]:
        valid = set(self._entries) | set(self._deleted)
        checked = [p for p in self._checked_paths if p in valid]
        if checked:
            return checked
        return self._selected_table_paths()

    def _update_batch_buttons(self) -> None:
        selected = self._selected_table_paths()
        checked = [p for p in self._checked_paths if self._get_entry(p) is not None]
        if checked:
            self.batch_label.setText(f"已勾选 {len(checked)} 项")
        elif selected:
            self.batch_label.setText(f"已选 {len(selected)} 行")
        else:
            self.batch_label.setText("未选择")
        has_target = bool(self._target_paths())
        self.batch_backup_btn.setEnabled(has_target)
        self.batch_open_btn.setEnabled(has_target)
        self.clear_check_btn.setEnabled(bool(self._checked_paths))
        self.select_all_btn.setEnabled(getattr(self, "_visible_file_count", 0) > 0)

    def _check_all_visible(self) -> None:
        self.tree.blockSignals(True)
        try:
            for item in self._iter_tree_items():
                if item.data(0, FOLDER_ROLE) is not None:
                    continue
                path = item.data(0, Qt.ItemDataRole.UserRole)
                if path:
                    self._checked_paths.add(path)
                    item.setCheckState(0, Qt.CheckState.Checked)
            self._refresh_folder_checks()
        finally:
            self.tree.blockSignals(False)
        self._update_batch_buttons()

    def _clear_checked(self) -> None:
        self._checked_paths.clear()
        self.tree.blockSignals(True)
        try:
            for item in self._iter_tree_items():
                item.setCheckState(0, Qt.CheckState.Unchecked)
        finally:
            self.tree.blockSignals(False)
        self._update_batch_buttons()

    def _batch_backup(self) -> None:
        paths = self._target_paths()
        if not paths:
            return
        count = 0
        skipped = 0
        for path in paths:
            entry = self._get_entry(path)
            if entry is None or entry.deleted or not entry.exists:
                skipped += 1
                continue
            try:
                content = Path(path).read_bytes()
            except OSError:
                skipped += 1
                continue
            version = self.store.backup(
                path, content, reason="批量手动备份", source="配置中心",
                mode=entry.mode, allow_duplicate=True,
            )
            if version is None:
                skipped += 1
                continue
            self.store.add_event(path, "手动备份", "配置中心", "批量备份所选配置")
            count += 1
        self._tree_sig = None
        self.refresh_scan(manual=False, force=True)
        if skipped:
            message = f"批量备份完成：已备份 {count} 个配置，跳过 {skipped} 个（已删除或无法读取）"
        else:
            message = f"批量备份完成：已备份 {count} 个配置"
        self._show_notice(message, warn=False)

    def _open_target_folders(self) -> None:
        paths = self._target_paths()
        if not paths:
            return
        opened: list[str] = []
        for path in paths:
            parent = Path(path).parent
            if not parent.exists():
                continue
            key = str(parent)
            if key in opened:
                continue
            opened.append(key)
            QDesktopServices.openUrl(QUrl.fromLocalFile(key))
            if len(opened) >= 6:
                break
        if opened:
            self.list_note.setText(f"已打开 {len(opened)} 个配置目录")

    def _open_current_folder(self) -> None:
        if not self._selected_path:
            return
        parent = Path(self._selected_path).parent
        if parent.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(parent)))
            self.list_note.setText(f"已打开目录：{parent}")

    def _reset_filters(self) -> None:
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        for combo in (self.category_filter, self.tool_filter,
                      self.format_filter, self.status_filter):
            combo.blockSignals(True)
            combo.setCurrentIndex(0)
            combo.blockSignals(False)
        self._rebuild_table(force=True, preserve_selection=True)

    def _show_table_context_menu(self, pos) -> None:
        item = self.tree.itemAt(pos)
        if item is None:
            return
        folder = item.data(0, FOLDER_ROLE)
        menu = QMenu(self)
        if folder is not None:
            act_toggle = menu.addAction("折叠此文件夹" if item.isExpanded() else "展开此文件夹")
            act_check = menu.addAction(
                "取消勾选此文件夹" if item.checkState(0) == Qt.CheckState.Checked
                else "勾选此文件夹"
            )
            menu.addSeparator()
            act_open_folder = menu.addAction(platform_support.open_folder_action_text(True))
            chosen = menu.exec(self.tree.viewport().mapToGlobal(pos))
            if chosen is act_toggle:
                item.setExpanded(not item.isExpanded())
            elif chosen is act_check:
                new_state = (Qt.CheckState.Unchecked
                             if item.checkState(0) == Qt.CheckState.Checked
                             else Qt.CheckState.Checked)
                item.setCheckState(0, new_state)
            elif chosen is act_open_folder:
                if Path(folder).exists():
                    QDesktopServices.openUrl(QUrl.fromLocalFile(folder))
            return

        selected_items = [
            it for it in self.tree.selectedItems()
            if it.data(0, FOLDER_ROLE) is None and it.data(0, Qt.ItemDataRole.UserRole)
        ]
        if item not in selected_items:
            self.tree.clearSelection()
            self.tree.setCurrentItem(item)
            item.setSelected(True)
            selected_items = [item]
        path = item.data(0, Qt.ItemDataRole.UserRole)
        if not path:
            return
        entry = self._get_entry(path)
        multi = len(selected_items) > 1 or len(self._checked_paths) > 1
        act_detail = act_finder = act_copy = act_backup = None
        act_open_all = act_backup_all = act_clear = None
        if multi:
            target_n = len(self._target_paths())
            act_open_all = menu.addAction(f"打开所选 {target_n} 项所在目录")
            act_backup_all = menu.addAction(f"批量备份所选 {target_n} 项")
            if self._checked_paths:
                menu.addSeparator()
                act_clear = menu.addAction("清除勾选")
        else:
            act_detail = menu.addAction("查看详情")
            act_finder = menu.addAction(platform_support.open_folder_action_text(False))
            act_copy = menu.addAction("复制完整路径")
            if entry is not None and not entry.deleted:
                act_backup = menu.addAction("备份当前版本")
        chosen = menu.exec(self.tree.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        if chosen is act_detail:
            self._on_selection_changed()
        elif chosen is act_finder:
            parent = Path(path).parent
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(parent)))
        elif chosen is act_copy:
            QApplication.clipboard().setText(path)
            self.list_note.setText(f"已复制路径：{path}")
        elif act_backup is not None and chosen is act_backup:
            self._manual_backup()
        elif chosen is act_open_all:
            self._open_target_folders()
        elif chosen is act_backup_all:
            self._batch_backup()
        elif chosen is act_clear:
            self._clear_checked()

    def select_path(self, path: str) -> None:
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        for combo in (self.category_filter, self.tool_filter,
                      self.format_filter, self.status_filter):
            combo.blockSignals(True)
            combo.setCurrentIndex(0)
            combo.blockSignals(False)
        self._rebuild_table(force=True, preserve_selection=False)
        for item in self._iter_tree_items():
            if (item.data(0, FOLDER_ROLE) is None
                    and item.data(0, Qt.ItemDataRole.UserRole) == path):
                parent = item.parent()
                while parent is not None:
                    parent.setExpanded(True)
                    parent = parent.parent()
                self.tree.setCurrentItem(item)
                item.setSelected(True)
                self.tree.scrollToItem(item)
                return

    # ------------------------------------------------------------------ selection
    def _on_selection_changed(self) -> None:
        self._update_batch_buttons()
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
        self._update_batch_buttons()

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
        if entry.requires_admin:
            badges.append("需管理员")
        if entry.sensitive:
            badges.append("敏感")
        if entry.analysis and entry.analysis.risk:
            badges.append("有风险")
        if entry.has_backup:
            badges.append("已备份")
        else:
            badges.append("未备份")
        tones = {
            "可编辑": "green",
            "需管理员": "blue",
            "只读": "slate",
            "敏感": "amber",
            "有风险": "red",
            "已备份": "sky",
            "未备份": "amber",
            "已删除": "red",
        }
        badge_html = " ".join(
            "<span style='color:{0};background:{1};border:1px solid {2};"
            "border-radius:9px;padding:2px 8px;font-size:11px;font-weight:600;'>"
            "{3}</span>".format(
                *theme.source_tone(tones.get(b, "slate")), html.escape(tr(b))
            )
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
        self.meta_labels["所属工具"].setText(tr(config_tool(entry)))
        self.meta_labels["类别 / 格式"].setText(
            f"{tr(entry.category)} · {FORMAT_LABELS.get(entry.fmt, entry.fmt)}"
        )

        self._set_action_state(entry)
        if not keep_editor:
            self._set_editor_format(entry.fmt)
            if entry.deleted:
                set_plain_text_source(
                    self.editor,
                    "[文件已删除] 请切换到「历史版本」标签页恢复历史备份。",
                )
            else:
                content_text = display_content(
                    entry, reveal_sensitive=self._reveal_sensitive
                )
                if (entry.binary or entry.content is None
                        or content_text == _FULL_MASK_PLACEHOLDER):
                    set_plain_text_source(self.editor, content_text)
                else:
                    self.editor.setPlainText(content_text)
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

    def apply_app_theme(self) -> None:
        if hasattr(self, "editor"):
            self._apply_editor_theme()
        if hasattr(self, "notice_label"):
            self._apply_notice_theme()
        if self._highlighter is not None:
            self._highlighter.apply_app_theme()
        if hasattr(self, "tree"):
            self._rebuild_table(force=True)
            if self._selected_path:
                self._populate_detail(self._selected_path, keep_editor=True)

    def apply_language(self) -> None:
        if not hasattr(self, "list_note"):
            return
        self._update_filter_options()
        self._update_list_note()
        self._rebuild_table(force=True)
        self._refresh_events_table()
        if self._selected_path:
            self._populate_detail(self._selected_path, keep_editor=True)

    def _apply_editor_theme(self) -> None:
        self.editor.setStyleSheet(
            f"QPlainTextEdit {{ background: {theme.SURFACE_EDITOR};"
            f" border: 1px solid {theme.BORDER};"
            "border-radius: 10px; padding: 10px 12px;"
            f" color: {theme.TEXT}; font-size: 12px; }}"
        )

    def _set_editor_format(self, fmt: str) -> None:
        if self._highlighter is not None:
            try:
                self._highlighter.setDocument(None)
            except Exception:
                pass
        self._highlighter = ConfigHighlighter(self.editor.document(), fmt)

    def _set_action_state(self, entry: ConfigEntry | None) -> None:
        if entry is None:
            for btn in (self.edit_btn, self.save_btn, self.cancel_btn,
                        self.open_folder_btn, self.backup_btn,
                        self.diff_btn, self.reveal_btn):
                btn.setEnabled(False)
            self.edit_btn.setToolTip("")
            return
        locked = _windows_entry_locked(entry)
        writable = ((not entry.deleted) and not locked
                    and (os.access(entry.path, os.W_OK) or entry.requires_admin))
        can_edit = (writable and not entry.binary and entry.content is not None)
        self.edit_btn.setEnabled(can_edit and not self._editing)
        if locked:
            self.edit_btn.setToolTip(
                "Windows 版本对系统 / 只读配置仅提供只读监控，不提供提权写入"
            )
        elif entry.requires_admin:
            self.edit_btn.setToolTip("系统配置文件：可在软件内编辑，保存时需要输入管理员密码")
        elif not writable:
            self.edit_btn.setToolTip("该文件当前用户没有写权限")
        elif entry.read_only or entry.sensitive:
            self.edit_btn.setToolTip("该文件为只读/敏感配置，编辑前需要额外确认")
        else:
            self.edit_btn.setToolTip("在软件内编辑此配置；保存前自动备份")
        self.save_btn.setEnabled(self._editing)
        self.cancel_btn.setEnabled(self._editing)
        self.open_folder_btn.setEnabled(Path(entry.path).parent.exists())
        self.backup_btn.setEnabled(not entry.deleted and entry.content is not None)
        self.diff_btn.setEnabled(bool(self.store.versions(entry.path)))
        self.reveal_btn.setEnabled(bool(entry.sensitive) and not entry.deleted)
        self.reveal_btn.setText("隐藏敏感" if self._reveal_sensitive else "显示敏感")

    def _show_notice(self, message: str, *, warn: bool = False) -> None:
        self.notice_label.setText(message)
        self.notice_label._notice_warn = warn
        self._apply_notice_theme()
        self.notice_label.show()

    def _apply_notice_theme(self) -> None:
        warn = bool(getattr(self.notice_label, "_notice_warn", False))
        if warn:
            fg, bg, border = (
                theme.WARN_FG, theme.WARN_BG, theme.WARN_BORDER
            )
        else:
            fg, bg, border = (
                theme.TEXT_SOFT, theme.SURFACE_ALT, theme.BORDER
            )
        self.notice_label.setStyleSheet(
            f"color:{fg}; background:{bg}; border:1px solid {border}; "
            "border-radius:8px; padding:6px 10px; font-size:11px;"
        )

    # ------------------------------------------------------------------ analysis
    def _populate_analysis(self, entry: ConfigEntry) -> None:
        an = entry.analysis or self._analyses.get(entry.path) or analyze_entry(entry)
        parts: list[str] = []
        color = {
            "error": theme.source_color("DANGER_FG"),
            "warn": theme.source_color("WARN_FG"),
            "info": theme.source_color("TEXT_SOFT"),
        }
        label = {"error": tr("错误"), "warn": tr("警告"), "info": tr("提示")}

        # health issues
        parts.append(
            "<h3 style='margin:4px 0 8px 0;'>" + tr("配置健康检查") + "</h3>"
        )
        if an.issues:
            rows = []
            for issue in an.issues:
                rows.append(
                    f"<li style='margin:3px 0;color:{color.get(issue.severity, theme.source_color('TEXT_SOFT'))};'>"
                    f"<b>[{label.get(issue.severity, issue.severity)}] "
                    f"{html.escape(tr(issue.kind))}</b>{html.escape(colon_separator())}"
                    f"{html.escape(_analysis_text(issue.message))}</li>"
                )
            parts.append(
                "<ul style='margin:0 0 10px 16px;padding:0;'>"
                + "".join(rows)
                + "</ul>"
            )
        else:
            parts.append(
                f"<div style='color:{theme.source_tone('green', 0)};margin-bottom:10px;'>"
                + tr("✓ 未发现明显问题")
                + "</div>"
            )

        # syntax
        parts.append(
            "<h3 style='margin:10px 0 6px 0;'>" + tr("语法检查") + "</h3>"
        )
        if an.syntax_ok:
            parts.append(
                f"<div style='color:{theme.source_tone('green', 0)};'>"
                + tr("✓ 语法有效（{0}）").format(entry.fmt)
                + "</div>"
            )
        else:
            syntax_text = join_clauses(
                [tr(err) for err in an.syntax_errors]
            ) or tr("语法错误")
            parts.append(
                f"<div style='color:{theme.source_color('DANGER_FG')};'>✗ "
                + html.escape(syntax_text)
                + "</div>"
            )

        # sensitive
        parts.append(
            "<h3 style='margin:12px 0 6px 0;'>" + tr("敏感信息") + "</h3>"
        )
        if entry.sensitive and an.sensitive_hits:
            rows = [
                "<li>"
                + html.escape(tr("第 {0} 行：{1}").format(ln, tr(kind)))
                + "</li>"
                for ln, kind in an.sensitive_hits[:12]
            ]
            parts.append(
                f"<ul style='margin:0 0 8px 16px;padding:0;color:{theme.source_color('WARN_FG')};'>"
                + "".join(rows)
                + "</ul>"
            )
        elif entry.sensitive:
            parts.append(
                f"<div style='color:{theme.source_color('WARN_FG')};'>"
                + tr("该文件按敏感文件规则脱敏（私钥 / 凭据 / 历史等）。")
                + "</div>"
            )
        else:
            parts.append(
                f"<div style='color:{theme.source_color('TEXT_SECONDARY')};'>"
                + tr("未检测到明显敏感凭据")
                + "</div>"
            )

        # recognized env vars
        parts.append(
            "<h3 style='margin:12px 0 6px 0;'>"
            + tr("识别到的环境变量")
            + "</h3>"
        )
        if an.env_vars:
            rows = []
            for key, val in list(an.env_vars.items())[:30]:
                descr = tr(an.env_var_descriptions.get(key, "环境变量"))
                masked_val = val if key.upper() not in {"OPENAI_API_KEY", "ANTHROPIC_API_KEY",
                                                          "DEEPSEEK_API_KEY", "TOKEN"} else "••••••"
                rows.append(
                    f"<tr><td style='padding:2px 10px 2px 0;color:{theme.source_color('ACCENT_HOVER')};font-weight:600;'>"
                    f"{html.escape(key)}</td>"
                    f"<td style='padding:2px 10px 2px 0;color:{theme.source_color('TEXT_SECONDARY')};'>{html.escape(descr)}</td>"
                    f"<td style='padding:2px 0;color:{theme.source_color('TEXT_BODY')};'>{html.escape(masked_val[:120])}</td></tr>"
                )
            parts.append(
                "<table style='border-collapse:collapse;margin-bottom:8px;'>"
                + "".join(rows)
                + "</table>"
            )
            if any(k in an.env_vars for k in ("PATH", "HTTP_PROXY", "HTTPS_PROXY")):
                keys = [k for k in ("PATH", "HTTP_PROXY", "HTTPS_PROXY") if k in an.env_vars]
                parts.append(
                    f"<div style='color:{theme.source_color('TEXT_SOFT')};margin-bottom:8px;'>"
                    + tr("重点识别：")
                    + join_list(
                        parenthetical(
                            k,
                            tr(an.env_var_descriptions.get(k, "环境变量")),
                        )
                        for k in keys
                    )
                    + "</div>"
                )
        else:
            parts.append(
                f"<div style='color:{theme.source_color('TEXT_SECONDARY')};'>"
                + tr("未识别到 KEY=VALUE 形式的环境变量")
                + "</div>"
            )

        # duplicates
        if an.duplicates:
            parts.append(
                "<h3 style='margin:12px 0 6px 0;'>" + tr("重复配置") + "</h3>"
            )
            parts.append(
                f"<ul style='margin:0 0 8px 16px;padding:0;color:{theme.source_color('WARN_FG')};'>"
                + "".join(
                    f"<li>{html.escape(_analysis_text(d))}</li>"
                    for d in an.duplicates
                )
                + "</ul>"
            )

        # relations
        parts.append(
            "<h3 style='margin:12px 0 6px 0;'>"
            + tr("配置文件关联关系")
            + "</h3>"
        )
        if an.relations:
            rows = []
            for other_path, kind in an.relations[:30]:
                other = self._get_entry(other_path)
                name = other.display_name if other is not None else other_path
                href = "cfg:" + quote(other_path)
                rows.append(
                    f"<li style='margin:3px 0;'><a href='{href}' style='color:{theme.source_color('ACCENT')};'>"
                    f"{html.escape(name)}</a> "
                    f"<span style='color:{theme.source_color('TEXT_SECONDARY')};'>· {html.escape(tr(kind))}</span></li>"
                )
            parts.append(
                "<ul style='margin:0 0 8px 16px;padding:0;'>"
                + "".join(rows)
                + "</ul>"
            )
        else:
            parts.append(
                f"<div style='color:{theme.source_color('TEXT_SECONDARY')};'>"
                + tr("未发现与其他配置文件的引用或共享关系")
                + "</div>"
            )

        if an.sensitive_hits:
            parts.append(
                "<h3 style='margin:12px 0 6px 0;'>" + tr("脱敏预览") + "</h3>"
            )
            preview = redact_text(entry.text or "")[:3000]
            parts.append(
                "<pre style='white-space:pre-wrap;background:"
                f"{theme.source_color('SURFACE_ALT')};padding:8px;"
                f"border:1px solid {theme.source_color('BORDER')};"
                "border-radius:8px;font-size:11px;'>"
                + html.escape(preview)
                + "</pre>"
            )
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
            item2.setData(
                Qt.ItemDataRole.TextAlignmentRole,
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            )
            self.history_table.setItem(row, 2, item2)
            self.history_table.setItem(row, 3, QTableWidgetItem(version.source))
        self.history_table.blockSignals(False)
        self._update_history_buttons()

    def _update_history_buttons(self) -> None:
        has_sel = self.history_table.currentRow() >= 0 and bool(self._selected_path)
        entry = self._get_entry(self._selected_path) if self._selected_path else None
        can_restore = has_sel and not (entry is not None and _windows_entry_locked(entry))
        self.restore_btn.setEnabled(can_restore)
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
            change_text = tr(ev.get("change", ""))
            self.events_table.setItem(row, 2, QTableWidgetItem(change_text))
            source_text = _event_source_text(ev.get("source", ""))
            detail_text = tr(ev.get("detail", "")) if ev.get("detail") else ""
            if source_text and detail_text:
                detail = f"{source_text} · {detail_text}"
            else:
                detail = source_text or detail_text
            self.events_table.setItem(row, 3, QTableWidgetItem(detail))

    # ------------------------------------------------------------------ editing
    def _start_edit(self) -> None:
        if not self._selected_path:
            return
        entry = self._get_entry(self._selected_path)
        if entry is None or entry.deleted or entry.content is None or entry.binary:
            return
        if _windows_entry_locked(entry):
            self._show_notice(
                "Windows 版本对系统 / 只读配置文件仅提供只读监控，不支持在应用内编辑。",
                warn=True,
            )
            return
        if entry.read_only or entry.sensitive:
            reason = tr("只读目录" if entry.read_only else "敏感信息")
            ret = QMessageBox.warning(
                self, "确认编辑敏感 / 只读配置",
                tr(
                    "该配置文件被标记为「{0}」：\n{1}\n\n"
                    "继续编辑需要再次确认；保存前会自动备份当前内容。\n是否继续？"
                ).format(reason, entry.path),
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
        self.reveal_btn.setText("隐藏敏感")
        if entry.requires_admin and not platform_support.is_windows():
            self._show_notice(
                "正在编辑系统配置文件。保存时会弹出管理员密码输入框，"
                "并在修改前自动创建备份。",
                warn=False,
            )
        else:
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
        if _windows_entry_locked(entry):
            QMessageBox.warning(
                self, "只读配置",
                "Windows 版本对系统 / 只读配置文件仅提供只读监控，不会写入修改。",
            )
            return
        new_text = self.editor.toPlainText()
        new_bytes = new_text.encode("utf-8")

        # permission checks
        if not path.exists():
            QMessageBox.warning(self, "保存失败", "文件已不存在，无法保存。请从历史版本恢复。")
            return
        needs_admin = bool(entry.requires_admin) and not platform_support.is_windows()
        if not needs_admin and not os.access(path, os.W_OK):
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
            detail = join_clauses(
                [tr(err) for err in probe_analysis.syntax_errors[:3]]
            ) or tr("语法检查未通过")
            ret = QMessageBox.question(
                self, tr("语法检查未通过"),
                tr("检测到配置语法问题：\n{0}\n\n仍要保存吗？").format(detail),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ret != QMessageBox.StandardButton.Yes:
                return

        admin_native = False
        admin_password: str | None = None
        if needs_admin:
            dialog = PasswordDialog(
                self,
                heading="修改系统配置文件需要管理员密码",
                subtitle=(
                    f"即将写入系统配置文件：\n{entry.path}\n\n"
                    "请输入管理员密码，或使用 macOS 自带的系统密码提示。"
                    "保存前会自动创建修改前备份；密码不会经过本应用保存或记录。"
                ),
            )
            if dialog.exec() != QDialog.DialogCode.Accepted:
                self._show_notice("已取消保存，未写入任何修改。", warn=False)
                return
            mode, secret = dialog.result()
            admin_native = mode == "native"
            admin_password = secret if mode == "password" else None

        # automatic backup before write
        self.store.backup(
            entry.path, disk_bytes, reason="应用内编辑前自动备份",
            source="配置中心", mode=entry.mode,
        )
        if needs_admin:
            ok, message = write_file_admin(
                path, new_bytes, password=admin_password,
                native=admin_native, mode=entry.mode or None,
            )
            if not ok:
                if message == "已取消密码输入":
                    self._show_notice("已取消系统授权，未写入任何修改。", warn=False)
                else:
                    QMessageBox.warning(self, "保存失败", message)
                return
        else:
            try:
                write_file_atomic(path, new_bytes, mode=entry.mode or None)
            except OSError as exc:
                QMessageBox.critical(self, "保存失败", f"写入配置文件失败：{exc}")
                return
        saved_size = format_size(len(new_bytes))
        if needs_admin:
            saved_message = f"已保存（{saved_size}） · 管理员写入"
        else:
            saved_message = f"已保存（{saved_size}）"
        self.store.add_event(entry.path, "保存配置", "配置中心编辑",
                             saved_message)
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
        if _windows_entry_locked(entry):
            QMessageBox.information(
                self, "只读配置",
                "Windows 版本对系统 / 只读配置文件仅提供只读监控，不支持写入恢复。",
            )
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
            "与上次备份对比 — {0}".format(entry.name),
            old_bytes.decode("utf-8", errors="replace"),
            current_bytes.decode("utf-8", errors="replace"),
            "历史版本 {0}".format(latest.time_text()), "当前内容", self,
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
        if _windows_entry_locked(entry):
            QMessageBox.information(
                self, "只读配置",
                "Windows 版本对系统 / 只读配置文件仅提供只读监控，不支持写入恢复。",
            )
            return
        versions = self.store.versions(entry.path)
        version = next((v for v in versions if v.id == version_id), None)
        if version is None:
            return
        msg = tr(
            "确定要将 {0} 恢复到以下历史版本吗？\n\n"
            "时间：{1}\n原因：{2}\n大小：{3}\n\n"
            "恢复前会自动备份当前内容。"
        ).format(
            entry.name, version.time_text(), tr(version.reason),
            version.size_text(),
        )
        if entry.sensitive or entry.read_only:
            msg += tr("\n\n注意：该配置为敏感 / 只读配置，请再次确认。")
        if entry.requires_admin and not platform_support.is_windows():
            msg += tr("\n\n注意：这是系统配置文件，恢复时需要输入管理员密码。")
        ret = QMessageBox.question(
            self, "恢复历史版本", msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ret != QMessageBox.StandardButton.Yes:
            return
        admin_native = False
        admin_password: str | None = None
        if entry.requires_admin and not platform_support.is_windows():
            dialog = PasswordDialog(
                self,
                heading="恢复系统配置文件需要管理员密码",
                subtitle=(
                    f"即将把以下系统配置文件恢复到历史版本：\n{entry.path}\n\n"
                    "请输入管理员密码，或使用 macOS 自带的系统密码提示。"
                    "恢复前会自动备份当前内容；密码不会经过本应用保存或记录。"
                ),
            )
            if dialog.exec() != QDialog.DialogCode.Accepted:
                self._show_notice("已取消恢复，未写入任何修改。", warn=False)
                return
            mode, secret = dialog.result()
            admin_native = mode == "native"
            admin_password = secret if mode == "password" else None
        restored = self.store.read_version(version_id)
        ok, message = restore_version(
            self.store, entry.path, version_id,
            password=admin_password, native=admin_native,
            require_admin=bool(entry.requires_admin)
            and not platform_support.is_windows(),
        )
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
        self._show_notice(
            tr("已恢复历史版本（{0}）").format(version.time_text()),
            warn=False,
        )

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
            "版本对比 — {0}".format(entry.name),
            old_bytes.decode("utf-8", errors="replace"),
            current_bytes.decode("utf-8", errors="replace"),
            "历史版本 {0}".format(version.time_text()), "当前内容", self,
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
