"""Visual themes (light / dark) for the AI Process Monitor UI.

Colours are resolved through the active palette at call time.  Modules should
access colour tokens as ``theme.TOKEN`` (for example ``theme.ACCENT``) instead
of importing their values at module import time, so switching themes updates
live widgets without restarting the application.
"""

from __future__ import annotations

import colorsys
import os
import re
import tempfile
import weakref
from typing import Callable

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import (
    QColor, QFont, QFontDatabase, QFontInfo, QPainter, QPalette, QPen, QPixmap,
)
from PySide6.QtWidgets import QApplication

THEME_KEY = "ui/theme"
THEME_LIGHT = "light"
THEME_DARK = "dark"
DEFAULT_THEME = THEME_LIGHT

LIGHT_PALETTE: dict[str, str] = {
    # Core palette
    "BG": "#F3F5F9",
    "SURFACE": "#FFFFFF",
    "SURFACE_ALT": "#F8FAFC",
    "SURFACE_HOVER": "#F1F5F9",
    "SURFACE_SUBTLE": "#FAFBFD",
    "SURFACE_EDITOR": "#FBFCFE",
    "BORDER": "#E4E8F0",
    "BORDER_SOFT": "#EDF1F6",
    "BORDER_CARD": "#E8EDF5",
    "BORDER_INPUT": "#DCE3EC",
    "BORDER_STRONG": "#D8E0EB",
    "BORDER_HOVER": "#B9C6D8",
    "BORDER_SUBTLE": "#DCE4F0",
    "TREE_LINE": "#F1F5F9",
    "HEADER_BORDER": "#E2E8F0",
    "TEXT": "#0F172A",
    "TEXT_SECONDARY": "#64748B",
    "TEXT_MUTED": "#94A3B8",
    "TEXT_BODY": "#334155",
    "TEXT_SOFT": "#475569",
    "ACCENT": "#2563EB",
    "ACCENT_HOVER": "#1D4ED8",
    "ACCENT_SOFT": "#EFF6FF",
    "ACCENT_SOFT_BORDER": "#DBEAFE",
    "ACCENT_PRESSED": "#1E40AF",
    "ACCENT_DISABLED": "#93C5FD",
    "SELECTION_BG": "#EFF6FF",
    "SCROLL_HANDLE": "#CBD5E1",
    "PROGRESS_TRACK": "#E2E8F0",
    "CHECKBOX_BG": "#FFFFFF",
    "CHECKBOX_BORDER": "#B6C2D2",
    "TOOLTIP_BG": "#0F172A",
    "TOOLTIP_FG": "#F8FAFC",
    # Semantic colours
    "BLUE": "#2563EB",
    "VIOLET": "#7C3AED",
    "AMBER": "#D97706",
    "GREEN": "#059669",
    "RED": "#DC2626",
    "TEAL": "#0D9488",
    "PINK": "#DB2777",
    "SLATE": "#64748B",
    "CPU_COLOR": "#2563EB",
    "MEMORY_COLOR": "#F59E0B",
    # Alerts / status
    "DANGER_FG": "#B91C1C",
    "DANGER_BG": "#FEF2F2",
    "DANGER_BORDER": "#FECACA",
    "DANGER_STRONG": "#DC2626",
    "DANGER_HOVER": "#B91C1C",
    "DANGER_PRESSED": "#991B1B",
    "DANGER_DISABLED": "#FCA5A5",
    "DANGER_OUTLINE_BORDER": "#FCA5A5",
    "DANGER_OUTLINE_HOVER_BORDER": "#F87171",
    "DANGER_OUTLINE_DISABLED_BG": "#FECACA",
    "WARN_FG": "#B45309",
    "WARN_BG": "#FFFBEB",
    "WARN_BORDER": "#FDE68A",
    "WARN_DEEP": "#92400E",
    "STATUS_OK": "#10B981",
    "STATUS_WARN": "#F59E0B",
    "STATUS_ERROR": "#DC2626",
    "CHART_GRID": "#EEF2F7",
    "CHART_AXIS": "#E2E8F0",
    "CHART_POINT_RING": "#FFFFFF",
    "CHART_HOVER_BG": "#EC0F172A",
    "CHART_HOVER_TEXT": "#F8FAFC",
    "CHART_HOVER_MUTED": "#CBD5E1",
    "CHART_HOVER_CPU": "#60A5FA",
    "CHART_HOVER_MEM": "#FBBF24",
    "CHART_EMPTY_TITLE": "#64748B",
    "CHART_EMPTY_SUB": "#94A3B8",
    "CHART_LABEL": "#94A3B8",
    "CHART_CURSOR": "#CBD5E1",
    "TOGGLE_OFF": "#CBD5E1",
    "TOGGLE_OFF_DISABLED": "#E2E8F0",
    "TOGGLE_KNOB": "#FFFFFF",
    "TOGGLE_KNOB_BORDER": "#1E0F172A",
    "TOGGLE_FOCUS": "#6E2563EB",
    "AVATAR_TEXT": "#FFFFFF",
    "ACCENT_GRADIENT_START": "#3B82F6",
    "ACCENT_GRADIENT_END": "#7C3AED",
}

