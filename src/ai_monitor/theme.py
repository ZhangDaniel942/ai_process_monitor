"""Visual theme (palette, fonts, stylesheet) for the AI Process Monitor UI."""

from __future__ import annotations

import os
import tempfile

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import (
    QColor, QFont, QFontDatabase, QFontInfo, QPainter, QPalette, QPen, QPixmap,
)
from PySide6.QtWidgets import QApplication

# Core palette
BG = "#F3F5F9"
SURFACE = "#FFFFFF"
SURFACE_ALT = "#F8FAFC"
BORDER = "#E4E8F0"
BORDER_SOFT = "#EDF1F6"
TEXT = "#0F172A"
TEXT_SECONDARY = "#64748B"
TEXT_MUTED = "#94A3B8"
ACCENT = "#2563EB"
ACCENT_HOVER = "#1D4ED8"
ACCENT_SOFT = "#EFF6FF"

# Semantic colors
BLUE = "#2563EB"
VIOLET = "#7C3AED"
AMBER = "#D97706"
GREEN = "#059669"
RED = "#DC2626"
TEAL = "#0D9488"
PINK = "#DB2777"
SLATE = "#64748B"

# Chart series colors (also used by the legend chips)
CPU_COLOR = "#2563EB"
MEMORY_COLOR = "#F59E0B"

# Accent dot color per AI tool category
CATEGORY_COLORS = {
    "OpenCode": "#2563EB",
    "DeepSeek Harness": "#4D6BFE",
    "OpenClaw": "#F43F5E",
    "Hermes": "#8B5CF6",
    "Claude Code": "#D97706",
    "Claude Desktop": "#D97706",
    "Claude": "#D97706",
    "Cursor": "#7C3AED",
    "Gemini": "#0D9488",
    "Codex": "#059669",
    "Grok Build": "#0EA5E9",
    "Antigravity": "#38BDF8",
    "Pi": "#EC4899",
    "Oh My Pi": "#06B6D4",
    "MiniMax Code": "#F97316",
    "Kimi Code": "#3B82F6",
    "GitHub Copilot CLI": "#334155",
    "WorkBuddy": "#14B8A6",
    "CodeBuddy CLI": "#2563EB",
    "ZCode": "#8B5CF6",
    "Qoder CLI": "#10B981",
    "Ollama": "#0891B2",
    "LM Studio": "#DB2777",
    "Local LLM": "#4F46E5",
    "Aider": "#EA580C",
    "Cline": "#0284C7",
    "Continue": "#9333EA",
    "Windsurf": "#0D9488",
    "MCP Server": "#64748B",
}
_FALLBACK_COLORS = ("#2563EB", "#7C3AED", "#D97706", "#059669", "#DB2777", "#0891B2", "#EA580C")


def category_color(name: str) -> str:
    """Return a stable accent color for a tool/category name."""
    if not name:
        return TEXT_MUTED
    if name in CATEGORY_COLORS:
        return CATEGORY_COLORS[name]
    return _FALLBACK_COLORS[sum(ord(ch) for ch in name) % len(_FALLBACK_COLORS)]


def mono_font(pixel_size: int = 12) -> QFont:
    """Return a monospace font that exists on this machine."""
    for family in ("Menlo", "SF Mono", "Monaco", "Courier New"):
        font = QFont(family)
        font.setStyleHint(QFont.Monospace)
        if QFontInfo(font).family().lower() == family.lower():
            font.setPixelSize(pixel_size)
            return font
    font = QFontDatabase.systemFont(QFontDatabase.FixedFont)
    font.setPixelSize(pixel_size)
    return font


