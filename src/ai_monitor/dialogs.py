"""Dialogs for the AI Process Monitor."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QMenu, QPlainTextEdit, QPushButton, QSizePolicy, QVBoxLayout,
    QWidget,
)

from .theme import ACCENT_HOVER, TEXT_SECONDARY, mono_font
from .widgets import PILL_STYLES, format_idle_duration, process_status_text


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

        status = process_status_text(row.status)
        fg, bg, border = PILL_STYLES.get(status, ("#475569", "#F1F5F9", "#E2E8F0"))
        pill = QLabel(f"●  {status}")
        pill.setStyleSheet(
            f"color: {fg}; background: {bg}; border: 1px solid {border};"
            "border-radius: 10px; padding: 2px 9px; font-size: 11px; font-weight: 700;"
        )
        name_row.addWidget(pill, 0, Qt.AlignmentFlag.AlignVCenter)
        name_row.addStretch(1)
        header.addLayout(name_row)

        if row.pid == row.root_pid:
            role = "进程组主进程" if row.ai_related else "独立进程"
        elif row.ai_related:
            role = f"子进程 · 归属主进程 PID {row.root_pid}"
        else:
            role = "子进程"
        system_mark = " · 系统进程" if getattr(row, "is_system", False) else ""
        subtitle = QLabel(f"PID {row.pid}  ·  {row.category or '未分类'}  ·  {role}{system_mark}")
        subtitle.setObjectName("dialogSubtitle")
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
            ("状态", status),
            ("AI 工具分类", row.category or "—"),
            ("父进程", f"{row.parent_name} [{row.ppid}]" if row.parent_name else f"PPID {row.ppid}"),
        ]
        for i, (label, value) in enumerate(res_fields):
            res_grid.addWidget(_field(label, value), i // 4, i % 4)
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
        self.command.setFont(mono_font(12))
        self.command.setFixedHeight(92)
        self.command.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        layout.addWidget(self.command)

        # Footer
        footer = QHBoxLayout()
        footer.setSpacing(10)
        hint = QLabel(
            f"提示：信息为打开对话框时的快照，列表每 {refresh_interval_text}自动刷新。"
        )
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
            self.kill_button.setToolTip("结束该进程：SIGTERM、SIGKILL 或结束整个进程树")
            menu = QMenu(self.kill_button)
            term_action = menu.addAction("结束进程（SIGTERM）")
            term_action.triggered.connect(
                lambda _checked=False: self._request_kill(False, False)
            )
            kill_action = menu.addAction("强制结束（SIGKILL）")
            kill_action.triggered.connect(
                lambda _checked=False: self._request_kill(True, False)
            )
            if child_count > 0:
                menu.addSeparator()
                tree_term = menu.addAction("结束进程树（SIGTERM）")
                tree_term.triggered.connect(
                    lambda _checked=False: self._request_kill(False, True)
                )
                tree_kill = menu.addAction("强制结束进程树（SIGKILL）")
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

        if include_children:
            action = "强制结束进程树" if force else "结束进程树"
        else:
            action = "强制结束进程" if force else "结束进程"
        title = QLabel(f"{action}：{row.name}？")
        title.setObjectName("dialogTitle")
        title.setWordWrap(True)
        layout.addWidget(title)

        subtitle = QLabel(
            f"PID {row.pid}  ·  {row.category or '未分类'}"
            + (f"  ·  将同时处理 {child_count} 个子进程" if include_children else "")
        )
        subtitle.setObjectName("dialogSubtitle")
        layout.addWidget(subtitle)

        command_title = QLabel("完整命令行")
        command_title.setObjectName("sectionLabel")
        layout.addWidget(command_title)
        command = QPlainTextEdit(row.command or "—")
        command.setReadOnly(True)
        command.setFont(mono_font(12))
        command.setFixedHeight(78)
        command.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        layout.addWidget(command)

        warning = QFrame()
        warning.setObjectName("dangerBox")
        warn_layout = QVBoxLayout(warning)
        warn_layout.setContentsMargins(12, 10, 12, 10)
        warn_text = QLabel(_kill_warning(force, include_children, child_count))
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

        if include_children:
            action = "强制结束进程树" if force else "结束进程树"
        else:
            action = "强制结束进程" if force else "结束进程"
        title = QLabel(f"{action}（{len(rows)} 个进程）？")
        title.setObjectName("dialogTitle")
        title.setWordWrap(True)
        layout.addWidget(title)

        summary_lines = [f"共 {len(rows)} 个进程"]
        for row in rows:
            summary_lines.append(f"PID {row.pid}  ·  {row.name}")
        subtitle = QLabel("\n".join(summary_lines))
        subtitle.setObjectName("dialogSubtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        command_title = QLabel("完整命令行")
        command_title.setObjectName("sectionLabel")
        layout.addWidget(command_title)
        command = QPlainTextEdit("\n".join(row.command or "—" for row in rows))
        command.setReadOnly(True)
        command.setFont(mono_font(12))
        layout.addWidget(command)

        warning = QFrame()
        warning.setObjectName("dangerBox")
        warn_layout = QVBoxLayout(warning)
        warn_layout.setContentsMargins(12, 10, 12, 10)
        warn_text = QLabel(_kill_batch_warning(force, include_children, len(rows), child_count))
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


def _kill_warning(force: bool, include_children: bool, child_count: int) -> str:
    if force:
        if include_children:
            return (
                f"将立即向该进程及其 {child_count} 个子进程发送 SIGKILL 强制结束。"
                "进程无法执行清理或保存数据，未保存的内容会丢失，此操作不可撤销。"
            )
        return (
            "将立即向该进程发送 SIGKILL 强制结束。"
            "进程无法执行清理或保存数据，未保存的内容会丢失，此操作不可撤销。"
        )
    if include_children:
        return (
            f"将向该进程及其 {child_count} 个子进程发送 SIGTERM 结束信号，允许它们清理后退出。"
            "未保存的内容可能丢失；如果进程没有退出，可再次选择强制结束。"
        )
    return (
        "将向该进程发送 SIGTERM 结束信号，允许它清理后退出。"
        "未保存的内容可能丢失；如果进程没有退出，可再次选择强制结束。"
    )


def _kill_batch_warning(force: bool, include_children: bool, row_count: int, child_count: int) -> str:
    if force:
        if include_children:
            return (
                f"将立即向 {row_count} 个进程及其 {child_count} 个子进程发送 SIGKILL 强制结束。"
                "进程无法执行清理或保存数据，未保存的内容会丢失，此操作不可撤销。"
            )
        return (
            f"将立即向 {row_count} 个进程发送 SIGKILL 强制结束。"
            "进程无法执行清理或保存数据，未保存的内容会丢失，此操作不可撤销。"
        )
    if include_children:
        return (
            f"将向 {row_count} 个进程及其 {child_count} 个子进程发送 SIGTERM 结束信号，允许它们清理后退出。"
            "未保存的内容可能丢失；如果进程没有退出，可再次选择强制结束。"
        )
    return (
        f"将向 {row_count} 个进程发送 SIGTERM 结束信号，允许它们清理后退出。"
        "未保存的内容可能丢失；如果进程没有退出，可再次选择强制结束。"
    )


def _system_warning_box() -> QFrame:
    """Extra warning shown when a target process is a macOS system process."""
    box = QFrame()
    box.setObjectName("dangerBox")
    layout = QVBoxLayout(box)
    layout.setContentsMargins(12, 10, 12, 10)
    label = QLabel(
        "注意：目标包含系统进程（由 root 或系统账户运行）。"
        "结束它可能导致系统不稳定，且通常需要管理员权限。"
    )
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