DARK_PALETTE: dict[str, str] = {
    # Core palette
    "BG": "#0B1220",
    "SURFACE": "#111A2B",
    "SURFACE_ALT": "#162235",
    "SURFACE_HOVER": "#1E2C42",
    "SURFACE_SUBTLE": "#0F1929",
    "SURFACE_EDITOR": "#0E1726",
    "BORDER": "#243247",
    "BORDER_SOFT": "#1C293C",
    "BORDER_CARD": "#223147",
    "BORDER_INPUT": "#2D3F58",
    "BORDER_STRONG": "#33465F",
    "BORDER_HOVER": "#465D7C",
    "BORDER_SUBTLE": "#2B3D56",
    "TREE_LINE": "#1A283C",
    "HEADER_BORDER": "#2A3B53",
    "TEXT": "#E6EDF7",
    "TEXT_SECONDARY": "#9FB0C7",
    "TEXT_MUTED": "#6F819B",
    "TEXT_BODY": "#CBD6E6",
    "TEXT_SOFT": "#A9BBD2",
    "ACCENT": "#3B82F6",
    "ACCENT_HOVER": "#60A5FA",
    "ACCENT_SOFT": "#17264A",
    "ACCENT_SOFT_BORDER": "#25427A",
    "ACCENT_PRESSED": "#2563EB",
    "ACCENT_DISABLED": "#1E3A6E",
    "SELECTION_BG": "#17264A",
    "SCROLL_HANDLE": "#3A4E6B",
    "PROGRESS_TRACK": "#22324A",
    "CHECKBOX_BG": "#0B1220",
    "CHECKBOX_BORDER": "#4A6080",
    "TOOLTIP_BG": "#E6EDF7",
    "TOOLTIP_FG": "#0B1220",
    # Semantic colours
    "BLUE": "#60A5FA",
    "VIOLET": "#A78BFA",
    "AMBER": "#FBBF24",
    "GREEN": "#34D399",
    "RED": "#F87171",
    "TEAL": "#2DD4BF",
    "PINK": "#F472B6",
    "SLATE": "#94A3B8",
    "CPU_COLOR": "#60A5FA",
    "MEMORY_COLOR": "#FBBF24",
    # Alerts / status
    "DANGER_FG": "#FCA5A5",
    "DANGER_BG": "#3A1418",
    "DANGER_BORDER": "#7F1D1D",
    "DANGER_STRONG": "#DC2626",
    "DANGER_HOVER": "#EF4444",
    "DANGER_PRESSED": "#B91C1C",
    "DANGER_DISABLED": "#7F1D1D",
    "DANGER_OUTLINE_BORDER": "#7F1D1D",
    "DANGER_OUTLINE_HOVER_BORDER": "#B91C1C",
    "DANGER_OUTLINE_DISABLED_BG": "#3A1418",
    "WARN_FG": "#FBBF24",
    "WARN_BG": "#3A2A0A",
    "WARN_BORDER": "#78500F",
    "WARN_DEEP": "#FCD34D",
    "STATUS_OK": "#34D399",
    "STATUS_WARN": "#FBBF24",
    "STATUS_ERROR": "#F87171",
    "CHART_GRID": "#1A283C",
    "CHART_AXIS": "#2A3B53",
    "CHART_POINT_RING": "#0B1220",
    "CHART_HOVER_BG": "#F0020617",
    "CHART_HOVER_TEXT": "#E6EDF7",
    "CHART_HOVER_MUTED": "#94A3B8",
    "CHART_HOVER_CPU": "#93C5FD",
    "CHART_HOVER_MEM": "#FCD34D",
    "CHART_EMPTY_TITLE": "#9FB0C7",
    "CHART_EMPTY_SUB": "#6F819B",
    "CHART_LABEL": "#6F819B",
    "CHART_CURSOR": "#465D7C",
    "TOGGLE_OFF": "#3A4E6B",
    "TOGGLE_OFF_DISABLED": "#22324A",
    "TOGGLE_KNOB": "#E6EDF7",
    "TOGGLE_KNOB_BORDER": "#6E020617",
    "TOGGLE_FOCUS": "#8C60A5FA",
    "AVATAR_TEXT": "#FFFFFF",
    "ACCENT_GRADIENT_START": "#3B82F6",
    "ACCENT_GRADIENT_END": "#8B5CF6",
}

PALETTES = {THEME_LIGHT: LIGHT_PALETTE, THEME_DARK: DARK_PALETTE}

# Badge / pill tones: name -> (foreground, background, border) per theme.
_TONES: dict[str, dict[str, tuple[str, str, str]]] = {
    THEME_LIGHT: {
        "green": ("#047857", "#ECFDF5", "#A7F3D0"),
        "slate": ("#475569", "#F1F5F9", "#E2E8F0"),
        "amber": ("#B45309", "#FFFBEB", "#FDE68A"),
        "red": ("#B91C1C", "#FEF2F2", "#FECACA"),
        "blue": ("#1D4ED8", "#EFF6FF", "#BFDBFE"),
        "sky": ("#0369A1", "#F0F9FF", "#BAE6FD"),
        "violet": ("#6D28D9", "#F5F3FF", "#DDD6FE"),
        "teal": ("#0D9488", "#F0FDFA", "#99F6E4"),
    },
    THEME_DARK: {
        "green": ("#34D399", "#0C2E24", "#1F6B52"),
        "slate": ("#B6C5D9", "#1B283B", "#31445C"),
        "amber": ("#FBBF24", "#35270A", "#7A5512"),
        "red": ("#FCA5A5", "#3A1418", "#7F1D1D"),
        "blue": ("#93C5FD", "#17264A", "#2C4E93"),
        "sky": ("#7DD3FC", "#0B2A3D", "#1D5E82"),
        "violet": ("#C4B5FD", "#2A1B4D", "#5B3AA8"),
        "teal": ("#5EEAD4", "#0B2F2E", "#1B6B66"),
    },
}

