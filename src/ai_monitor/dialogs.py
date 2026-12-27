"""Dialogs for the AI Process Monitor."""

from __future__ import annotations

import weakref
from collections.abc import Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QMenu, QPlainTextEdit, QPushButton, QSizePolicy, QVBoxLayout,
    QWidget,
)

from . import i18n, platform_support, theme
from .i18n import (
    key_question, parenthetical, with_question,
)
from .i18n import translate as tr
from .widgets import format_idle_duration, pill_style, process_status_text


def _bind_language(widget: QDialog, callback: Callable[[QDialog], None]) -> None:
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


def _process_role_text(row) -> str:
    if row.pid == row.root_pid:
        return tr("进程组主进程") if row.ai_related else tr("独立进程")
    if row.ai_related:
        return tr("子进程 · 归属主进程 PID {0}").format(row.root_pid)
    return tr("子进程")


def _process_subtitle_text(row) -> str:
    parts = [
        f"PID {row.pid}",
        tr(row.category) if row.category else tr("未分类"),
        _process_role_text(row),
    ]
    if getattr(row, "is_system", False):
        parts.append(tr("系统进程"))
    return "  ·  ".join(parts)


def _field(label: str, value: str) -> QWidget:
    """A small label-over-value block; values are selectable and wrap."""
    box = QWidget()
    layout = QVBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(3)
    caption = QLabel(label)
    caption.setObjectName("fieldLabel")
    text = QLabel(str(value))
    text.setObjectName("fieldValue")
    text.setWordWrap(True)
    text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    text.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
    layout.addWidget(caption)
    layout.addWidget(text)
    box.value_label = text
    return box


def _card(section_title: str) -> tuple[QFrame, QVBoxLayout]:
    card = QFrame()
    card.setObjectName("infoCard")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(16, 12, 16, 14)
    layout.setSpacing(10)
    title = QLabel(section_title)
    title.setObjectName("sectionLabel")
    layout.addWidget(title)
    return card, layout