STYLESHEET = f"""
QMainWindow, QWidget#centralRoot {{ background: {BG}; }}
QDialog {{ background: {BG}; }}
QToolTip {{ background: {TEXT}; color: #F8FAFC; border: none; padding: 6px 8px; font-size: 12px; }}
QLabel {{ color: {TEXT}; }}

/* Header */
QLabel#appTitle {{ font-size: 21px; font-weight: 700; color: {TEXT}; }}
QLabel#appSubtitle {{ font-size: 12px; color: {TEXT_SECONDARY}; }}
QFrame#statusPill {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 16px; }}
QLabel#statusText {{ color: #475569; font-size: 12px; font-weight: 600; }}

/* Metric cards */
QFrame#metricCard {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 14px; }}
QLabel#metricTitle {{ color: {TEXT_SECONDARY}; font-size: 12px; font-weight: 600; }}
QLabel#metricValue {{ color: {TEXT}; font-size: 27px; font-weight: 700; }}
QLabel#metricUnit {{ color: {TEXT_SECONDARY}; font-size: 12px; font-weight: 600; padding-bottom: 6px; }}
QLabel#metricCaption {{ color: {TEXT_MUTED}; font-size: 11px; }}

/* Panels and sub-cards */
QFrame#panel {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 14px; }}
QFrame#infoCard {{ background: {SURFACE_ALT}; border: 1px solid #E8EDF5; border-radius: 12px; }}
QFrame#codeBox {{ background: {SURFACE_ALT}; border: 1px solid #E8EDF5; border-radius: 10px; }}
QFrame#legendChip {{ background: {SURFACE_ALT}; border: 1px solid #E8EDF5; border-radius: 13px; }}
QLabel#legendName {{ color: {TEXT_SECONDARY}; font-size: 12px; font-weight: 600; }}
QLabel#legendValue {{ color: {TEXT}; font-size: 12px; font-weight: 700; }}
QLabel#panelTitle {{ color: {TEXT}; font-size: 14px; font-weight: 700; }}
QLabel#panelHint {{ color: {TEXT_MUTED}; font-size: 12px; }}
QLabel#mutedNote {{ color: {TEXT_MUTED}; font-size: 11px; }}
QLabel#summaryBar {{ background: {SURFACE_ALT}; border: 1px solid #E8EDF5; border-radius: 10px; padding: 8px 12px; color: #475569; font-size: 12px; }}
QLabel#toolbarLabel {{ color: {TEXT_SECONDARY}; font-size: 12px; font-weight: 600; }}
QLabel#versionChip {{ background: {ACCENT_SOFT}; color: {ACCENT_HOVER}; border: 1px solid #DBEAFE; border-radius: 10px; padding: 3px 10px; font-size: 11px; font-weight: 700; }}
QLabel#infoTitle {{ color: {TEXT}; font-size: 13px; font-weight: 700; }}
QLabel#infoText {{ color: {TEXT_SECONDARY}; font-size: 12px; }}
QLabel#sectionLabel {{ color: {TEXT_SECONDARY}; font-size: 11px; font-weight: 700; }}
QLabel#fieldLabel {{ color: {TEXT_MUTED}; font-size: 11px; font-weight: 600; }}
QLabel#fieldValue {{ color: {TEXT}; font-size: 13px; }}
QLabel#dialogTitle {{ color: {TEXT}; font-size: 20px; font-weight: 700; }}
QLabel#dialogSubtitle {{ color: {TEXT_SECONDARY}; font-size: 12px; }}

/* Inputs */
QLineEdit {{ background: {SURFACE}; border: 1px solid #DCE3EC; border-radius: 10px; padding: 8px 10px; color: {TEXT}; font-size: 13px; selection-background-color: #DBEAFE; selection-color: {ACCENT_HOVER}; }}
QLineEdit:hover {{ border-color: #C3CEDD; }}
QLineEdit:focus {{ border: 1px solid {ACCENT}; }}
QLineEdit#searchBox {{ padding-left: 4px; min-height: 22px; }}
QLineEdit#filterBox {{ padding: 7px 10px; min-height: 18px; font-size: 12px; }}
QLineEdit#valueBox {{ background: transparent; border: none; padding: 2px 0; color: {TEXT}; selection-background-color: #DBEAFE; selection-color: {ACCENT_HOVER}; }}

/* Buttons */
QPushButton {{ background: {SURFACE}; color: #334155; border: 1px solid #D8E0EB; border-radius: 10px; padding: 8px 16px; font-size: 13px; font-weight: 600; }}
QPushButton:hover {{ background: {SURFACE_ALT}; border-color: #B9C6D8; color: {TEXT}; }}
QPushButton:pressed {{ background: #EEF2F7; }}
QPushButton:focus {{ border-color: {ACCENT}; }}
QPushButton:disabled {{ color: {TEXT_MUTED}; background: {SURFACE_ALT}; border-color: {BORDER}; }}
QPushButton#primaryButton {{ background: {ACCENT}; color: #FFFFFF; border: 1px solid {ACCENT}; }}
QPushButton#primaryButton:hover {{ background: {ACCENT_HOVER}; border-color: {ACCENT_HOVER}; color: #FFFFFF; }}
QPushButton#primaryButton:pressed {{ background: #1E40AF; border-color: #1E40AF; }}
QPushButton#primaryButton:disabled {{ background: #93C5FD; border-color: #93C5FD; color: #FFFFFF; }}
QPushButton#compactButton {{ padding: 8px 11px; font-size: 12px; }}
QPushButton#dangerOutlineButton {{ color: #B91C1C; border: 1px solid #FCA5A5; background: {SURFACE}; }}
QPushButton#dangerOutlineButton:hover {{ background: #FEF2F2; border-color: #F87171; color: #991B1B; }}
QPushButton#dangerOutlineButton:pressed {{ background: #FEE2E2; }}
QPushButton#dangerOutlineButton:disabled {{ color: #FCA5A5; border-color: #FECACA; background: {SURFACE_ALT}; }}
QPushButton#compactDangerButton {{ color: #B91C1C; border: 1px solid #FCA5A5; background: {SURFACE}; padding: 5px 10px; font-size: 12px; }}
QPushButton#compactDangerButton:hover {{ background: #FEF2F2; border-color: #F87171; color: #991B1B; }}
QPushButton#compactDangerButton:pressed {{ background: #FEE2E2; }}
QPushButton#compactDangerButton:disabled {{ color: #FCA5A5; border-color: #FECACA; background: {SURFACE_ALT}; }}
QPushButton#dangerButton {{ background: #DC2626; color: #FFFFFF; border: 1px solid #DC2626; }}
QPushButton#dangerButton:hover {{ background: #B91C1C; border-color: #B91C1C; color: #FFFFFF; }}
QPushButton#dangerButton:pressed {{ background: #991B1B; border-color: #991B1B; }}
QPushButton#dangerButton:disabled {{ background: #FCA5A5; border-color: #FCA5A5; color: #FFFFFF; }}

/* Confirmation callouts */
QFrame#dangerBox {{ background: #FEF2F2; border: 1px solid #FECACA; border-radius: 10px; }}
QLabel#dangerText {{ color: #B91C1C; font-size: 12px; }}
QStatusBar {{ background: {BG}; color: #475569; font-size: 12px; padding: 0px 24px 6px 24px; }}
QStatusBar::item {{ border: none; }}

/* Popup menus */
QMenu {{ background: {SURFACE}; border: 1px solid #DCE3EC; padding: 6px; }}
QMenu::item {{ padding: 7px 22px 7px 14px; border-radius: 6px; color: #334155; font-size: 12px; }}
QMenu::item:selected {{ background: {ACCENT_SOFT}; color: {ACCENT_HOVER}; }}
QMenu::item:disabled {{ color: {TEXT_MUTED}; }}
QMenu::separator {{ height: 1px; background: #E8EDF5; margin: 5px 8px; }}

/* Tabs */
QTabWidget::pane {{ border: none; background: transparent; top: 2px; }}
QTabWidget::tab-bar {{ left: 0px; }}
QTabBar {{ qproperty-drawBase: 0; background: transparent; }}
QTabBar::tab {{ background: transparent; color: {TEXT_SECONDARY}; border: 1px solid transparent; border-radius: 10px; padding: 9px 18px; margin-right: 4px; font-size: 13px; font-weight: 600; }}
QTabBar::tab:hover {{ color: {TEXT}; background: #E7ECF4; }}
QTabBar::tab:selected {{ color: {ACCENT_HOVER}; background: {SURFACE}; border: 1px solid #DCE4F0; }}
QTabBar::tab:focus {{ border-color: #B9C6D8; }}
QTabWidget#subTabs QTabBar::tab {{ padding: 6px 15px; font-size: 12px; border-radius: 8px; }}
QTabWidget#subTabs::pane {{ top: 5px; }}

/* Splitters: 10px clickable hit area, only the center ~4px is painted.
   (Avoid QSS margin here: Qt includes it in the handle layout size.) */
QSplitter::handle {{ background: transparent; }}
QSplitter::handle:horizontal {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 rgba(0,0,0,0), stop:0.29 rgba(0,0,0,0), stop:0.30 #DCE3EC, stop:0.70 #DCE3EC, stop:0.71 rgba(0,0,0,0), stop:1 rgba(0,0,0,0)); }}
QSplitter::handle:horizontal:hover {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 rgba(0,0,0,0), stop:0.29 rgba(0,0,0,0), stop:0.30 #93C5FD, stop:0.70 #93C5FD, stop:0.71 rgba(0,0,0,0), stop:1 rgba(0,0,0,0)); }}
QSplitter::handle:horizontal:pressed {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 rgba(0,0,0,0), stop:0.29 rgba(0,0,0,0), stop:0.30 {ACCENT}, stop:0.70 {ACCENT}, stop:0.71 rgba(0,0,0,0), stop:1 rgba(0,0,0,0)); }}
QSplitter::handle:vertical {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 rgba(0,0,0,0), stop:0.29 rgba(0,0,0,0), stop:0.30 #DCE3EC, stop:0.70 #DCE3EC, stop:0.71 rgba(0,0,0,0), stop:1 rgba(0,0,0,0)); }}
QSplitter::handle:vertical:hover {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 rgba(0,0,0,0), stop:0.29 rgba(0,0,0,0), stop:0.30 #93C5FD, stop:0.70 #93C5FD, stop:0.71 rgba(0,0,0,0), stop:1 rgba(0,0,0,0)); }}
QSplitter::handle:vertical:pressed {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 rgba(0,0,0,0), stop:0.29 rgba(0,0,0,0), stop:0.30 {ACCENT}, stop:0.70 {ACCENT}, stop:0.71 rgba(0,0,0,0), stop:1 rgba(0,0,0,0)); }}

/* Tables and trees */
QTableWidget, QTreeWidget {{ background: transparent; border: none; outline: 0; alternate-background-color: #FAFBFD; color: #1E293B; font-size: 13px; selection-background-color: {ACCENT_SOFT}; selection-color: {ACCENT_HOVER}; }}
QTableWidget::item {{ border: none; border-bottom: 1px solid #F1F5F9; padding: 0px 12px; }}
QTreeWidget::item {{ border: none; border-bottom: 1px solid #F1F5F9; padding: 0px 12px; }}
QTableWidget::item:hover, QTreeWidget::item:hover {{ background: #F8FAFC; }}
QTableWidget::item:selected, QTreeWidget::item:selected {{ background: {ACCENT_SOFT}; color: {ACCENT_HOVER}; }}
QTreeWidget::indicator, QTableWidget::indicator {{ width: 16px; height: 16px; margin-right: 4px; }}
QTreeWidget::indicator:unchecked, QTableWidget::indicator:unchecked {{ background: #FFFFFF; border: 1.5px solid #B6C2D2; border-radius: 4px; }}
QTreeWidget::indicator:unchecked:hover, QTableWidget::indicator:unchecked:hover {{ border-color: {ACCENT}; }}
QTreeWidget::indicator:checked, QTableWidget::indicator:checked {{ background: {ACCENT}; border: 1.5px solid {ACCENT}; border-radius: 4px; image: url("__CHECK_ICON__"); }}
QTreeWidget::indicator:checked:hover, QTableWidget::indicator:checked:hover {{ background: {ACCENT_HOVER}; border-color: {ACCENT_HOVER}; }}
QTreeWidget::indicator:indeterminate, QTableWidget::indicator:indeterminate {{ background: {ACCENT_SOFT}; border: 1.5px solid {ACCENT}; border-radius: 4px; }}
QHeaderView {{ background: transparent; }}
QHeaderView::section {{ background: transparent; color: {TEXT_SECONDARY}; border: none; border-bottom: 1px solid #E2E8F0; border-right: 1px solid #DCE3EC; padding: 8px 12px; font-size: 12px; font-weight: 600; }}
QHeaderView::section:hover {{ background: #F1F5F9; }}
QTableCornerButton::section {{ background: transparent; border: none; }}

/* Combo boxes (arrow is painted by StyledComboBox) */
QComboBox {{ background: {SURFACE}; border: 1px solid #D8E0EB; border-radius: 10px; padding: 7px 30px 7px 12px; min-height: 20px; color: #334155; font-size: 12px; font-weight: 600; }}
QComboBox:hover {{ background: {SURFACE_ALT}; border-color: #B9C6D8; color: {TEXT}; }}
QComboBox:focus {{ background: {SURFACE}; border: 1px solid {ACCENT}; }}
QComboBox:on {{ background: {SURFACE}; border: 1px solid {ACCENT}; }}
QComboBox:disabled {{ color: {TEXT_MUTED}; background: {SURFACE_ALT}; border-color: {BORDER}; }}
QComboBox::drop-down {{ border: none; width: 30px; }}
QComboBox::down-arrow {{ image: none; width: 0px; height: 0px; }}
QComboBox QAbstractItemView {{ background: {SURFACE}; border: 1px solid #DCE3EC; border-radius: 10px; padding: 5px; outline: 0; color: #334155; font-size: 12px; selection-background-color: {ACCENT_SOFT}; selection-color: {ACCENT_HOVER}; }}
QComboBox QAbstractItemView::item {{ min-height: 28px; padding: 4px 10px; border-radius: 6px; }}
QComboBox QAbstractItemView::item:selected {{ background: {ACCENT_SOFT}; color: {ACCENT_HOVER}; }}
QComboBox QAbstractItemView::item:hover {{ background: #F1F5F9; }}

/* Progress bars */
QProgressBar {{ background: #E2E8F0; border: none; border-radius: 4px; min-height: 8px; max-height: 8px; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 4px; }}

/* Text areas */
QPlainTextEdit {{ background: #FBFCFE; border: 1px solid {BORDER}; border-radius: 10px; padding: 10px 12px; color: #1E293B; font-size: 12px; selection-background-color: #DBEAFE; selection-color: {ACCENT_HOVER}; }}

/* Scrollbars */
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px 1px 2px 1px; }}
QScrollBar::handle:vertical {{ background: #CBD5E1; border-radius: 4px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: {TEXT_MUTED}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; background: none; border: none; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 1px 2px 1px 2px; }}
QScrollBar::handle:horizontal {{ background: #CBD5E1; border-radius: 4px; min-width: 30px; }}
QScrollBar::handle:horizontal:hover {{ background: {TEXT_MUTED}; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0px; background: none; border: none; }}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: transparent; }}
"""