# Accent dot colour per AI tool category (brand-inspired; light theme).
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

_current_theme = DEFAULT_THEME
_theme_listeners: list[Callable[[str], None]] = []
_category_dark_cache: dict[str, str] = {}


# ------------------------------------------------------------------ helpers
def normalize_theme(value: object) -> str:
    raw = str(value or "").strip().lower()
    if raw in {THEME_DARK, "darkmode", "night"}:
        return THEME_DARK
    return THEME_LIGHT


def current_theme() -> str:
    return _current_theme


def palette(name: str | None = None) -> dict[str, str]:
    key = normalize_theme(name if name is not None else _current_theme)
    return PALETTES[key]


def color(token: str, name: str | None = None) -> str:
    """Resolve a palette token for the given (or active) theme."""
    if token in CATEGORY_COLORS:
        return category_color(token)
    if token in ("rgba",):
        return token
    pal = palette(name)
    if token in pal:
        return pal[token]
    return token


def qcolor(token: str, name: str | None = None) -> QColor:
    return QColor(color(token, name))


def tone(name: str, theme_name: str | None = None) -> tuple[str, str, str]:
    key = normalize_theme(theme_name if theme_name is not None else _current_theme)
    return _TONES[key].get(name, _TONES[key]["slate"])


def tone_colors(name: str, theme_name: str | None = None) -> tuple[str, str, str]:
    return tone(name, theme_name)


def __getattr__(name: str):
    pal = PALETTES[normalize_theme(_current_theme)]
    if name in pal:
        return pal[name]
    if name in CATEGORY_COLORS:
        return category_color(name)
    raise AttributeError(f"module 'theme' has no attribute {name!r}")


def _adapt_category_for_dark(value: str) -> str:
    key = value.upper()
    cached = _category_dark_cache.get(key)
    if cached:
        return cached
    try:
        r = int(key[1:3], 16) / 255.0
        g = int(key[3:5], 16) / 255.0
        b = int(key[5:7], 16) / 255.0
    except (ValueError, IndexError):
        return value
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    l = max(l, 0.62)
    s = min(max(s, 0.45), 0.82)
    nr, ng, nb = colorsys.hls_to_rgb(h, l, s)
    adapted = "#%02X%02X%02X" % (round(nr * 255), round(ng * 255), round(nb * 255))
    _category_dark_cache[key] = adapted
    return adapted


def category_color(name: str) -> str:
    """Return a stable accent colour for a tool/category name."""
    if not name:
        return color("TEXT_MUTED")
    if name in CATEGORY_COLORS:
        base = CATEGORY_COLORS[name]
    else:
        base = _FALLBACK_COLORS[sum(ord(ch) for ch in name) % len(_FALLBACK_COLORS)]
    if _current_theme == THEME_DARK:
        return _adapt_category_for_dark(base)
    return base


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


# ------------------------------------------------------------ HTML colouring
_HTML_HEX_RE = re.compile(r"#[0-9A-Fa-f]{6}\b")

# Canonical light-theme hex colours used inside rich-text strings map to active
# palette tokens / tone slots so HTML labels follow theme changes without
# rewriting their source strings.
def _build_html_color_map() -> dict[str, tuple]:
    mapping: dict[str, tuple] = {}
    for token in (
        "BG", "SURFACE", "SURFACE_ALT", "SURFACE_HOVER", "SURFACE_SUBTLE",
        "SURFACE_EDITOR", "BORDER", "BORDER_SOFT", "BORDER_CARD", "BORDER_INPUT",
        "BORDER_STRONG", "BORDER_HOVER", "BORDER_SUBTLE", "TREE_LINE",
        "HEADER_BORDER", "TEXT", "TEXT_SECONDARY", "TEXT_MUTED", "TEXT_BODY",
        "TEXT_SOFT", "ACCENT", "ACCENT_HOVER", "ACCENT_SOFT",
        "ACCENT_SOFT_BORDER", "ACCENT_PRESSED", "SELECTION_BG", "DANGER_FG",
        "DANGER_BG", "DANGER_BORDER", "DANGER_STRONG", "WARN_FG", "WARN_BG",
        "WARN_BORDER", "WARN_DEEP", "BLUE", "VIOLET", "AMBER", "GREEN", "RED",
        "TEAL", "PINK", "SLATE", "STATUS_OK", "STATUS_WARN", "STATUS_ERROR",
        "PROGRESS_TRACK", "SCROLL_HANDLE", "CHART_GRID", "CHART_AXIS",
    ):
        mapping.setdefault(LIGHT_PALETTE[token].lower(), ("token", token))
    for name, values in _TONES[THEME_LIGHT].items():
        for slot, value in enumerate(values):
            mapping[value.lower()] = ("tone", name, slot)
    mapping.update({
        "#1e293b": ("token", "TEXT_BODY"),
        "#2563eb": ("token", "ACCENT"),
        "#3b82f6": ("token", "ACCENT"),
        "#d97706": ("token", "AMBER"),
        "#059669": ("token", "GREEN"),
        "#64748b": ("token", "TEXT_SECONDARY"),
        "#475569": ("token", "TEXT_SOFT"),
        "#334155": ("token", "TEXT_BODY"),
        "#94a3b8": ("token", "TEXT_MUTED"),
        "#f8fafc": ("token", "SURFACE_ALT"),
        "#e4e8f0": ("token", "BORDER"),
        "#e8edf5": ("token", "BORDER_CARD"),
        "#fbfcfe": ("token", "SURFACE_EDITOR"),
    })
    return mapping