class ProcessDetailDialog(QDialog):
    """Process snapshot opened by double-clicking; can request termination."""

    def __init__(
        self,
        row,
        parent=None,
        *,
        on_kill=None,
        child_count: int = 0,
        refresh_interval_text: str = "2.5 秒",
    ):
        super().__init__(parent)
        self._row = row
        self._child_count = child_count
        self._refresh_interval_text = refresh_interval_text
        self._on_kill: Callable[[bool, bool], bool] | None = on_kill
        self.setWindowTitle(f"进程详情 - {row.name} [{row.pid}]")
        self.resize(820, 660)
        self.setMinimumWidth(680)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        panel = QFrame()
        panel.setObjectName("panel")
        outer.addWidget(panel)

        layout = QVBoxLayout(panel)
        layout.setContentsMargins(24, 20, 24, 18)
        layout.setSpacing(14)

        # Header: name, status pill, one-line summary
        header = QVBoxLayout()
        header.setSpacing(5)
        name_row = QHBoxLayout()
        name_row.setSpacing(10)
        title = QLabel(row.name)
        title.setObjectName("dialogTitle")
        name_row.addWidget(title)

        self._status_text = process_status_text(row.status)
        self._pill_label = QLabel(f"●  {tr(self._status_text)}")
        self.apply_app_theme()
        pill = self._pill_label
        name_row.addWidget(pill, 0, Qt.AlignmentFlag.AlignVCenter)
        name_row.addStretch(1)
        header.addLayout(name_row)

        subtitle = QLabel(_process_subtitle_text(row))
        subtitle.setObjectName("dialogSubtitle")
        self._subtitle_label = subtitle
        header.addWidget(subtitle)
        layout.addLayout(header)

        # Resource and identity fields
        res_card, res_layout = _card("资源与状态")
        res_grid = QGridLayout()
        res_grid.setHorizontalSpacing(22)
        res_grid.setVerticalSpacing(12)
        is_root = row.pid == row.root_pid
        res_fields = [
            ("CPU", f"{row.cpu:.1f}%"),
            ("RSS 内存", f"{row.memory_mb:,.1f} MB"),
            ("VSZ 虚拟内存", f"{getattr(row, 'vsz_mb', 0.0):,.1f} MB"),
            ("空闲时长", format_idle_duration(getattr(row, "idle_seconds", None))),
            ("进程组 CPU", f"{row.total_cpu:.1f}%" if is_root else "—"),
            ("进程组内存", f"{row.total_memory_mb:,.1f} MB" if is_root else "—"),
            ("启动时间", row.started),
            ("状态", self._status_text),
            ("AI 工具分类", row.category or "—"),
            ("父进程", f"{row.parent_name} [{row.ppid}]" if row.parent_name else f"PPID {row.ppid}"),
        ]
        for i, (label, value) in enumerate(res_fields):
            field_box = _field(label, value)
            if label == "空闲时长":
                self._idle_label = field_box.value_label
            res_grid.addWidget(field_box, i // 4, i % 4)
        for col in range(4):
            res_grid.setColumnStretch(col, 1)
        res_layout.addLayout(res_grid)
        layout.addWidget(res_card)

        id_card, id_layout = _card("进程标识")
        id_grid = QGridLayout()
        id_grid.setHorizontalSpacing(22)
        id_grid.setVerticalSpacing(12)
        id_fields = [
            ("PID / PPID", f"{row.pid} / {row.ppid}"),
            ("用户", getattr(row, "username", "") or "—"),
            ("进程类型", "系统进程" if getattr(row, "is_system", False) else "用户进程"),
            ("监听端口", row.ports or "—"),
            ("可执行文件", getattr(row, "exe", "") or "—"),
            ("工作目录", getattr(row, "cwd", "") or "—"),
        ]
        positions = [(0, 0), (0, 1), (1, 0), (1, 1), (2, 0, 1, 2), (3, 0, 1, 2)]
        for (label, value), pos in zip(id_fields, positions):
            box = _field(label, value)
            if len(pos) == 4:
                id_grid.addWidget(box, pos[0], pos[1], pos[2], pos[3])
            else:
                id_grid.addWidget(box, pos[0], pos[1])
        id_grid.setColumnStretch(0, 1)
        id_grid.setColumnStretch(1, 1)
        id_layout.addLayout(id_grid)
        layout.addWidget(id_card)

        # Full command line
        command_title = QLabel("完整命令行")
        command_title.setObjectName("sectionLabel")
        layout.addWidget(command_title)
        self.command = QPlainTextEdit(row.command or "—")
        self.command.setReadOnly(True)
        self.command.setFont(theme.mono_font(12))
        self.command.setFixedHeight(92)
        self.command.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        layout.addWidget(self.command)

        # Footer
        footer = QHBoxLayout()
        footer.setSpacing(10)
        hint = QLabel("")
        self._hint_label = hint
        hint.setObjectName("mutedNote")
        footer.addWidget(hint)
        footer.addStretch(1)
        self.copy_button = QPushButton("复制命令行")
        self.copy_button.clicked.connect(self._copy_command)
        footer.addWidget(self.copy_button)
        self.kill_button = None
        if self._on_kill is not None:
            self.kill_button = QPushButton("结束进程")
            self.kill_button.setObjectName("dangerOutlineButton")
            self.kill_button.setCursor(Qt.CursorShape.PointingHandCursor)
            self.kill_button.setToolTip(platform_support.terminate_tooltip())
            menu = QMenu(self.kill_button)
            term_action = menu.addAction(
                platform_support.terminate_action_label(False, False)
            )
            term_action.triggered.connect(
                lambda _checked=False: self._request_kill(False, False)
            )
            kill_action = menu.addAction(
                platform_support.terminate_action_label(True, False)
            )
            kill_action.triggered.connect(
                lambda _checked=False: self._request_kill(True, False)
            )
            if child_count > 0:
                menu.addSeparator()
                tree_term = menu.addAction(
                    platform_support.terminate_action_label(False, True)
                )
                tree_term.triggered.connect(
                    lambda _checked=False: self._request_kill(False, True)
                )
                tree_kill = menu.addAction(
                    platform_support.terminate_action_label(True, True)
                )
                tree_kill.triggered.connect(
                    lambda _checked=False: self._request_kill(True, True)
                )
            self.kill_button.setMenu(menu)
            footer.addWidget(self.kill_button)
        close_button = QPushButton("关闭")
        close_button.setObjectName("primaryButton")
        close_button.setDefault(True)
        close_button.clicked.connect(self.accept)
        footer.addWidget(close_button)
        layout.addLayout(footer)
        self._apply_language()
        _bind_language(self, lambda dialog: dialog._apply_language())
        theme.bind_widget_theme(self, lambda dialog: dialog.apply_app_theme())

    def _apply_language(self) -> None:
        self._pill_label.setText(f"●  {tr(self._status_text)}")
        self._subtitle_label.setText(_process_subtitle_text(self._row))
        self._hint_label.setText(
            tr(
                "提示：信息为打开对话框时的快照，列表每 {0}自动刷新。"
            ).format(tr(self._refresh_interval_text))
        )
        self._idle_label.setText(
            format_idle_duration(getattr(self._row, "idle_seconds", None))
        )

    def apply_app_theme(self) -> None:
        pill = getattr(self, "_pill_label", None)
        if pill is None:
            return
        fg, bg, border = pill_style(getattr(self, "_status_text", ""))
        pill.setStyleSheet(
            f"color: {fg}; background: {bg}; border: 1px solid {border};"
            "border-radius: 10px; padding: 2px 9px; font-size: 11px; font-weight: 700;"
        )

    def _request_kill(self, force: bool, include_children: bool) -> None:
        if self._on_kill is None:
            return
        if self._on_kill(force, include_children):
            self.accept()

    def _copy_command(self) -> None:
        QApplication.clipboard().setText(self._row.command or "")
        self.copy_button.setText("已复制")
        self.copy_button.setEnabled(False)
        QTimer.singleShot(1400, self._reset_copy_button)

    def _reset_copy_button(self) -> None:
        self.copy_button.setText("复制命令行")
        self.copy_button.setEnabled(True)


class KillConfirmDialog(QDialog):
    """Confirmation dialog before sending a termination signal."""

    def __init__(
        self,
        row,
        *,
        force: bool = False,
        include_children: bool = False,
        child_count: int = 0,
        parent=None,
    ):
        super().__init__(parent)
        self._row = row
        self._force = bool(force)
        self._include_children = bool(include_children)
        self._child_count = child_count
        self.setModal(True)
        self.setWindowTitle("强制结束进程" if force else "结束进程")
        self.setMinimumWidth(540)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        panel = QFrame()
        panel.setObjectName("panel")
        outer.addWidget(panel)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(12)

        title = QLabel("")
        self._title_label = title
        title.setObjectName("dialogTitle")
        title.setWordWrap(True)
        layout.addWidget(title)

        subtitle = QLabel("")
        self._subtitle_label = subtitle
        subtitle.setObjectName("dialogSubtitle")
        layout.addWidget(subtitle)

        command_title = QLabel("完整命令行")
        command_title.setObjectName("sectionLabel")
        layout.addWidget(command_title)
        command = QPlainTextEdit(row.command or "—")
        command.setReadOnly(True)
        command.setFont(theme.mono_font(12))
        command.setFixedHeight(78)
        command.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        layout.addWidget(command)

        warning = QFrame()
        warning.setObjectName("dangerBox")
        warn_layout = QVBoxLayout(warning)
        warn_layout.setContentsMargins(12, 10, 12, 10)
        warn_text = QLabel("")
        self._warning_label = warn_text
        warn_text.setObjectName("dangerText")
        warn_text.setWordWrap(True)
        warn_layout.addWidget(warn_text)
        layout.addWidget(warning)
        if getattr(row, "is_system", False):
            layout.addWidget(_system_warning_box())

        footer = QHBoxLayout()
        footer.setSpacing(10)
        footer.addStretch(1)
        cancel_button = QPushButton("取消")
        cancel_button.setDefault(True)
        cancel_button.clicked.connect(self.reject)
        confirm_button = QPushButton("强制结束" if force else "结束进程")
        confirm_button.setObjectName("dangerButton")
        confirm_button.setAutoDefault(False)
        confirm_button.setCursor(Qt.CursorShape.PointingHandCursor)
        confirm_button.clicked.connect(self.accept)
        footer.addWidget(cancel_button)
        footer.addWidget(confirm_button)
        layout.addLayout(footer)
        cancel_button.setFocus()
        self._apply_language()
        _bind_language(self, lambda dialog: dialog._apply_language())

    def _action_source(self) -> str:
        if self._include_children:
            return "强制结束进程树" if self._force else "结束进程树"
        return "强制结束进程" if self._force else "结束进程"

    def _apply_language(self) -> None:
        self._title_label.setText(
            key_question(tr(self._action_source()), self._row.name)
        )
        parts = [
            f"PID {self._row.pid}",
            tr(self._row.category) if self._row.category else tr("未分类"),
        ]
        if self._include_children:
            parts.append(
                tr("将同时处理 {0} 个子进程").format(self._child_count)
            )
        self._subtitle_label.setText("  ·  ".join(parts))
        self._warning_label.setText(
            _kill_warning(
                self._force, self._include_children, self._child_count
            )
        )


class KillBatchConfirmDialog(QDialog):
    """Confirmation dialog before sending termination signals to several processes."""

    def __init__(
        self,
        rows,
        *,
        force: bool = False,
        include_children: bool = False,
        child_count: int = 0,
        parent=None,
    ):
        super().__init__(parent)
        self._rows = list(rows)
        self._force = bool(force)
        self._include_children = bool(include_children)
        self._child_count = child_count
        self.setModal(True)
        self.setWindowTitle("强制结束进程" if force else "结束进程")
        self.setMinimumWidth(540)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        panel = QFrame()
        panel.setObjectName("panel")
        outer.addWidget(panel)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(12)

        title = QLabel("")
        self._title_label = title
        title.setObjectName("dialogTitle")
        title.setWordWrap(True)
        layout.addWidget(title)

        subtitle = QLabel("")
        self._subtitle_label = subtitle
        subtitle.setObjectName("dialogSubtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        command_title = QLabel("完整命令行")
        command_title.setObjectName("sectionLabel")
        layout.addWidget(command_title)
        command = QPlainTextEdit("\n".join(row.command or "—" for row in rows))
        command.setReadOnly(True)
        command.setFont(theme.mono_font(12))
        layout.addWidget(command)

        warning = QFrame()
        warning.setObjectName("dangerBox")
        warn_layout = QVBoxLayout(warning)
        warn_layout.setContentsMargins(12, 10, 12, 10)
        warn_text = QLabel("")
        self._warning_label = warn_text
        warn_text.setObjectName("dangerText")
        warn_text.setWordWrap(True)
        warn_layout.addWidget(warn_text)
        layout.addWidget(warning)
        if any(getattr(r, "is_system", False) for r in rows):
            layout.addWidget(_system_warning_box())

        footer = QHBoxLayout()
        footer.setSpacing(10)
        footer.addStretch(1)
        cancel_button = QPushButton("取消")
        cancel_button.setDefault(True)
        cancel_button.clicked.connect(self.reject)
        confirm_button = QPushButton("强制结束" if force else "结束进程")
        confirm_button.setObjectName("dangerButton")
        confirm_button.setAutoDefault(False)
        confirm_button.setCursor(Qt.CursorShape.PointingHandCursor)
        confirm_button.clicked.connect(self.accept)
        footer.addWidget(cancel_button)
        footer.addWidget(confirm_button)
        layout.addLayout(footer)
        cancel_button.setFocus()
        self._apply_language()
        _bind_language(self, lambda dialog: dialog._apply_language())

    def _action_source(self) -> str:
        if self._include_children:
            return "强制结束进程树" if self._force else "结束进程树"
        return "强制结束进程" if self._force else "结束进程"

    def _apply_language(self) -> None:
        self._title_label.setText(
            with_question(
                parenthetical(
                    tr(self._action_source()),
                    tr("{0} 个进程").format(len(self._rows)),
                )
            )
        )
        summary_lines = [tr("共 {0} 个进程").format(len(self._rows))]
        for row in self._rows:
            summary_lines.append(f"PID {row.pid}  ·  {row.name}")
        self._subtitle_label.setText("\n".join(summary_lines))
        self._warning_label.setText(
            _kill_batch_warning(
                self._force, self._include_children,
                len(self._rows), self._child_count,
            )
        )


def _kill_warning(force: bool, include_children: bool, child_count: int) -> str:
    return platform_support.kill_warning(force, include_children, child_count)


def _kill_batch_warning(force: bool, include_children: bool, row_count: int, child_count: int) -> str:
    return platform_support.kill_batch_warning(
        force, include_children, row_count, child_count
    )


def _system_warning_box() -> QFrame:
    """Extra warning shown when a target process is a system process."""
    box = QFrame()
    box.setObjectName("dangerBox")
    layout = QVBoxLayout(box)
    layout.setContentsMargins(12, 10, 12, 10)
    label = QLabel(platform_support.system_warning_text())
    label.setObjectName("dangerText")
    label.setWordWrap(True)
    layout.addWidget(label)
    return box


class PasswordDialog(QDialog):
    """Ask for an admin password for privileged operations.

    Offers two ways to authenticate: enter the password directly (returned to
    the caller for ``sudo -S``) or delegate to the native macOS admin prompt.
    """

    def __init__(
        self,
        parent=None,
        *,
        heading: str = "读取系统级服务需要管理员密码",
        subtitle: str = (
            "系统级 LaunchDaemons 列表需要管理员权限。你可以直接输入密码，"
            "或使用 macOS 自带的系统密码提示（密码不会经过本应用保存或记录）。"
        ),
    ):
        super().__init__(parent)
        self.setModal(True)
        self.setWindowTitle("需要管理员权限")
        self.setMinimumWidth(460)
        self._result: tuple[str, str | None] = ("", None)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        panel = QFrame()
        panel.setObjectName("panel")
        outer.addWidget(panel)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(12)

        title = QLabel(heading)
        title.setObjectName("dialogTitle")
        title.setWordWrap(True)
        layout.addWidget(title)

        subtitle_label = QLabel(subtitle)
        subtitle_label.setObjectName("dialogSubtitle")
        subtitle_label.setWordWrap(True)
        layout.addWidget(subtitle_label)

        field = QLineEdit()
        field.setEchoMode(QLineEdit.EchoMode.Password)
        field.setPlaceholderText("管理员密码")
        field.setClearButtonEnabled(False)
        field.returnPressed.connect(self._submit_password)
        layout.addWidget(field)

        footer = QHBoxLayout()
        footer.setSpacing(10)
        native_button = QPushButton("使用系统密码提示")
        native_button.clicked.connect(self._use_native)
        footer.addWidget(native_button)
        footer.addStretch(1)
        cancel_button = QPushButton("取消")
        cancel_button.clicked.connect(self.reject)
        footer.addWidget(cancel_button)
        confirm_button = QPushButton("确定")
        confirm_button.setObjectName("primaryButton")
        confirm_button.setDefault(True)
        confirm_button.clicked.connect(self._submit_password)
        footer.addWidget(confirm_button)
        layout.addLayout(footer)

        self._field = field
        field.setFocus()

    def _submit_password(self) -> None:
        password = self._field.text()
        if password:
            self._result = ("password", password)
            self.accept()
        else:
            self._field.setFocus()

    def _use_native(self) -> None:
        self._result = ("native", None)
        self.accept()

    def result(self) -> tuple[str, str | None]:
        """Return ``("password", <str>)`` or ``("native", None)``."""
        return self._result