def check_icon_path() -> str:
    """Generate a small white check-mark PNG for the checkbox stylesheet.

    Qt stylesheets do not load ``data:`` URIs reliably, so the check mark is
    rendered once with QPainter and written to a temp file referenced via url().
    """
    path = os.path.join(tempfile.gettempdir(), "ai-process-monitor-check.png")
    try:
        if os.path.exists(path) and os.path.getsize(path) > 0:
            return path
        if QApplication.instance() is None:
            return ""
        pixmap = QPixmap(32, 32)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(QColor("#FFFFFF"), 4.4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.drawLine(QPointF(6.4, 16.8), QPointF(12.8, 23.2))
        painter.drawLine(QPointF(12.8, 23.2), QPointF(25.6, 8.8))
        painter.end()
        pixmap.save(path, "PNG")
    except OSError:
        return ""
    return path


def apply_theme(app: QApplication) -> None:
    """Apply a consistent light Fusion-based look regardless of macOS appearance."""
    app.setStyle("Fusion")

    palette = QPalette()
    palette.setColor(QPalette.Window, QColor(BG))
    palette.setColor(QPalette.WindowText, QColor(TEXT))
    palette.setColor(QPalette.Base, QColor(SURFACE))
    palette.setColor(QPalette.AlternateBase, QColor("#FAFBFD"))
    palette.setColor(QPalette.Text, QColor(TEXT))
    palette.setColor(QPalette.Button, QColor(SURFACE))
    palette.setColor(QPalette.ButtonText, QColor("#334155"))
    palette.setColor(QPalette.Highlight, QColor("#DBEAFE"))
    palette.setColor(QPalette.HighlightedText, QColor(ACCENT_HOVER))
    palette.setColor(QPalette.ToolTipBase, QColor(TEXT))
    palette.setColor(QPalette.ToolTipText, QColor("#F8FAFC"))
    palette.setColor(QPalette.PlaceholderText, QColor(TEXT_MUTED))
    palette.setColor(QPalette.Link, QColor(ACCENT))
    app.setPalette(palette)

    font = QFontDatabase.systemFont(QFontDatabase.GeneralFont)
    font.setPixelSize(13)
    app.setFont(font)
    app.setStyleSheet(STYLESHEET.replace("__CHECK_ICON__", check_icon_path()))