_HTML_COLOR_MAP = _build_html_color_map()


def source_color(token: str) -> str:
    """Return the canonical light-theme colour for a token, if any."""
    if token in LIGHT_PALETTE:
        return LIGHT_PALETTE[token]
    return token


def source_tone(name: str, slot: int = 0) -> str:
    return _TONES[THEME_LIGHT].get(name, _TONES[THEME_LIGHT]["slate"])[slot]


def _resolve_html_color(hex_code: str, palette_name: str) -> str:
    entry = _HTML_COLOR_MAP.get(hex_code)
    if entry is None:
        return hex_code
    if entry[0] == "token":
        return PALETTES[palette_name][entry[1]]
    return _TONES[palette_name][entry[1]][entry[2]]


def themed_html(text: str, theme_name: str | None = None) -> str:
    """Map canonical light-theme HTML colours onto the active theme palette."""
    if not isinstance(text, str) or "#" not in text:
        return text
    name = normalize_theme(theme_name if theme_name is not None else _current_theme)
    if name == THEME_LIGHT:
        return text
    return _HTML_HEX_RE.sub(
        lambda m: _resolve_html_color(m.group(0).lower(), name), text
    )


# ---------------------------------------------------------------- stylesheet
def build_stylesheet(theme_name: str | None = None) -> str:
    p = palette(theme_name)
    c = lambda token: p.get(token, token)  # noqa: E731
    g = lambda name: "".join(_TONES[normalize_theme(theme_name or _current_theme)][name])  # noqa: E731
    del g  # tones are resolved directly in widgets
    return f"""
QMainWindow, QWidget#centralRoot {{ background: {c('BG')}; }}
QDialog, QMessageBox {{ background: {c('BG')}; }}
QToolTip {{ background: {c('TOOLTIP_BG')}; color: {c('TOOLTIP_FG')}; border: none; padding: 6px 8px; font-size: 12px; }}
QLabel {{ color: {c('TEXT')}; }}
QLabel#emptyOverlay {{ color: {c('TEXT_MUTED')}; font-size: 12px; background: transparent; }}

/* Header */
QLabel#appTitle {{ font-size: 21px; font-weight: 700; color: {c('TEXT')}; }}
QLabel#appSubtitle {{ font-size: 12px; color: {c('TEXT_SECONDARY')}; }}
QFrame#statusPill {{ background: {c('SURFACE')}; border: 1px solid {c('BORDER')}; border-radius: 16px; }}
QLabel#statusText {{ color: {c('TEXT_SOFT')}; font-size: 12px; font-weight: 600; }}

/* Metric cards */
QFrame#metricCard {{ background: {c('SURFACE')}; border: 1px solid {c('BORDER')}; border-radius: 14px; }}
QLabel#metricTitle {{ color: {c('TEXT_SECONDARY')}; font-size: 12px; font-weight: 600; }}
QLabel#metricValue {{ color: {c('TEXT')}; font-size: 27px; font-weight: 700; }}
QLabel#metricUnit {{ color: {c('TEXT_SECONDARY')}; font-size: 12px; font-weight: 600; padding-bottom: 6px; }}
QLabel#metricCaption {{ color: {c('TEXT_MUTED')}; font-size: 11px; }}

/* Panels and sub-cards */
QFrame#panel {{ background: {c('SURFACE')}; border: 1px solid {c('BORDER')}; border-radius: 14px; }}
QFrame#infoCard {{ background: {c('SURFACE_ALT')}; border: 1px solid {c('BORDER_CARD')}; border-radius: 12px; }}
QFrame#codeBox {{ background: {c('SURFACE_ALT')}; border: 1px solid {c('BORDER_CARD')}; border-radius: 10px; }}
QFrame#legendChip {{ background: {c('SURFACE_ALT')}; border: 1px solid {c('BORDER_CARD')}; border-radius: 13px; }}
QLabel#legendName {{ color: {c('TEXT_SECONDARY')}; font-size: 12px; font-weight: 600; }}
QLabel#legendValue {{ color: {c('TEXT')}; font-size: 12px; font-weight: 700; }}
QLabel#panelTitle {{ color: {c('TEXT')}; font-size: 14px; font-weight: 700; }}
QLabel#panelHint {{ color: {c('TEXT_MUTED')}; font-size: 12px; }}
QLabel#mutedNote {{ color: {c('TEXT_MUTED')}; font-size: 11px; }}
QLabel#summaryBar {{ background: {c('SURFACE_ALT')}; border: 1px solid {c('BORDER_CARD')}; border-radius: 10px; padding: 8px 12px; color: {c('TEXT_SOFT')}; font-size: 12px; }}
QLabel#toolbarLabel {{ color: {c('TEXT_SECONDARY')}; font-size: 12px; font-weight: 600; }}
QLabel#versionChip {{ background: {c('ACCENT_SOFT')}; color: {c('ACCENT_HOVER')}; border: 1px solid {c('ACCENT_SOFT_BORDER')}; border-radius: 10px; padding: 3px 10px; font-size: 11px; font-weight: 700; }}
QLabel#infoTitle {{ color: {c('TEXT')}; font-size: 13px; font-weight: 700; }}
QLabel#infoText {{ color: {c('TEXT_SECONDARY')}; font-size: 12px; }}
QLabel#sectionLabel {{ color: {c('TEXT_SECONDARY')}; font-size: 11px; font-weight: 700; }}
QLabel#fieldLabel {{ color: {c('TEXT_MUTED')}; font-size: 11px; font-weight: 600; }}
QLabel#fieldValue {{ color: {c('TEXT')}; font-size: 13px; }}
QLabel#dialogTitle {{ color: {c('TEXT')}; font-size: 20px; font-weight: 700; }}
QLabel#dialogSubtitle {{ color: {c('TEXT_SECONDARY')}; font-size: 12px; }}

/* Inputs */
QLineEdit {{ background: {c('SURFACE')}; border: 1px solid {c('BORDER_INPUT')}; border-radius: 10px; padding: 8px 10px; color: {c('TEXT')}; font-size: 13px; selection-background-color: {c('ACCENT_SOFT_BORDER')}; selection-color: {c('ACCENT_HOVER')}; }}
QLineEdit:hover {{ border-color: {c('BORDER_HOVER')}; }}
QLineEdit:focus {{ border: 1px solid {c('ACCENT')}; }}
QLineEdit:disabled {{ color: {c('TEXT_MUTED')}; background: {c('SURFACE_ALT')}; border-color: {c('BORDER')}; }}
QLineEdit#searchBox {{ padding-left: 4px; min-height: 22px; }}
QLineEdit#filterBox {{ padding: 7px 10px; min-height: 18px; font-size: 12px; }}
QLineEdit#valueBox {{ background: transparent; border: none; padding: 2px 0; color: {c('TEXT')}; selection-background-color: {c('ACCENT_SOFT_BORDER')}; selection-color: {c('ACCENT_HOVER')}; }}

/* Buttons */
QPushButton {{ background: {c('SURFACE')}; color: {c('TEXT_BODY')}; border: 1px solid {c('BORDER_STRONG')}; border-radius: 10px; padding: 8px 16px; font-size: 13px; font-weight: 600; }}
QPushButton:hover {{ background: {c('SURFACE_ALT')}; border-color: {c('BORDER_HOVER')}; color: {c('TEXT')}; }}
QPushButton:pressed {{ background: {c('SURFACE_HOVER')}; }}
QPushButton:focus {{ border-color: {c('ACCENT')}; }}
QPushButton:disabled {{ color: {c('TEXT_MUTED')}; background: {c('SURFACE_ALT')}; border-color: {c('BORDER')}; }}
QPushButton#primaryButton {{ background: {c('ACCENT')}; color: #FFFFFF; border: 1px solid {c('ACCENT')}; }}
QPushButton#primaryButton:hover {{ background: {c('ACCENT_HOVER')}; border-color: {c('ACCENT_HOVER')}; color: #FFFFFF; }}
QPushButton#primaryButton:pressed {{ background: {c('ACCENT_PRESSED')}; border-color: {c('ACCENT_PRESSED')}; }}
QPushButton#primaryButton:disabled {{ background: {c('ACCENT_DISABLED')}; border-color: {c('ACCENT_DISABLED')}; color: #FFFFFF; }}
QPushButton#compactButton {{ padding: 8px 11px; font-size: 12px; }}
QPushButton#dangerOutlineButton {{ color: {c('DANGER_FG')}; border: 1px solid {c('DANGER_OUTLINE_BORDER')}; background: {c('SURFACE')}; }}
QPushButton#dangerOutlineButton:hover {{ background: {c('DANGER_BG')}; border-color: {c('DANGER_OUTLINE_HOVER_BORDER')}; color: {c('DANGER_FG')}; }}
QPushButton#dangerOutlineButton:pressed {{ background: {c('DANGER_BORDER')}; }}
QPushButton#dangerOutlineButton:disabled {{ color: {c('DANGER_DISABLED')}; border-color: {c('DANGER_BORDER')}; background: {c('SURFACE_ALT')}; }}
QPushButton#compactDangerButton {{ color: {c('DANGER_FG')}; border: 1px solid {c('DANGER_OUTLINE_BORDER')}; background: {c('SURFACE')}; padding: 5px 10px; font-size: 12px; }}
QPushButton#compactDangerButton:hover {{ background: {c('DANGER_BG')}; border-color: {c('DANGER_OUTLINE_HOVER_BORDER')}; color: {c('DANGER_FG')}; }}
QPushButton#compactDangerButton:pressed {{ background: {c('DANGER_BORDER')}; }}
QPushButton#compactDangerButton:disabled {{ color: {c('DANGER_DISABLED')}; border-color: {c('DANGER_BORDER')}; background: {c('SURFACE_ALT')}; }}
QPushButton#dangerButton {{ background: {c('DANGER_STRONG')}; color: #FFFFFF; border: 1px solid {c('DANGER_STRONG')}; }}
QPushButton#dangerButton:hover {{ background: {c('DANGER_HOVER')}; border-color: {c('DANGER_HOVER')}; color: #FFFFFF; }}
QPushButton#dangerButton:pressed {{ background: {c('DANGER_PRESSED')}; border-color: {c('DANGER_PRESSED')}; }}
QPushButton#dangerButton:disabled {{ background: {c('DANGER_DISABLED')}; border-color: {c('DANGER_DISABLED')}; color: #FFFFFF; }}

/* Confirmation callouts */
QFrame#dangerBox {{ background: {c('DANGER_BG')}; border: 1px solid {c('DANGER_BORDER')}; border-radius: 10px; }}
QLabel#dangerText {{ color: {c('DANGER_FG')}; font-size: 12px; }}
QStatusBar {{ background: {c('BG')}; color: {c('TEXT_SOFT')}; font-size: 12px; padding: 0px 24px 6px 24px; }}
QStatusBar::item {{ border: none; }}

/* Popup menus */
QMenu {{ background: {c('SURFACE')}; border: 1px solid {c('BORDER_INPUT')}; padding: 6px; }}
QMenu::item {{ padding: 7px 22px 7px 14px; border-radius: 6px; color: {c('TEXT_BODY')}; font-size: 12px; }}
QMenu::item:selected {{ background: {c('ACCENT_SOFT')}; color: {c('ACCENT_HOVER')}; }}
QMenu::item:disabled {{ color: {c('TEXT_MUTED')}; }}
QMenu::separator {{ height: 1px; background: {c('BORDER_CARD')}; margin: 5px 8px; }}

/* Tabs */
QTabWidget::pane {{ border: none; background: transparent; top: 2px; }}
QTabWidget::tab-bar {{ left: 0px; }}
QTabBar {{ qproperty-drawBase: 0; background: transparent; }}
QTabBar::tab {{ background: transparent; color: {c('TEXT_SECONDARY')}; border: 1px solid transparent; border-radius: 10px; padding: 9px 18px; margin-right: 4px; font-size: 13px; font-weight: 600; }}
QTabBar::tab:hover {{ color: {c('TEXT')}; background: {c('SURFACE_HOVER')}; }}
QTabBar::tab:selected {{ color: {c('ACCENT_HOVER')}; background: {c('SURFACE')}; border: 1px solid {c('BORDER_SUBTLE')}; }}
QTabBar::tab:focus {{ border-color: {c('BORDER_HOVER')}; }}
QTabWidget#subTabs QTabBar::tab {{ padding: 6px 15px; font-size: 12px; border-radius: 8px; }}
QTabWidget#subTabs::pane {{ top: 5px; }}

/* Splitters: 10px clickable hit area, only the center ~4px is painted.
   (Avoid QSS margin here: Qt includes it in the handle layout size.) */
QSplitter::handle {{ background: transparent; }}
QSplitter::handle:horizontal {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 rgba(0,0,0,0), stop:0.29 rgba(0,0,0,0), stop:0.30 {c('BORDER_SUBTLE')}, stop:0.70 {c('BORDER_SUBTLE')}, stop:0.71 rgba(0,0,0,0), stop:1 rgba(0,0,0,0)); }}
QSplitter::handle:horizontal:hover {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 rgba(0,0,0,0), stop:0.29 rgba(0,0,0,0), stop:0.30 {c('ACCENT_DISABLED')}, stop:0.70 {c('ACCENT_DISABLED')}, stop:0.71 rgba(0,0,0,0), stop:1 rgba(0,0,0,0)); }}
QSplitter::handle:horizontal:pressed {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 rgba(0,0,0,0), stop:0.29 rgba(0,0,0,0), stop:0.30 {c('ACCENT')}, stop:0.70 {c('ACCENT')}, stop:0.71 rgba(0,0,0,0), stop:1 rgba(0,0,0,0)); }}
QSplitter::handle:vertical {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 rgba(0,0,0,0), stop:0.29 rgba(0,0,0,0), stop:0.30 {c('BORDER_SUBTLE')}, stop:0.70 {c('BORDER_SUBTLE')}, stop:0.71 rgba(0,0,0,0), stop:1 rgba(0,0,0,0)); }}
QSplitter::handle:vertical:hover {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 rgba(0,0,0,0), stop:0.29 rgba(0,0,0,0), stop:0.30 {c('ACCENT_DISABLED')}, stop:0.70 {c('ACCENT_DISABLED')}, stop:0.71 rgba(0,0,0,0), stop:1 rgba(0,0,0,0)); }}
QSplitter::handle:vertical:pressed {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 rgba(0,0,0,0), stop:0.29 rgba(0,0,0,0), stop:0.30 {c('ACCENT')}, stop:0.70 {c('ACCENT')}, stop:0.71 rgba(0,0,0,0), stop:1 rgba(0,0,0,0)); }}

/* Tables and trees */
QTableWidget, QTreeWidget {{ background: transparent; border: none; outline: 0; alternate-background-color: {c('SURFACE_SUBTLE')}; color: {c('TEXT_BODY')}; font-size: 13px; selection-background-color: {c('ACCENT_SOFT')}; selection-color: {c('ACCENT_HOVER')}; }}
QTableWidget::item {{ border: none; border-bottom: 1px solid {c('TREE_LINE')}; padding: 0px 12px; }}
QTreeWidget::item {{ border: none; border-bottom: 1px solid {c('TREE_LINE')}; padding: 0px 12px; }}
QTableWidget::item:hover, QTreeWidget::item:hover {{ background: {c('SURFACE_ALT')}; }}
QTableWidget::item:selected, QTreeWidget::item:selected {{ background: {c('ACCENT_SOFT')}; color: {c('ACCENT_HOVER')}; }}
QTreeWidget::indicator, QTableWidget::indicator {{ width: 16px; height: 16px; margin-right: 4px; }}
QTreeWidget::indicator:unchecked, QTableWidget::indicator:unchecked {{ background: {c('CHECKBOX_BG')}; border: 1.5px solid {c('CHECKBOX_BORDER')}; border-radius: 4px; }}
QTreeWidget::indicator:unchecked:hover, QTableWidget::indicator:unchecked:hover {{ border-color: {c('ACCENT')}; }}
QTreeWidget::indicator:checked, QTableWidget::indicator:checked {{ background: {c('ACCENT')}; border: 1.5px solid {c('ACCENT')}; border-radius: 4px; image: url("__CHECK_ICON__"); }}
QTreeWidget::indicator:checked:hover, QTableWidget::indicator:checked:hover {{ background: {c('ACCENT_HOVER')}; border-color: {c('ACCENT_HOVER')}; }}
QTreeWidget::indicator:indeterminate, QTableWidget::indicator:indeterminate {{ background: {c('ACCENT_SOFT')}; border: 1.5px solid {c('ACCENT')}; border-radius: 4px; }}
QHeaderView {{ background: transparent; }}
QHeaderView::section {{ background: transparent; color: {c('TEXT_SECONDARY')}; border: none; border-bottom: 1px solid {c('HEADER_BORDER')}; border-right: 1px solid {c('BORDER_INPUT')}; padding: 8px 12px; font-size: 12px; font-weight: 600; }}
QHeaderView::section:hover {{ background: {c('SURFACE_HOVER')}; }}
QTableCornerButton::section {{ background: transparent; border: none; }}

/* Combo boxes (arrow is painted by StyledComboBox) */
QComboBox {{ background: {c('SURFACE')}; border: 1px solid {c('BORDER_STRONG')}; border-radius: 10px; padding: 7px 30px 7px 12px; min-height: 20px; color: {c('TEXT_BODY')}; font-size: 12px; font-weight: 600; }}
QComboBox:hover {{ background: {c('SURFACE_ALT')}; border-color: {c('BORDER_HOVER')}; color: {c('TEXT')}; }}
QComboBox:focus {{ background: {c('SURFACE')}; border: 1px solid {c('ACCENT')}; }}
QComboBox:on {{ background: {c('SURFACE')}; border: 1px solid {c('ACCENT')}; }}
QComboBox:disabled {{ color: {c('TEXT_MUTED')}; background: {c('SURFACE_ALT')}; border-color: {c('BORDER')}; }}
QComboBox::drop-down {{ border: none; width: 30px; }}
QComboBox::down-arrow {{ image: none; width: 0px; height: 0px; }}
QFrame#comboPopup {{ background: transparent; border: none; }}
QComboBox QAbstractItemView {{ background: {c('SURFACE')}; border: 1px solid {c('BORDER_INPUT')}; border-radius: 12px; padding: 3px; outline: 0; color: {c('TEXT_BODY')}; font-size: 12px; selection-background-color: {c('ACCENT_SOFT')}; selection-color: {c('ACCENT_HOVER')}; }}
QComboBox QAbstractItemView::item {{ min-height: 28px; padding: 0px; border: none; }}
QComboBox QAbstractItemView::item:selected {{ background: transparent; color: {c('ACCENT_HOVER')}; }}
QComboBox QAbstractItemView::item:hover {{ background: transparent; }}
QComboBox QAbstractItemView QScrollBar:vertical {{ background: transparent; width: 10px; margin: 8px 2px 8px 0px; }}
QComboBox QAbstractItemView QScrollBar::handle:vertical {{ background: {c('SCROLL_HANDLE')}; border-radius: 3px; min-height: 24px; }}
QComboBox QAbstractItemView QScrollBar::handle:vertical:hover {{ background: {c('TEXT_MUTED')}; }}

/* Progress bars */
QProgressBar {{ background: {c('PROGRESS_TRACK')}; border: none; border-radius: 4px; min-height: 8px; max-height: 8px; }}
QProgressBar::chunk {{ background: {c('ACCENT')}; border-radius: 4px; }}

/* Text areas */
QPlainTextEdit, QTextBrowser, QTextEdit {{ background: {c('SURFACE_EDITOR')}; border: 1px solid {c('BORDER')}; border-radius: 10px; padding: 10px 12px; color: {c('TEXT_BODY')}; font-size: 12px; selection-background-color: {c('ACCENT_SOFT_BORDER')}; selection-color: {c('ACCENT_HOVER')}; }}

/* Scrollbars */
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px 1px 2px 1px; }}
QScrollBar::handle:vertical {{ background: {c('SCROLL_HANDLE')}; border-radius: 4px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: {c('TEXT_MUTED')}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; background: none; border: none; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 1px 2px 1px 2px; }}
QScrollBar::handle:horizontal {{ background: {c('SCROLL_HANDLE')}; border-radius: 4px; min-width: 30px; }}
QScrollBar::handle:horizontal:hover {{ background: {c('TEXT_MUTED')}; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0px; background: none; border: none; }}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: transparent; }}
"""


