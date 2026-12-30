"""Usage Guide tab: installed AI tool locations and copyable commands."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea,
    QVBoxLayout, QWidget,
)

from . import platform_support, theme
from .i18n import join_list, translate
from .logos import logo_pixmap
from .tool_guide import (
    SUPPORTED_TOOL_NAMES, GuideCommand, GuideLocation, ToolGuide,
    detect_tool_guides,
)
from .widgets import StyledComboBox

GUIDE_INTRO = (
    "检测本机已安装的 AI 命令行工具与桌面应用，查看安装位置、配置目录与常用操作命令。"
)
COMMAND_SAFETY_NOTE = (
    "命令仅供复制参考，本应用不会自动执行，也不会启动服务或修改配置、模型。"
)


def _path_label_style(exists: bool) -> str:
    color = theme.TEXT_BODY if exists else theme.TEXT_MUTED
    return f"color: {color}; background: transparent;"


def _pill_style(tone_name: str) -> str:
    fg, bg, border = theme.tone(tone_name)
    return (
        f"background: {bg}; color: {fg}; border: 1px solid {border};"
        "border-radius: 9px; padding: 2px 8px; font-size: 11px; font-weight: 600;"
    )


def _separator_style() -> str:
    return f"background: {theme.BORDER_SOFT}; border: none;"


class ToolGuideWidget(QWidget):
    """Read-only guide over detected AI CLI tools and desktop applications."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        discover: Callable[[], list[ToolGuide]] | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("toolGuide")
        self._discover: Callable[[], list[ToolGuide]] = (
            discover if discover is not None else detect_tool_guides
        )
        self._guides: list[ToolGuide] = []
        self._guides_by_id: dict[str, ToolGuide] = {}
        self._current_id: str | None = None
        self._last_error: str | None = None
        self._action_note_renderer: Callable[[], str] | None = None
        self._action_note_error = False

        self.tool_title_label: QLabel | None = None
        self.tool_summary_label: QLabel | None = None
        self.empty_title_label: QLabel | None = None
        self.empty_text_label: QLabel | None = None
        self.location_rows: list[dict[str, object]] = []
        self.command_section_rows: list[dict[str, object]] = []
        self.command_rows: list[dict[str, object]] = []
        # Backward-compatible views used by existing callers/tests.
        self.download_command_rows: list[dict[str, object]] = []
        self.other_command_rows: list[dict[str, object]] = []

        self._build_ui()
        self.refresh_guides(manual=False)

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 10, 0, 0)
        outer.setSpacing(12)

        panel = QFrame()
        panel.setObjectName("panel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(22, 18, 22, 16)
        layout.setSpacing(14)

        header = QHBoxLayout()
        header.setSpacing(12)
        title_col = QVBoxLayout()
        title_col.setSpacing(3)
        title = QLabel("使用指南")
        title.setObjectName("dialogTitle")
        self.title_label = title
        desc = QLabel(GUIDE_INTRO)
        desc.setObjectName("infoText")
        desc.setWordWrap(True)
        title_col.addWidget(title)
        title_col.addWidget(desc)
        header.addLayout(title_col, 1)
        self.refresh_btn = QPushButton("重新检测")
        self.refresh_btn.setObjectName("primaryButton")
        self.refresh_btn.setToolTip(
            "重新检测本机已安装的 AI 工具（只读，不会执行命令）"
        )
        self.refresh_btn.clicked.connect(
            lambda: self.refresh_guides(manual=True)
        )
        header.addWidget(self.refresh_btn, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(header)

        selector = QFrame()
        selector.setObjectName("infoCard")
        selector_layout = QHBoxLayout(selector)
        selector_layout.setContentsMargins(14, 10, 14, 10)
        selector_layout.setSpacing(10)
        selector_label = QLabel("已安装的 AI 工具")
        selector_label.setObjectName("fieldLabel")
        self.tool_combo = StyledComboBox()
        self.tool_combo.setMinimumWidth(260)
        self.tool_combo.setToolTip("选择要查看使用指南的已安装 AI 工具")
        self.tool_combo.currentIndexChanged.connect(self._on_tool_changed)
        self.status_label = QLabel("")
        self.status_label.setObjectName("mutedNote")
        selector_layout.addWidget(selector_label)
        selector_layout.addWidget(self.tool_combo)
        selector_layout.addWidget(self.status_label)
        selector_layout.addStretch(1)
        layout.addWidget(selector)

        self.detail_scroll = QScrollArea()
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.detail_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.detail_scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
        )
        self.detail_content = QWidget()
        self.detail_content.setObjectName("toolGuideContent")
        self.detail_content.setStyleSheet(
            "QWidget#toolGuideContent { background: transparent; }"
        )
        self.detail_layout = QVBoxLayout(self.detail_content)
        self.detail_layout.setContentsMargins(0, 0, 6, 0)
        self.detail_layout.setSpacing(14)
        self.detail_scroll.setWidget(self.detail_content)
        self.detail_scroll.viewport().setAutoFillBackground(False)
        layout.addWidget(self.detail_scroll, 1)

        self.action_note = QLabel("")
        self.action_note.setObjectName("mutedNote")
        self.action_note.setWordWrap(True)
        self.action_note.hide()
        layout.addWidget(self.action_note)

        outer.addWidget(panel, 1)

    # ------------------------------------------------------------- detection
    def refresh_guides(self, manual: bool = False) -> None:
        """Re-run detection and preserve the selected tool when possible."""
        preferred = self._current_id
        if preferred is None and self.tool_combo.count() > 0:
            current = self.tool_combo.currentData()
            if isinstance(current, str):
                preferred = current

        self._last_error = None
        try:
            discovered = list(self._discover())
        except Exception as exc:  # never let detection break the tab
            discovered = []
            self._last_error = str(exc) or exc.__class__.__name__

        unique: list[ToolGuide] = []
        seen: set[str] = set()
        for guide in discovered:
            if not isinstance(guide, ToolGuide) or guide.tool_id in seen:
                continue
            seen.add(guide.tool_id)
            unique.append(guide)
        self._guides = unique
        self._guides_by_id = {guide.tool_id: guide for guide in unique}
        if preferred not in self._guides_by_id:
            preferred = unique[0].tool_id if unique else None
        self._current_id = preferred

        self._rebuild_combo()
        self._update_status_label()
        if manual:
            self._clear_action_note()
        self._render_detail()

    def _rebuild_combo(self) -> None:
        combo = self.tool_combo
        combo.blockSignals(True)
        try:
            combo.clear()
            if self._guides:
                for guide in self._guides:
                    combo.addItem(guide.name, guide.tool_id)
                index = combo.findData(self._current_id)
                combo.setCurrentIndex(max(0, index))
                combo.setEnabled(True)
            else:
                combo.addItem("未检测到已安装的 AI 工具")
                combo.setCurrentIndex(0)
                combo.setEnabled(False)
        finally:
            combo.blockSignals(False)

    def _update_status_label(self) -> None:
        if self._guides:
            self.status_label.setText(
                translate("已检测到 {0} 个已安装工具").format(len(self._guides))
            )
        elif self._last_error is not None:
            self.status_label.setText(
                translate("检测失败：{0}").format(self._last_error)
            )
        else:
            self.status_label.setText("未检测到已安装的 AI 工具")

    def _on_tool_changed(self, index: int) -> None:
        tool_id = self.tool_combo.itemData(index)
        if not isinstance(tool_id, str) or not tool_id:
            return
        if tool_id == self._current_id:
            return
        self._current_id = tool_id
        self._clear_action_note()
        self._render_detail()

    def _selected_guide(self) -> ToolGuide | None:
        if self._current_id is None:
            return None
        return self._guides_by_id.get(self._current_id)

    # -------------------------------------------------------------- render
    def _clear_detail_layout(self) -> None:
        while self.detail_layout.count():
            item = self.detail_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
            elif item.layout() is not None:
                self._clear_nested_layout(item.layout())
        self.tool_title_label = None
        self.tool_summary_label = None
        self.empty_title_label = None
        self.empty_text_label = None
        self.location_rows = []
        self.command_section_rows = []
        self.command_rows = []
        self.download_command_rows = []
        self.other_command_rows = []

    @staticmethod
    def _clear_nested_layout(layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
            elif item.layout() is not None:
                ToolGuideWidget._clear_nested_layout(item.layout())

    def _render_detail(self) -> None:
        self._clear_detail_layout()
        guide = self._selected_guide()
        if guide is None:
            self._render_empty_state()
            self.detail_layout.addStretch(1)
            return
        self._render_guide(guide)
        self.detail_layout.addStretch(1)

    def _render_empty_state(self) -> None:
        card = QFrame()
        card.setObjectName("infoCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(28, 26, 28, 26)
        card_layout.setSpacing(8)
        has_error = self._last_error is not None
        title = QLabel(
            "无法检测已安装的 AI 工具"
            if has_error else "未检测到已安装的 AI 工具"
        )
        title.setObjectName("panelTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_title_label = title
        if has_error:
            body_text = translate("检测失败：{0}").format(self._last_error)
        else:
            body_text = translate(
                "当前支持检测：{0}。安装完成后点击「重新检测」。"
            ).format(join_list(SUPPORTED_TOOL_NAMES))
        body = QLabel(body_text)
        body.setObjectName("infoText")
        body.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body.setWordWrap(True)
        self.empty_text_label = body
        card_layout.addWidget(title)
        card_layout.addWidget(body)
        self.detail_layout.addSpacing(16)
        self.detail_layout.addWidget(card)

    @staticmethod
    def _page_section(title: str, widgets: list[QWidget]) -> tuple[QWidget, QLabel]:
        section = QWidget()
        section.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(section)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(7)
        caption = QLabel(title)
        caption.setObjectName("sectionLabel")
        layout.addWidget(caption)
        for widget in widgets:
            layout.addWidget(widget)
        return section, caption

    def _render_guide(self, guide: ToolGuide) -> None:
        self.detail_layout.addWidget(self._build_hero_card(guide))

        if guide.locations:
            location_card = self._build_location_card(guide.locations)
            location_section, _caption = self._page_section(
                "安装位置", [location_card]
            )
            self.detail_layout.addWidget(location_section)

        for command_section in guide.command_sections:
            if not command_section.commands:
                continue
            cards: list[QWidget] = []
            rows: list[dict[str, object]] = []
            for command in command_section.commands:
                card, row = self._build_command_card(command)
                cards.append(card)
                rows.append(row)
            section_widget, caption = self._page_section(
                command_section.title, cards
            )
            self.detail_layout.addWidget(section_widget)
            self.command_section_rows.append({
                "title": command_section.title,
                "title_label": caption,
                "rows": rows,
            })
            self.command_rows.extend(rows)
            if command_section.title == "模型下载命令":
                self.download_command_rows.extend(rows)
            elif command_section.title == "其他常用命令":
                self.other_command_rows.extend(rows)

        self.detail_layout.addWidget(self._build_notes_card(guide))

    def _build_hero_card(self, guide: ToolGuide) -> QFrame:
        card = QFrame()
        card.setObjectName("infoCard")
        layout = QHBoxLayout(card)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(14)

        logo_label = QLabel()
        logo_label.setFixedSize(46, 46)
        logo_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pixmap = logo_pixmap(guide.logo_key) if guide.logo_key else None
        if pixmap is not None and not pixmap.isNull():
            logo_label.setPixmap(
                pixmap.scaled(
                    38, 38,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
            logo_label.setStyleSheet(
                "background: #FFFFFF;"
                f" border: 1px solid {theme.BORDER_CARD};"
                " border-radius: 12px;"
            )
        else:
            logo_label.setText(guide.name[:1].upper() or "AI")
            fg, bg, border = theme.tone(guide.accent)
            logo_label.setStyleSheet(
                f"background: {bg}; color: {fg}; border: 1px solid {border};"
                "border-radius: 12px; font-size: 17px; font-weight: 700;"
            )
        layout.addWidget(logo_label, 0, Qt.AlignmentFlag.AlignTop)

        text_col = QVBoxLayout()
        text_col.setSpacing(4)
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        title = QLabel(guide.name)
        title.setStyleSheet(
            f"font-size: 18px; font-weight: 700; color: {theme.TEXT};"
        )
        title.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.tool_title_label = title
        badge = QLabel("已安装")
        badge.setStyleSheet(_pill_style("green"))
        title_row.addWidget(title)
        title_row.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addStretch(1)
        text_col.addLayout(title_row)

        summary = QLabel(guide.summary)
        summary.setObjectName("infoText")
        summary.setWordWrap(True)
        summary.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.tool_summary_label = summary
        text_col.addWidget(summary)
        layout.addLayout(text_col, 1)
        return card

    def _build_location_card(
        self, locations: tuple[GuideLocation, ...]
    ) -> QFrame:
        card = QFrame()
        card.setObjectName("infoCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(10)
        for index, location in enumerate(locations):
            if index > 0:
                separator = QFrame()
                separator.setFixedHeight(1)
                separator.setStyleSheet(_separator_style())
                layout.addWidget(separator)
            row = QHBoxLayout()
            row.setSpacing(10)
            text_col = QVBoxLayout()
            text_col.setSpacing(3)
            caption = QLabel(location.label)
            caption.setObjectName("fieldLabel")
            path_label = QLabel(location.path)
            path_label.setWordWrap(True)
            path_label.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
            )
            path_label.setFont(theme.mono_font(11))
            path_label.setStyleSheet(_path_label_style(location.exists))
            text_col.addWidget(caption)
            text_col.addWidget(path_label)
            row.addLayout(text_col, 1)

            copy_btn = QPushButton("复制")
            copy_btn.setObjectName("compactButton")
            copy_btn.setToolTip("复制完整路径")
            copy_btn.clicked.connect(
                lambda _checked=False, path=location.path:
                self._copy_path(path)
            )
            row.addWidget(copy_btn, 0, Qt.AlignmentFlag.AlignTop)

            open_btn = QPushButton("打开目录")
            open_btn.setObjectName("compactButton")
            open_btn.setToolTip(self._open_tooltip(location))
            open_btn.setEnabled(location.openable)
            open_btn.clicked.connect(
                lambda _checked=False, item=location:
                self._open_location(item)
            )
            row.addWidget(open_btn, 0, Qt.AlignmentFlag.AlignTop)
            layout.addLayout(row)
            self.location_rows.append({
                "location": location,
                "label": caption,
                "path_label": path_label,
                "copy_button": copy_btn,
                "open_button": open_btn,
            })
        return card

    @staticmethod
    def _open_tooltip(location: GuideLocation) -> str:
        if not location.openable:
            return "目录不存在或无法打开"
        phrase = platform_support.open_folder_phrase()
        if location.key == "executable":
            return f"{phrase}打开可执行文件所在目录"
        if location.key == "app":
            return f"{phrase}打开此文件夹"
        if location.key == "models":
            return f"{phrase}打开模型目录"
        if location.key == "config":
            if location.kind == "file":
                return f"{phrase}打开配置文件所在目录"
            return f"{phrase}打开配置目录"
        return f"{phrase}打开此文件夹"

    def _build_command_card(
        self, command: GuideCommand
    ) -> tuple[QFrame, dict[str, object]]:
        card = QFrame()
        card.setObjectName("codeBox")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 10, 14, 11)
        layout.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(8)
        title = QLabel(command.title)
        title.setObjectName("infoTitle")
        top.addWidget(title)
        top.addStretch(1)
        copy_btn = QPushButton("复制命令")
        copy_btn.setObjectName("compactButton")
        copy_btn.setToolTip("复制该命令到剪贴板（不会自动执行）")
        copy_btn.clicked.connect(
            lambda _checked=False, text=command.command:
            self._copy_command(text)
        )
        top.addWidget(copy_btn)
        layout.addLayout(top)

        description = QLabel(command.description)
        description.setObjectName("infoText")
        description.setWordWrap(True)
        layout.addWidget(description)

        command_label = QLabel(command.command)
        command_label.setFont(theme.mono_font(12))
        command_label.setWordWrap(True)
        command_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        command_label.setStyleSheet(
            f"color: {theme.TEXT}; background: transparent;"
        )
        layout.addWidget(command_label)
        return card, {
            "command": command,
            "card": card,
            "title_label": title,
            "description_label": description,
            "command_label": command_label,
            "copy_button": copy_btn,
        }

    def _build_notes_card(self, guide: ToolGuide) -> QFrame:
        card = QFrame()
        card.setObjectName("infoCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 10, 14, 11)
        layout.setSpacing(4)
        for note in (*guide.notes, COMMAND_SAFETY_NOTE):
            label = QLabel(note)
            label.setObjectName("mutedNote")
            label.setWordWrap(True)
            layout.addWidget(label)
        return card

    # -------------------------------------------------------------- actions
    def _copy_path(self, path: str) -> None:
        QApplication.clipboard().setText(path)
        self._show_action_note(
            lambda value=path: translate("已复制路径：{0}").format(value)
        )

    def _copy_command(self, command: str) -> None:
        QApplication.clipboard().setText(command)
        self._show_action_note(
            lambda value=command: translate("已复制命令：{0}").format(value)
        )

    def _open_location(self, location: GuideLocation) -> None:
        if not location.openable:
            return
        path = Path(location.path)
        folder = path.parent if location.kind == "file" else path
        try:
            if folder.is_dir():
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
        except OSError:
            pass

    def _apply_action_note_style(self) -> None:
        token = "RED" if self._action_note_error else "GREEN"
        self.action_note._note_token = token  # type: ignore[attr-defined]
        self.action_note.setStyleSheet(
            f"color: {theme.color(token)}; font-size: 11px;"
        )

    def _show_action_note(
        self, renderer: Callable[[], str], *, error: bool = False
    ) -> None:
        self._action_note_renderer = renderer
        self._action_note_error = bool(error)
        text = renderer()
        self.action_note.setText(text)
        self.action_note.setToolTip(text)
        self._apply_action_note_style()
        self.action_note.show()

    def _clear_action_note(self) -> None:
        self._action_note_renderer = None
        self._action_note_error = False
        self.action_note.setText("")
        self.action_note.setToolTip("")
        self.action_note.hide()

    def _refresh_action_note_language(self) -> None:
        renderer = self._action_note_renderer
        if renderer is None or self.action_note.isHidden():
            return
        text = renderer()
        self.action_note.setText(text)
        self.action_note.setToolTip(text)

    # ------------------------------------------------------ live updates
    def apply_language(self) -> None:
        """Rebuild data-driven texts after a live language switch."""
        if not hasattr(self, "detail_layout"):
            return
        self._rebuild_combo()
        self._update_status_label()
        self._refresh_action_note_language()
        self._render_detail()

    def apply_app_theme(self) -> None:
        """Re-render inline styles against the active theme palette."""
        if not hasattr(self, "detail_layout"):
            return
        self._apply_action_note_style()
        self._render_detail()


if __name__ == "__main__":  # pragma: no cover - manual preview
    import sys

    app = QApplication(sys.argv)
    widget = ToolGuideWidget()
    widget.resize(1100, 760)
    widget.show()
    sys.exit(app.exec())
