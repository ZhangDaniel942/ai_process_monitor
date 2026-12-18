"""Dialogs for the AI Process Monitor."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QPlainTextEdit, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from .theme import ACCENT_HOVER, TEXT_SECONDARY, mono_font
from .widgets import PILL_STYLES, process_status_text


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
    """Read-only snapshot of a single process, opened by double-clicking it."""

    def __init__(self, row, parent=None):
        super().__init__(parent)
        self._row = row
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
        subtitle = QLabel(f"PID {row.pid}  ·  {row.category or '未分类'}  ·  {role}")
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
            ("内存", f"{row.memory_mb:,.1f} MB"),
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
            ("可执行文件", getattr(row, "exe", "") or "—"),
            ("工作目录", getattr(row, "cwd", "") or "—"),
            ("监听端口", row.ports or "—"),
        ]
        positions = [(0, 0), (0, 1), (1, 0, 1, 2), (2, 0, 1, 2), (3, 0, 1, 2)]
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
        hint = QLabel("提示：信息为打开对话框时的快照，列表每 2.5 秒自动刷新。")
        hint.setObjectName("mutedNote")
        footer.addWidget(hint)
        footer.addStretch(1)
        self.copy_button = QPushButton("复制命令行")
        self.copy_button.clicked.connect(self._copy_command)
        close_button = QPushButton("关闭")
        close_button.setObjectName("primaryButton")
        close_button.setDefault(True)
        close_button.clicked.connect(self.accept)
        footer.addWidget(self.copy_button)
        footer.addWidget(close_button)
        layout.addLayout(footer)

    def _copy_command(self) -> None:
        QApplication.clipboard().setText(self._row.command or "")
        self.copy_button.setText("已复制")
        self.copy_button.setEnabled(False)
        QTimer.singleShot(1400, self._reset_copy_button)

    def _reset_copy_button(self) -> None:
        self.copy_button.setText("复制命令行")
        self.copy_button.setEnabled(True)