# Backwards-compatible module-level name (light theme snapshot); use
# ``build_stylesheet()`` when switching themes.
STYLESHEET = build_stylesheet(THEME_LIGHT)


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


def apply_theme(app: QApplication, theme_name: str | None = None, *, notify: bool = False) -> str:
    """Apply the Fusion palette + stylesheet for the selected theme.

    ``theme_name=None`` re-applies the current theme.  Pass ``notify=True``
    (or use :func:`set_theme`) after widgets exist so custom-painted widgets
    and inline-styled panels refresh their colours.
    """
    global _current_theme
    resolved = normalize_theme(theme_name if theme_name is not None else _current_theme)
    changed = resolved != _current_theme
    _current_theme = resolved
    p = palette(resolved)

    app.setStyle("Fusion")
    qt_palette = QPalette()
    qt_palette.setColor(QPalette.ColorRole.Window, QColor(p["BG"]))
    qt_palette.setColor(QPalette.ColorRole.WindowText, QColor(p["TEXT"]))
    qt_palette.setColor(QPalette.ColorRole.Base, QColor(p["SURFACE"]))
    qt_palette.setColor(QPalette.ColorRole.AlternateBase, QColor(p["SURFACE_SUBTLE"]))
    qt_palette.setColor(QPalette.ColorRole.Text, QColor(p["TEXT"]))
    qt_palette.setColor(QPalette.ColorRole.Button, QColor(p["SURFACE"]))
    qt_palette.setColor(QPalette.ColorRole.ButtonText, QColor(p["TEXT_BODY"]))
    qt_palette.setColor(QPalette.ColorRole.BrightText, QColor(p["DANGER_FG"]))
    qt_palette.setColor(QPalette.ColorRole.Light, QColor(p["SURFACE"]))
    qt_palette.setColor(QPalette.ColorRole.Midlight, QColor(p["BORDER_SOFT"]))
    qt_palette.setColor(QPalette.ColorRole.Mid, QColor(p["BORDER"]))
    qt_palette.setColor(QPalette.ColorRole.Dark, QColor(p["BORDER_STRONG"]))
    qt_palette.setColor(QPalette.ColorRole.Shadow, QColor(p["TEXT_MUTED"]))
    qt_palette.setColor(QPalette.ColorRole.Highlight, QColor(p["SELECTION_BG"]))
    qt_palette.setColor(QPalette.ColorRole.HighlightedText, QColor(p["ACCENT_HOVER"]))
    qt_palette.setColor(QPalette.ColorRole.ToolTipBase, QColor(p["TOOLTIP_BG"]))
    qt_palette.setColor(QPalette.ColorRole.ToolTipText, QColor(p["TOOLTIP_FG"]))
    qt_palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(p["TEXT_MUTED"]))
    qt_palette.setColor(QPalette.ColorRole.Link, QColor(p["ACCENT"]))
    qt_palette.setColor(QPalette.ColorRole.LinkVisited, QColor(p["VIOLET"]))
    for role in (
        QPalette.ColorRole.WindowText, QPalette.ColorRole.Text,
        QPalette.ColorRole.ButtonText,
    ):
        qt_palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(p["TEXT_MUTED"]))
    qt_palette.setColor(
        QPalette.ColorGroup.Disabled, QPalette.ColorRole.Base, QColor(p["SURFACE_ALT"])
    )
    qt_palette.setColor(
        QPalette.ColorGroup.Disabled, QPalette.ColorRole.Button, QColor(p["SURFACE_ALT"])
    )
    app.setPalette(qt_palette)

    font = QFontDatabase.systemFont(QFontDatabase.GeneralFont)
    font.setPixelSize(13)
    app.setFont(font)
    app.setStyleSheet(
        build_stylesheet(resolved).replace("__CHECK_ICON__", check_icon_path())
    )
    if notify and changed:
        for callback in list(_theme_listeners):
            try:
                callback(resolved)
            except Exception:
                pass
    return resolved


def set_theme(app: QApplication, theme_name: object) -> str:
    """Switch theme at runtime and notify registered listeners."""
    return apply_theme(app, normalize_theme(theme_name), notify=True)


def refresh_widget_theme(root) -> None:
    """Call ``apply_app_theme`` on custom widgets below ``root`` and repaint."""
    if root is None:
        return
    from PySide6.QtWidgets import QWidget

    if isinstance(root, QWidget):
        widgets = [root, *root.findChildren(QWidget)]
    else:
        widgets = []
    for widget in widgets:
        callback = getattr(widget, "apply_app_theme", None)
        if callable(callback):
            try:
                callback()
            except Exception:
                pass
        widget.update()


def add_theme_listener(callback: Callable[[str], None]) -> None:
    if callback not in _theme_listeners:
        _theme_listeners.append(callback)


def remove_theme_listener(callback: Callable[[str], None]) -> None:
    try:
        _theme_listeners.remove(callback)
    except ValueError:
        pass


def bind_widget_theme(widget, callback: Callable[[object], None]) -> None:
    """Call ``callback(widget)`` on live theme switches while ``widget`` lives."""
    ref = weakref.ref(widget)

    def listener(_theme_name: str) -> None:
        target = ref()
        if target is None:
            remove_theme_listener(listener)
            return
        try:
            callback(target)
        except RuntimeError:
            pass

    add_theme_listener(listener)
