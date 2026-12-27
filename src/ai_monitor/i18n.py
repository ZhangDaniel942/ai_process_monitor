"""Runtime Chinese/English localisation for the Qt user interface.

The application source keeps Simplified Chinese as the source language.
:func:`translate` maps source strings (and dynamic templates with
placeholders) to English when English is selected.  Thin wrappers around the
Qt text setters remember the source text on each widget/item so switching
language re-translates the live UI without rebuilding windows or losing
state.

Default language is Simplified Chinese; switching is entirely local and the
preference is stored under ``ui/language``.
"""

from __future__ import annotations

import html as html_lib
import re
from typing import Callable

from PySide6.QtCore import QAbstractItemModel, QObject, Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QAbstractButton, QApplication, QCheckBox, QComboBox, QDialog, QFileDialog,
    QGroupBox, QLabel, QLineEdit, QMenu, QMessageBox, QPlainTextEdit,
    QPushButton, QRadioButton, QStatusBar, QTabWidget,
    QTableWidget, QTableWidgetItem, QTextEdit, QToolButton,
    QTreeWidget, QTreeWidgetItem, QWidget,
)

from .i18n_en import STATIC_EN, TEMPLATES_EN

LANGUAGE_KEY = "ui/language"
LANG_ZH = "zh"
LANG_EN = "en"
DEFAULT_LANGUAGE = LANG_ZH
LANGUAGES = ((LANG_ZH, "简体中文"), (LANG_EN, "English"))

RAW_ROLE = int(Qt.ItemDataRole.UserRole) + 80
RAW_ITEM_TIP_ROLE = RAW_ROLE + 1
TAB_RAW_ATTR = "_i18n_raw_tab_text"
TEXT_RAW_ATTR = "_i18n_raw_text"
TOOLTIP_RAW_ATTR = "_i18n_raw_tooltip"
PLACEHOLDER_RAW_ATTR = "_i18n_raw_placeholder"
WINDOW_TITLE_RAW_ATTR = "_i18n_raw_window_title"
HTML_RAW_ATTR = "_i18n_raw_html"
TREE_TEXTS_RAW_ATTR = "_i18n_raw_texts"
TREE_TIPS_RAW_ATTR = "_i18n_raw_tooltips"
HEADER_RAW_ATTR = "_i18n_raw_header_labels"
HEADER_DATA_RAW_ATTR = "_i18n_raw_header_data"
PLAIN_RAW_ATTR = "_i18n_raw_plain_text"
STATUS_RAW_ATTR = "_i18n_raw_status_message"

_TRANSLATABLE_HEADER_ROLES = (
    Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole,
)


def _enum_int(value) -> int:
    return int(getattr(value, "value", value))


_TRANSLATABLE_HEADER_ROLE_VALUES = {
    _enum_int(role) for role in _TRANSLATABLE_HEADER_ROLES
}

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_PLACEHOLDER_RE = re.compile(r"\{(\d+)\}")
_HTML_TAG_RE = re.compile(r"(<[^>]*>)")
_RAW_HTML_TAG_RE = re.compile(r"^\s*<(style|script)\b", re.IGNORECASE)
_RAW_HTML_CLOSE_RE = re.compile(r"^\s*</(style|script)\s*>", re.IGNORECASE)

_language = DEFAULT_LANGUAGE
_language_listeners: list[Callable[[str], None]] = []
_hooks_installed = False

# Populated lazily from i18n_en.TEMPLATES_EN (source, english) pairs.
_template_entries: list[tuple[re.Pattern[str], str, int]] | None = None
_translation_cache: dict[str, str] = {}


def has_cjk(text: object) -> bool:
    return isinstance(text, str) and bool(_CJK_RE.search(text))


def normalize_language(value: object) -> str:
    raw = str(value or "").strip().lower()
    if raw in {"en", "en-us", "en_us", "english"}:
        return LANG_EN
    return LANG_ZH


def current_language() -> str:
    return _language


def _compile_template(source: str) -> tuple[re.Pattern[str], str, int]:
    """Compile a ``{0}`` style source template into a full-match regex."""
    parts: list[str] = []
    pos = 0
    literal_chars = 0
    for match in _PLACEHOLDER_RE.finditer(source):
        literal = source[pos:match.start()]
        literal_chars += len(literal)
        parts.append(re.escape(literal))
        parts.append(r"(.+?)")
        pos = match.end()
    literal = source[pos:]
    literal_chars += len(literal)
    parts.append(re.escape(literal))
    pattern = re.compile("^" + "".join(parts) + "$", re.DOTALL)
    return pattern, source, literal_chars


def _templates() -> list[tuple[re.Pattern[str], str, int]]:
    global _template_entries
    if _template_entries is None:
        entries = []
        for item in TEMPLATES_EN:
            if not item:
                continue
            source, english = item[0], item[1]
            if not source or not english:
                continue
            pattern, _, weight = _compile_template(source)
            entries.append((pattern, english, weight))
        # Most specific (longest literal text) templates first.
        entries.sort(key=lambda entry: entry[2], reverse=True)
        _template_entries = entries
    return _template_entries


def _fill_template(english: str, values: tuple[str, ...]) -> str:
    """Fill a translated template without re-translating placeholder values.

    Placeholder values are routinely user data (paths, process names, repo IDs,
    filenames).  Calling :func:`translate` on them would let generic source
    templates rewrite user data, so values are inserted verbatim.  Callers
    translate application-owned labels explicitly before composing text.
    """
    out: list[str] = []
    pos = 0
    for match in _PLACEHOLDER_RE.finditer(english):
        out.append(english[pos:match.start()])
        idx = int(match.group(1))
        value = values[idx] if idx < len(values) else "{" + str(idx) + "}"
        out.append(str(value))
        pos = match.end()
    out.append(english[pos:])
    return "".join(out)


def _translate_plain(text: str) -> str:
    """Translate a plain (non-HTML) source string with catalogue lookup."""
    english = STATIC_EN.get(text)
    if english is not None:
        return english
    for pattern, english_template, _weight in _templates():
        match = pattern.match(text)
        if match is not None:
            return _fill_template(english_template, match.groups())
    return text


def _translate_html_chunk(chunk: str) -> str:
    """Translate the visible text of one HTML text node, preserving entities."""
    if not has_cjk(chunk):
        return chunk
    plain = html_lib.unescape(chunk)
    stripped = plain.strip()
    if not stripped:
        return chunk
    translated = _translate_plain(stripped)
    if translated == stripped:
        return chunk
    start = plain.find(stripped)
    prefix = plain[:start]
    suffix = plain[start + len(stripped):]
    return html_lib.escape(prefix + translated + suffix, quote=False)


def _translate_html(html_text: str) -> str:
    """Translate visible text nodes of a rich-text HTML string.

    Tags, attributes, styles and scripts are left untouched.  Whole-string
    lookups already ran before this helper is called.
    """
    parts = _HTML_TAG_RE.split(html_text)
    out: list[str] = []
    raw_depth = 0
    raw_name = ""
    for part in parts:
        if not part:
            continue
        if part.startswith("<") and part.endswith(">"):
            if _RAW_HTML_TAG_RE.match(part):
                raw_depth += 1
                raw_name = _RAW_HTML_TAG_RE.match(part).group(1).lower()
            elif raw_depth and _RAW_HTML_CLOSE_RE.match(part):
                close_name = _RAW_HTML_CLOSE_RE.match(part).group(1).lower()
                if close_name == raw_name:
                    raw_depth = max(0, raw_depth - 1)
            out.append(part)
            continue
        if raw_depth:
            out.append(part)
        else:
            out.append(_translate_html_chunk(part))
    return "".join(out)


def translate(text):
    """Translate UI source text to the current language (identity for non-str).

    Rich-text/HTML strings are translated node-by-node so templates such as
    ``{0} · {1}`` cannot match across tag boundaries.  A whole-string static
    entry still wins when the catalogue stores a complete HTML snippet.
    """
    if not isinstance(text, str) or not text or _language == LANG_ZH:
        return text
    if text in _translation_cache:
        return _translation_cache[text]
    if "<" in text and ">" in text and _HTML_TAG_RE.search(text):
        result = STATIC_EN.get(text)
        if result is None:
            result = _translate_html(text)
    else:
        result = _translate_plain(text)
    _translation_cache[text] = result
    return result


# Alias used by modules that prefer a short name.
tr = translate


def is_english() -> bool:
    return _language == LANG_EN


# Code-level composition helpers.  These only choose language-specific
# punctuation/separators; they never translate the values they receive, so
# user data (paths, names, IDs, filenames) is kept verbatim.
def list_separator() -> str:
    return ", " if _language == LANG_EN else "、"


def clause_separator() -> str:
    return "; " if _language == LANG_EN else "；"


def colon_separator() -> str:
    return ": " if _language == LANG_EN else "："


def join_list(items) -> str:
    return list_separator().join(str(item) for item in items)


def join_clauses(items) -> str:
    return clause_separator().join(str(item) for item in items)


def key_value(key, value) -> str:
    return f"{key}{colon_separator()}{value}"


def parenthetical(text, note) -> str:
    if _language == LANG_EN:
        return f"{text} ({note})"
    return f"{text}（{note}）"


def with_question(text) -> str:
    return f"{text}{'?' if _language == LANG_EN else '？'}"


def key_question(label, value) -> str:
    return with_question(key_value(label, value))


def add_language_listener(callback: Callable[[str], None]) -> None:
    if callback not in _language_listeners:
        _language_listeners.append(callback)


def remove_language_listener(callback: Callable[[str], None]) -> None:
    try:
        _language_listeners.remove(callback)
    except ValueError:
        pass


def _notify_language_listeners() -> None:
    for callback in list(_language_listeners):
        try:
            callback(_language)
        except Exception:
            pass


# --------------------------------------------------------------- Qt hooks
_ORIG: dict[str, Callable] = {}


def _save_orig(name: str, func: Callable) -> Callable:
    _ORIG.setdefault(name, func)
    return _ORIG[name]


def _raw_attr(obj, attr: str):
    try:
        return getattr(obj, attr)
    except Exception:
        return None


def _set_raw_attr(obj, attr: str, value) -> None:
    try:
        setattr(obj, attr, value)
    except Exception:
        pass


def _decorate(value):
    if not isinstance(value, str) or "#" not in value:
        return value
    try:
        from . import theme
        return theme.themed_html(value)
    except Exception:
        return value


def _translate_text(raw) -> str:
    return _decorate(translate(raw)) if isinstance(raw, str) else raw


def _display_text(raw) -> str:
    return _decorate(translate(raw)) if isinstance(raw, str) else raw


def install_qt_hooks() -> None:
    """Patch Qt text setters once so source text is translated transparently."""
    global _hooks_installed
    if _hooks_installed:
        return
    _hooks_installed = True

    # ---- constructors (Qt constructors bypass the Python text setters)
    orig_label_init = _save_orig("QLabel.__init__", QLabel.__init__)

    def label_init(self, *args, **kwargs):
        args = list(args)
        raw = None
        if args and isinstance(args[0], str):
            raw = args[0]
            args[0] = _display_text(raw)
        elif isinstance(kwargs.get("text"), str):
            raw = kwargs["text"]
            kwargs["text"] = _display_text(raw)
        result = orig_label_init(self, *args, **kwargs)
        if raw is not None:
            _set_raw_attr(self, TEXT_RAW_ATTR, raw)
        return result

    QLabel.__init__ = label_init

    def _patch_button_constructor(cls) -> None:
        original = _save_orig(cls.__name__ + ".__init__", cls.__init__)

        def init(self, *args, **kwargs):
            args = list(args)
            raw = None
            if args and isinstance(args[0], str):
                raw = args[0]
                args[0] = _display_text(raw)
            result = original(self, *args, **kwargs)
            if raw is not None:
                _set_raw_attr(self, TEXT_RAW_ATTR, raw)
            return result

        cls.__init__ = init

    for _button_cls in (QPushButton, QToolButton, QCheckBox, QRadioButton):
        _patch_button_constructor(_button_cls)

    orig_groupbox_init = _save_orig("QGroupBox.__init__", QGroupBox.__init__)

    def groupbox_init(self, *args, **kwargs):
        args = list(args)
        raw = None
        if args and isinstance(args[0], str):
            raw = args[0]
            args[0] = _display_text(raw)
        result = orig_groupbox_init(self, *args, **kwargs)
        if raw is not None:
            _set_raw_attr(self, TEXT_RAW_ATTR, raw)
        return result

    QGroupBox.__init__ = groupbox_init

    orig_action_init = _save_orig("QAction.__init__", QAction.__init__)

    def action_init(self, *args, **kwargs):
        args = list(args)
        raw = None
        text_index = None
        if args and isinstance(args[0], str):
            text_index = 0
        elif (
            len(args) >= 2
            and isinstance(args[1], str)
            and not isinstance(args[0], (str, int))
        ):
            text_index = 1
        if text_index is not None:
            raw = args[text_index]
            args[text_index] = _display_text(raw)
        result = orig_action_init(self, *args, **kwargs)
        if raw is not None:
            _set_raw_attr(self, TEXT_RAW_ATTR, raw)
        return result

    QAction.__init__ = action_init

    orig_menu_init = _save_orig("QMenu.__init__", QMenu.__init__)

    def menu_init(self, *args, **kwargs):
        args = list(args)
        raw = None
        if args and isinstance(args[0], str):
            raw = args[0]
            args[0] = _display_text(raw)
        result = orig_menu_init(self, *args, **kwargs)
        if raw is not None:
            _set_raw_attr(self, TEXT_RAW_ATTR, raw)
        return result

    QMenu.__init__ = menu_init

    # ---- status bar transient messages
    orig_show_message = _save_orig("QStatusBar.showMessage", QStatusBar.showMessage)

    def statusbar_show_message(self, message, timeout=0):
        _set_raw_attr(self, STATUS_RAW_ATTR, message)
        return orig_show_message(self, _translate_text(message), timeout)

    QStatusBar.showMessage = statusbar_show_message

    # ---- labels and buttons
    orig_label_set = _save_orig("QLabel.setText", QLabel.setText)

    def label_set_text(self, text):
        _set_raw_attr(self, TEXT_RAW_ATTR, text)
        return orig_label_set(self, _translate_text(text))

    QLabel.setText = label_set_text

    orig_button_set = _save_orig("QAbstractButton.setText", QAbstractButton.setText)

    def button_set_text(self, text):
        _set_raw_attr(self, TEXT_RAW_ATTR, text)
        return orig_button_set(self, _translate_text(text))

    QAbstractButton.setText = button_set_text

    # ---- line edits: placeholders always, display text for read-only fields
    orig_placeholder = _save_orig("QLineEdit.setPlaceholderText", QLineEdit.setPlaceholderText)

    def line_set_placeholder(self, text):
        _set_raw_attr(self, PLACEHOLDER_RAW_ATTR, text)
        return orig_placeholder(self, _translate_text(text))

    QLineEdit.setPlaceholderText = line_set_placeholder

    orig_plain_placeholder = _save_orig(
        "QPlainTextEdit.setPlaceholderText", QPlainTextEdit.setPlaceholderText
    )

    def plain_set_placeholder(self, text):
        _set_raw_attr(self, PLACEHOLDER_RAW_ATTR, text)
        return orig_plain_placeholder(self, _translate_text(text))

    QPlainTextEdit.setPlaceholderText = plain_set_placeholder

    # Plain text editors hold user data (commands, config contents).  Never
    # translate their contents; setting them directly also invalidates any
    # earlier application-owned placeholder source so a later language switch
    # cannot overwrite user edits.
    orig_plain_set_text = _save_orig(
        "QPlainTextEdit.setPlainText", QPlainTextEdit.setPlainText
    )

    def plain_set_plain_text(self, text):
        _set_raw_attr(self, PLAIN_RAW_ATTR, None)
        return orig_plain_set_text(self, text)

    QPlainTextEdit.setPlainText = plain_set_plain_text

    orig_textedit_placeholder = _save_orig(
        "QTextEdit.setPlaceholderText", QTextEdit.setPlaceholderText
    )

    def textedit_set_placeholder(self, text):
        _set_raw_attr(self, PLACEHOLDER_RAW_ATTR, text)
        return orig_textedit_placeholder(self, _translate_text(text))

    QTextEdit.setPlaceholderText = textedit_set_placeholder

    orig_line_set = _save_orig("QLineEdit.setText", QLineEdit.setText)

    def line_set_text(self, text):
        if self.isReadOnly():
            _set_raw_attr(self, TEXT_RAW_ATTR, text)
            return orig_line_set(self, _translate_text(text))
        return orig_line_set(self, text)

    QLineEdit.setText = line_set_text

    # ---- tooltips and window titles (base QWidget covers all widgets)
    orig_tooltip = _save_orig("QWidget.setToolTip", QWidget.setToolTip)

    def widget_set_tooltip(self, text):
        _set_raw_attr(self, TOOLTIP_RAW_ATTR, text)
        return orig_tooltip(self, _translate_text(text))

    QWidget.setToolTip = widget_set_tooltip

    orig_window_title = _save_orig("QWidget.setWindowTitle", QWidget.setWindowTitle)

    def widget_set_window_title(self, text):
        _set_raw_attr(self, WINDOW_TITLE_RAW_ATTR, text)
        return orig_window_title(self, _translate_text(text))

    QWidget.setWindowTitle = widget_set_window_title

    # ---- QAction
    orig_action_text = _save_orig("QAction.setText", QAction.setText)

    def action_set_text(self, text):
        _set_raw_attr(self, TEXT_RAW_ATTR, text)
        return orig_action_text(self, _translate_text(text))

    QAction.setText = action_set_text

    orig_action_tooltip = _save_orig("QAction.setToolTip", QAction.setToolTip)

    def action_set_tooltip(self, text):
        _set_raw_attr(self, TOOLTIP_RAW_ATTR, text)
        return orig_action_tooltip(self, _translate_text(text))

    QAction.setToolTip = action_set_tooltip

    # ---- QMenu
    orig_add_action = _save_orig("QMenu.addAction", QMenu.addAction)

    def menu_add_action(self, *args):
        args = list(args)
        raw = None
        if args and isinstance(args[0], str):
            raw = args[0]
            args[0] = _display_text(raw)
        elif len(args) >= 2 and isinstance(args[1], str) and not isinstance(args[0], str):
            raw = args[1]
            args[1] = _display_text(raw)
        action = orig_add_action(self, *args)
        if action is not None and raw is not None:
            _set_raw_attr(action, TEXT_RAW_ATTR, raw)
            # Some overloads ignored our translated argument (C++ parsed the
            # original slot text); normalise through the stored source.
            if action.text() != _display_text(raw):
                orig_action_text(action, _display_text(raw))
        return action

    QMenu.addAction = menu_add_action

    orig_add_menu = _save_orig("QMenu.addMenu", QMenu.addMenu)

    def menu_add_menu(self, *args):
        args = list(args)
        raw = None
        if args and isinstance(args[0], str):
            raw = args[0]
            args[0] = _display_text(raw)
        menu = orig_add_menu(self, *args)
        if menu is not None and raw is not None:
            _set_raw_attr(menu, TEXT_RAW_ATTR, raw)
            if menu.title() != _display_text(raw):
                orig_menu_set_title(menu, _display_text(raw))
        return menu

    QMenu.addMenu = menu_add_menu

    orig_menu_set_title = _save_orig("QMenu.setTitle", QMenu.setTitle)

    def menu_set_title(self, text):
        _set_raw_attr(self, TEXT_RAW_ATTR, text)
        return orig_menu_set_title(self, _translate_text(text))

    QMenu.setTitle = menu_set_title

    # ---- QTabWidget
    orig_add_tab = _save_orig("QTabWidget.addTab", QTabWidget.addTab)

    def tab_add_tab(self, widget, label, *rest):
        _set_raw_attr(widget, TAB_RAW_ATTR, label)
        return orig_add_tab(self, widget, _translate_text(label), *rest)

    QTabWidget.addTab = tab_add_tab

    orig_insert_tab = _save_orig("QTabWidget.insertTab", QTabWidget.insertTab)

    def tab_insert_tab(self, index, widget, label, *rest):
        _set_raw_attr(widget, TAB_RAW_ATTR, label)
        return orig_insert_tab(self, index, widget, _translate_text(label), *rest)

    QTabWidget.insertTab = tab_insert_tab

    orig_set_tab_text = _save_orig("QTabWidget.setTabText", QTabWidget.setTabText)

    def tab_set_text(self, index, label):
        page = self.widget(index)
        if page is not None:
            _set_raw_attr(page, TAB_RAW_ATTR, label)
        return orig_set_tab_text(self, index, _translate_text(label))

    QTabWidget.setTabText = tab_set_text

    # ---- QComboBox
    orig_combo_add = _save_orig("QComboBox.addItem", QComboBox.addItem)

    def combo_add_item(self, *args):
        args = list(args)
        text_index = 0 if (args and isinstance(args[0], str)) else 1
        raw = None
        if len(args) > text_index and isinstance(args[text_index], str):
            raw = args[text_index]
            args[text_index] = _display_text(raw)
        result = orig_combo_add(self, *args)
        if raw is not None:
            index = self.count() - 1
            self.setItemData(index, raw, RAW_ROLE)
        return result

    QComboBox.addItem = combo_add_item

    orig_combo_add_items = _save_orig("QComboBox.addItems", QComboBox.addItems)

    def combo_add_items(self, texts):
        result = None
        for text in texts:
            result = self.addItem(text)
        return result

    QComboBox.addItems = combo_add_items

    orig_combo_insert = _save_orig("QComboBox.insertItem", QComboBox.insertItem)

    def combo_insert_item(self, index, *args):
        args = list(args)
        text_index = 0 if (args and isinstance(args[0], str)) else 1
        raw = None
        if len(args) > text_index and isinstance(args[text_index], str):
            raw = args[text_index]
            args[text_index] = _display_text(raw)
        result = orig_combo_insert(self, index, *args)
        if raw is not None:
            self.setItemData(index, raw, RAW_ROLE)
        return result

    QComboBox.insertItem = combo_insert_item

    orig_combo_set_item_text = _save_orig("QComboBox.setItemText", QComboBox.setItemText)

    def combo_set_item_text(self, index, text):
        self.setItemData(index, text, RAW_ROLE)
        return orig_combo_set_item_text(self, index, _translate_text(text))

    QComboBox.setItemText = combo_set_item_text

    orig_combo_set_item_data = _save_orig("QComboBox.setItemData", QComboBox.setItemData)

    def combo_set_item_data(self, index, value, role=Qt.ItemDataRole.UserRole):
        if (
            isinstance(value, str)
            and _enum_int(role) == _enum_int(Qt.ItemDataRole.ToolTipRole)
        ):
            orig_combo_set_item_data(self, index, value, RAW_ITEM_TIP_ROLE)
            value = _display_text(value)
        return orig_combo_set_item_data(self, index, value, role)

    QComboBox.setItemData = combo_set_item_data

    # ---- table/tree header labels
    orig_table_headers = _save_orig(
        "QTableWidget.setHorizontalHeaderLabels", QTableWidget.setHorizontalHeaderLabels
    )

    def table_set_headers(self, labels):
        raw_labels = list(labels)
        _set_raw_attr(self, HEADER_RAW_ATTR, raw_labels)
        return orig_table_headers(self, [_display_text(label) for label in raw_labels])

    QTableWidget.setHorizontalHeaderLabels = table_set_headers

    orig_tree_headers = _save_orig(
        "QTreeWidget.setHeaderLabels", QTreeWidget.setHeaderLabels
    )

    def tree_set_headers(self, labels):
        raw_labels = list(labels)
        _set_raw_attr(self, HEADER_RAW_ATTR, raw_labels)
        return orig_tree_headers(self, [_display_text(label) for label in raw_labels])

    QTreeWidget.setHeaderLabels = tree_set_headers

    # ---- model header sections (display labels & tooltips on QTreeWidget/QTableWidget models)
    orig_model_set_header_data = _save_orig(
        "QAbstractItemModel.setHeaderData", QAbstractItemModel.setHeaderData
    )

    def model_set_header_data(self, section, orientation, value,
                              role=Qt.ItemDataRole.EditRole):
        if (
            isinstance(value, str)
            and _enum_int(role) in _TRANSLATABLE_HEADER_ROLE_VALUES
        ):
            raws = _raw_attr(self, HEADER_DATA_RAW_ATTR)
            if not isinstance(raws, dict):
                raws = {}
            key = (int(section), _enum_int(orientation), _enum_int(role))
            raws[key] = value
            _set_raw_attr(self, HEADER_DATA_RAW_ATTR, raws)
            value = _display_text(value)
        return orig_model_set_header_data(self, section, orientation, value, role)

    QAbstractItemModel.setHeaderData = model_set_header_data

    # ---- QTableWidgetItem
    orig_item_init = _save_orig("QTableWidgetItem.__init__", QTableWidgetItem.__init__)

    def table_item_init(self, *args, **kwargs):
        args = list(args)
        raw = None
        if args and isinstance(args[0], str):
            raw = args[0]
            args[0] = _display_text(raw)
        result = orig_item_init(self, *args, **kwargs)
        if raw is not None:
            _set_raw_attr(self, TEXT_RAW_ATTR, raw)
        return result

    QTableWidgetItem.__init__ = table_item_init

    orig_item_set_text = _save_orig("QTableWidgetItem.setText", QTableWidgetItem.setText)

    def table_item_set_text(self, text):
        _set_raw_attr(self, TEXT_RAW_ATTR, text)
        return orig_item_set_text(self, _translate_text(text))

    QTableWidgetItem.setText = table_item_set_text

    orig_item_set_tooltip = _save_orig(
        "QTableWidgetItem.setToolTip", QTableWidgetItem.setToolTip
    )

    def table_item_set_tooltip(self, text):
        _set_raw_attr(self, TOOLTIP_RAW_ATTR, text)
        return orig_item_set_tooltip(self, _translate_text(text))

    QTableWidgetItem.setToolTip = table_item_set_tooltip

    # ---- QTreeWidgetItem
    orig_tree_item_init = _save_orig("QTreeWidgetItem.__init__", QTreeWidgetItem.__init__)

    def _translate_tree_strings(strings):
        raw = list(strings)
        return [_display_text(text) for text in raw], raw

    def tree_item_init(self, *args, **kwargs):
        args = list(args)
        raw_strings = None
        for idx, arg in enumerate(args):
            if isinstance(arg, (list, tuple)) and all(isinstance(x, str) for x in arg):
                translated, raw_strings = _translate_tree_strings(arg)
                args[idx] = translated
                break
        result = orig_tree_item_init(self, *args, **kwargs)
        if raw_strings is not None:
            _set_raw_attr(self, TREE_TEXTS_RAW_ATTR, raw_strings)
        return result

    QTreeWidgetItem.__init__ = tree_item_init

    orig_tree_item_set_text = _save_orig("QTreeWidgetItem.setText", QTreeWidgetItem.setText)

    def tree_item_set_text(self, column, text):
        raws = _raw_attr(self, TREE_TEXTS_RAW_ATTR)
        if not isinstance(raws, dict):
            raws = {}
        raws[int(column)] = text
        _set_raw_attr(self, TREE_TEXTS_RAW_ATTR, raws)
        return orig_tree_item_set_text(self, column, _translate_text(text))

    QTreeWidgetItem.setText = tree_item_set_text

    orig_tree_item_set_tooltip = _save_orig(
        "QTreeWidgetItem.setToolTip", QTreeWidgetItem.setToolTip
    )

    def tree_item_set_tooltip(self, column, text):
        tips = _raw_attr(self, TREE_TIPS_RAW_ATTR)
        if not isinstance(tips, dict):
            tips = {}
        tips[int(column)] = text
        _set_raw_attr(self, TREE_TIPS_RAW_ATTR, tips)
        return orig_tree_item_set_tooltip(self, column, _translate_text(text))

    QTreeWidgetItem.setToolTip = tree_item_set_tooltip

    # ---- rich text views (QTextBrowser / QTextEdit)
    orig_set_html = _save_orig("QTextEdit.setHtml", QTextEdit.setHtml)

    def text_edit_set_html(self, html_text):
        _set_raw_attr(self, HTML_RAW_ATTR, html_text)
        return orig_set_html(self, _translate_text(html_text))

    QTextEdit.setHtml = text_edit_set_html

    # ---- dialogs: constructor text has not passed through a setter yet
    orig_dialog_exec = _save_orig("QDialog.exec", QDialog.exec)

    def dialog_exec(self):
        retranslate_widget_tree(self)
        return orig_dialog_exec(self)

    QDialog.exec = dialog_exec

    orig_dialog_show = _save_orig("QDialog.show", QDialog.show)

    def dialog_show(self):
        retranslate_widget_tree(self)
        return orig_dialog_show(self)

    QDialog.show = dialog_show

    # ---- QMessageBox convenience constructors translate their text args
    def _wrap_static_message(name: str) -> None:
        original = _save_orig("QMessageBox." + name, getattr(QMessageBox, name))

        def wrapper(parent, title, text, *args, **kwargs):
            return original(parent, _display_text(title), _display_text(text), *args, **kwargs)

        setattr(QMessageBox, name, wrapper)

    for _name in ("information", "warning", "question", "critical", "about"):
        _wrap_static_message(_name)

    orig_mb_set_text = _save_orig("QMessageBox.setText", QMessageBox.setText)

    def mb_set_text(self, text):
        _set_raw_attr(self, TEXT_RAW_ATTR, text)
        return orig_mb_set_text(self, _translate_text(text))

    QMessageBox.setText = mb_set_text

    orig_mb_set_info = _save_orig(
        "QMessageBox.setInformativeText", QMessageBox.setInformativeText
    )

    def mb_set_info(self, text):
        _set_raw_attr(self, TEXT_RAW_ATTR + "_info", text)
        return orig_mb_set_info(self, _translate_text(text))

    QMessageBox.setInformativeText = mb_set_info

    orig_mb_set_detail = _save_orig(
        "QMessageBox.setDetailedText", QMessageBox.setDetailedText
    )

    def mb_set_detail(self, text):
        _set_raw_attr(self, TEXT_RAW_ATTR + "_detail", text)
        return orig_mb_set_detail(self, _translate_text(text))

    QMessageBox.setDetailedText = mb_set_detail

    orig_mb_set_button = _save_orig("QMessageBox.setButtonText", QMessageBox.setButtonText)

    def mb_set_button(self, *args):
        args = list(args)
        if args and isinstance(args[-1], str):
            args[-1] = _display_text(args[-1])
        return orig_mb_set_button(self, *args)

    QMessageBox.setButtonText = mb_set_button

    # ---- QFileDialog static helpers
    for _name in ("getExistingDirectory", "getOpenFileName", "getSaveFileName",
                  "getOpenFileNames"):
        if hasattr(type(QApplication), _name):
            continue
        from PySide6.QtWidgets import QFileDialog

        original = _save_orig("QFileDialog." + _name, getattr(QFileDialog, _name))

        def _make_wrapper(orig, arg_index):
            def wrapper(parent, *args, **kwargs):
                args = list(args)
                if len(args) > arg_index and isinstance(args[arg_index], str):
                    args[arg_index] = _display_text(args[arg_index])
                return orig(parent, *args, **kwargs)
            return wrapper

        setattr(QFileDialog, _name, _make_wrapper(original, 0))

    # CDialog/QFileDialog uses native dialogs; nothing else to do here.


# --------------------------------------------------------- re-translation
def retranslate_item(item) -> None:
    """Re-apply translation to a QTableWidgetItem/QTreeWidgetItem tree node."""
    if isinstance(item, QTableWidgetItem):
        raw = _raw_attr(item, TEXT_RAW_ATTR)
        current = item.text()
        if raw is None and has_cjk(current):
            raw = current
            _set_raw_attr(item, TEXT_RAW_ATTR, raw)
        if raw is not None:
            _ORIG["QTableWidgetItem.setText"](item, _display_text(raw))
        tip_raw = _raw_attr(item, TOOLTIP_RAW_ATTR)
        if tip_raw is None and has_cjk(item.toolTip()):
            tip_raw = item.toolTip()
            _set_raw_attr(item, TOOLTIP_RAW_ATTR, tip_raw)
        if tip_raw is not None:
            _ORIG["QTableWidgetItem.setToolTip"](item, _display_text(tip_raw))
        return

    if isinstance(item, QTreeWidgetItem):
        raws = _raw_attr(item, TREE_TEXTS_RAW_ATTR)
        if not isinstance(raws, dict):
            raws = {}
        changed = False
        column_count = item.columnCount()
        for column in range(column_count):
            text = item.text(column)
            raw = raws.get(column)
            if raw is None and has_cjk(text):
                raw = text
                raws[column] = raw
                changed = True
            if raw is not None:
                _ORIG["QTreeWidgetItem.setText"](item, column, _display_text(raw))
        if changed:
            _set_raw_attr(item, TREE_TEXTS_RAW_ATTR, raws)
        tips = _raw_attr(item, TREE_TIPS_RAW_ATTR)
        if not isinstance(tips, dict):
            tips = {}
        changed = False
        for column in range(column_count):
            tip = item.toolTip(column)
            raw_tip = tips.get(column)
            if raw_tip is None and has_cjk(tip):
                raw_tip = tip
                tips[column] = raw_tip
                changed = True
            if raw_tip is not None:
                _ORIG["QTreeWidgetItem.setToolTip"](item, column, _display_text(raw_tip))
        if changed:
            _set_raw_attr(item, TREE_TIPS_RAW_ATTR, tips)
        for index in range(item.childCount()):
            retranslate_item(item.child(index))
        return


def _retranslate_action(action: QAction) -> None:
    raw = _raw_attr(action, TEXT_RAW_ATTR)
    current = action.text()
    if raw is None and has_cjk(current):
        raw = current
        _set_raw_attr(action, TEXT_RAW_ATTR, raw)
    if raw is not None:
        _ORIG["QAction.setText"](action, _display_text(raw))
    tip_raw = _raw_attr(action, TOOLTIP_RAW_ATTR)
    current_tip = action.toolTip()
    if tip_raw is None and has_cjk(current_tip):
        tip_raw = current_tip
        _set_raw_attr(action, TOOLTIP_RAW_ATTR, tip_raw)
    if tip_raw is not None:
        _ORIG["QAction.setToolTip"](action, _display_text(tip_raw))


def _retranslate_model_headers(model) -> None:
    """Re-apply stored source text to model header sections (labels/tooltips)."""
    if model is None:
        return
    raws = _raw_attr(model, HEADER_DATA_RAW_ATTR)
    if not isinstance(raws, dict):
        raws = {}
    changed = False
    try:
        columns = model.columnCount()
        rows = model.rowCount()
    except Exception:
        return
    for orientation, count in (
        (Qt.Orientation.Horizontal, columns),
        (Qt.Orientation.Vertical, rows),
    ):
        for section in range(count):
            for role in _TRANSLATABLE_HEADER_ROLES:
                key = (int(section), _enum_int(orientation), _enum_int(role))
                raw = raws.get(key)
                try:
                    current = model.headerData(section, orientation, role)
                except Exception:
                    continue
                if raw is None and isinstance(current, str) and has_cjk(current):
                    raw = current
                    raws[key] = raw
                    changed = True
                if raw is not None:
                    target = _display_text(raw)
                    if current != target:
                        _ORIG["QAbstractItemModel.setHeaderData"](
                            model, section, orientation, target, role
                        )
    if changed:
        _set_raw_attr(model, HEADER_DATA_RAW_ATTR, raws)


def _retranslate_combo(combo: QComboBox) -> None:
    count = combo.count()
    changed_any = False
    for index in range(count):
        raw = combo.itemData(index, RAW_ROLE)
        current = combo.itemText(index)
        if raw is None and has_cjk(current):
            raw = current
            try:
                combo.setItemData(index, raw, RAW_ROLE)
            except Exception:
                pass
        if raw is not None:
            target = _display_text(str(raw))
            if current != target:
                _ORIG["QComboBox.setItemText"](combo, index, target)
                changed_any = True
    # Item tooltips (stored under a private role so inserts/removals keep them
    # aligned with their items).
    for index in range(count):
        tip_raw = combo.itemData(index, RAW_ITEM_TIP_ROLE)
        if tip_raw is None:
            continue
        current_tip = combo.itemData(index, Qt.ItemDataRole.ToolTipRole)
        if current_tip == tip_raw and has_cjk(current_tip):
            tip_raw = current_tip
            try:
                combo.setItemData(index, tip_raw, RAW_ITEM_TIP_ROLE)
            except Exception:
                pass
        target_tip = _display_text(str(tip_raw))
        if current_tip != target_tip:
            _ORIG["QComboBox.setItemData"](
                combo, index, target_tip, Qt.ItemDataRole.ToolTipRole
            )
            changed_any = True
    if changed_any:
        combo.update()


def set_plain_text_source(widget, source: str) -> None:
    """Display a translated (non-user-data) plain text and remember its source."""
    _ORIG["QPlainTextEdit.setPlainText"](widget, _translate_text(source))
    _set_raw_attr(widget, PLAIN_RAW_ATTR, source)


def set_html_raw(widget, html_text: str) -> None:
    """Display pre-rendered rich HTML verbatim.

    Unlike :meth:`QTextEdit.setHtml`, this never translates text nodes, so
    embedded user data (for example config diff lines) stays untouched.  The
    caller is responsible for translating any UI labels it puts into the HTML.
    """
    _set_raw_attr(widget, HTML_RAW_ATTR, None)
    _ORIG["QTextEdit.setHtml"](widget, html_text)


def _retranslate_widget(widget: QWidget) -> None:
    """Re-translate one widget with its signals blocked (no side effects)."""
    was_blocked = widget.blockSignals(True)
    try:
        _retranslate_widget_inner(widget)
    finally:
        widget.blockSignals(was_blocked)


def _retranslate_widget_inner(widget: QWidget) -> None:
    # QLabel
    if isinstance(widget, QLabel):
        raw = _raw_attr(widget, TEXT_RAW_ATTR)
        current = widget.text()
        if raw is None and has_cjk(current):
            raw = current
            _set_raw_attr(widget, TEXT_RAW_ATTR, raw)
        if raw is not None:
            target = _display_text(raw)
            if current != target:
                _ORIG["QLabel.setText"](widget, target)
    # QAbstractButton (covers QPushButton, ToggleSwitch, QCheckBox...)
    if isinstance(widget, QAbstractButton):
        raw = _raw_attr(widget, TEXT_RAW_ATTR)
        current = widget.text()
        if raw is None and has_cjk(current):
            raw = current
            _set_raw_attr(widget, TEXT_RAW_ATTR, raw)
        if raw is not None:
            target = _display_text(raw)
            if current != target:
                _ORIG["QAbstractButton.setText"](widget, target)
    # QLineEdit
    if isinstance(widget, QLineEdit):
        if widget.isReadOnly():
            raw = _raw_attr(widget, TEXT_RAW_ATTR)
            current = widget.text()
            if raw is None and has_cjk(current):
                raw = current
                _set_raw_attr(widget, TEXT_RAW_ATTR, raw)
            if raw is not None:
                target = _display_text(raw)
                if current != target:
                    _ORIG["QLineEdit.setText"](widget, target)
        ph_raw = _raw_attr(widget, PLACEHOLDER_RAW_ATTR)
        current_ph = widget.placeholderText()
        if ph_raw is None and has_cjk(current_ph):
            ph_raw = current_ph
            _set_raw_attr(widget, PLACEHOLDER_RAW_ATTR, ph_raw)
        if ph_raw is not None:
            target = _display_text(ph_raw)
            if current_ph != target:
                _ORIG["QLineEdit.setPlaceholderText"](widget, target)
    elif isinstance(widget, QPlainTextEdit):
        plain_raw = _raw_attr(widget, PLAIN_RAW_ATTR)
        if plain_raw is not None:
            target = _display_text(plain_raw)
            if widget.toPlainText() != target:
                _ORIG["QPlainTextEdit.setPlainText"](widget, target)
        ph_raw = _raw_attr(widget, PLACEHOLDER_RAW_ATTR)
        current_ph = widget.placeholderText()
        if ph_raw is None and has_cjk(current_ph):
            ph_raw = current_ph
            _set_raw_attr(widget, PLACEHOLDER_RAW_ATTR, ph_raw)
        if ph_raw is not None:
            target = _display_text(ph_raw)
            if current_ph != target:
                _ORIG["QPlainTextEdit.setPlaceholderText"](widget, target)
    elif isinstance(widget, QTextEdit):
        html_raw = _raw_attr(widget, HTML_RAW_ATTR)
        if html_raw is not None:
            target = _display_text(html_raw)
            _ORIG["QTextEdit.setHtml"](widget, _display_text(html_raw))
        ph_raw = _raw_attr(widget, PLACEHOLDER_RAW_ATTR)
        current_ph = widget.placeholderText()
        if ph_raw is None and has_cjk(current_ph):
            ph_raw = current_ph
            _set_raw_attr(widget, PLACEHOLDER_RAW_ATTR, ph_raw)
        if ph_raw is not None:
            target = _display_text(ph_raw)
            if current_ph != target:
                _ORIG["QTextEdit.setPlaceholderText"](widget, target)

    # Tooltips
    tooltip_raw = _raw_attr(widget, TOOLTIP_RAW_ATTR)
    current_tip = widget.toolTip()
    if tooltip_raw is None and has_cjk(current_tip):
        tooltip_raw = current_tip
        _set_raw_attr(widget, TOOLTIP_RAW_ATTR, tooltip_raw)
    if tooltip_raw is not None:
        target = _display_text(tooltip_raw)
        if current_tip != target:
            _ORIG["QWidget.setToolTip"](widget, target)

    # Window titles
    title_raw = _raw_attr(widget, WINDOW_TITLE_RAW_ATTR)
    current_title = widget.windowTitle()
    if title_raw is None and has_cjk(current_title):
        title_raw = current_title
        _set_raw_attr(widget, WINDOW_TITLE_RAW_ATTR, title_raw)
    if title_raw is not None:
        target = _display_text(title_raw)
        if current_title != target:
            _ORIG["QWidget.setWindowTitle"](widget, target)

    # QComboBox
    if isinstance(widget, QComboBox):
        _retranslate_combo(widget)

    # QTabWidget
    if isinstance(widget, QTabWidget):
        for index in range(widget.count()):
            page = widget.widget(index)
            if page is None:
                continue
            raw = _raw_attr(page, TAB_RAW_ATTR)
            current = widget.tabText(index)
            if raw is None and has_cjk(current):
                raw = current
                _set_raw_attr(page, TAB_RAW_ATTR, raw)
            if raw is not None:
                target = _display_text(raw)
                if current != target:
                    _ORIG["QTabWidget.setTabText"](widget, index, target)

    # QTableWidget
    if isinstance(widget, QTableWidget):
        _retranslate_model_headers(widget.model())
        raw_labels = _raw_attr(widget, HEADER_RAW_ATTR)
        if not isinstance(raw_labels, list):
            raw_labels = []
            for column in range(widget.columnCount()):
                header_item = widget.horizontalHeaderItem(column)
                if header_item is not None:
                    raw_labels.append(header_item.text())
                else:
                    raw_labels.append("")
            _set_raw_attr(widget, HEADER_RAW_ATTR, raw_labels)
        for column in range(min(widget.columnCount(), len(raw_labels))):
            header_item = widget.horizontalHeaderItem(column)
            if header_item is None:
                continue
            raw = raw_labels[column]
            target = _display_text(raw) if isinstance(raw, str) else raw
            if header_item.text() != target:
                _set_raw_attr(header_item, TEXT_RAW_ATTR, raw)
                _ORIG["QTableWidgetItem.setText"](header_item, target)
        for row in range(widget.rowCount()):
            for column in range(widget.columnCount()):
                item = widget.item(row, column)
                if item is not None:
                    retranslate_item(item)

    # QTreeWidget
    if isinstance(widget, QTreeWidget):
        _retranslate_model_headers(widget.model())
        raw_labels = _raw_attr(widget, HEADER_RAW_ATTR)
        if not isinstance(raw_labels, list):
            raw_labels = []
            header = widget.headerItem()
            for column in range(widget.columnCount()):
                raw_labels.append(header.text(column) if header is not None else "")
            _set_raw_attr(widget, HEADER_RAW_ATTR, raw_labels)
        header = widget.headerItem()
        if header is not None:
            for column in range(min(widget.columnCount(), len(raw_labels))):
                raw = raw_labels[column]
                target = _display_text(raw) if isinstance(raw, str) else raw
                if header.text(column) != target:
                    raws = _raw_attr(header, TREE_TEXTS_RAW_ATTR)
                    if not isinstance(raws, dict):
                        raws = {}
                    raws[column] = raw
                    _set_raw_attr(header, TREE_TEXTS_RAW_ATTR, raws)
                    _ORIG["QTreeWidgetItem.setText"](header, column, target)
        for index in range(widget.topLevelItemCount()):
            retranslate_item(widget.topLevelItem(index))

    if isinstance(widget, QStatusBar):
        msg_raw = _raw_attr(widget, STATUS_RAW_ATTR)
        if msg_raw is not None and widget.currentMessage():
            target = _display_text(msg_raw)
            if widget.currentMessage() != target:
                _ORIG["QStatusBar.showMessage"](widget, target, 3000)

    # Menus and actions attached to this widget
    if isinstance(widget, QMenu):
        raw = _raw_attr(widget, TEXT_RAW_ATTR)
        current = widget.title()
        if raw is None and has_cjk(current):
            raw = current
            _set_raw_attr(widget, TEXT_RAW_ATTR, raw)
        if raw is not None:
            target = _display_text(raw)
            if current != target:
                _ORIG["QMenu.setTitle"](widget, target)
    for action in widget.actions():
        _retranslate_action(action)
        submenu = action.menu()
        if submenu is not None:
            retranslate_widget_tree(submenu)


def retranslate_widget_tree(root: QObject | None) -> None:
    """Re-translate ``root`` and every widget/menu/item below it."""
    if root is None:
        return
    if isinstance(root, QWidget):
        _retranslate_widget(root)
        # Process child widgets explicitly to include QMenu children.
        for child in root.findChildren(QWidget):
            _retranslate_widget(child)
    elif isinstance(root, QMenu):
        _retranslate_widget(root)
        for child in root.findChildren(QWidget):
            _retranslate_widget(child)
    elif isinstance(root, QAction):
        _retranslate_action(root)


def retranslate_application() -> None:
    """Re-translate every live top-level window, dialog and popup menu."""
    app = QApplication.instance()
    if app is None:
        return
    for widget in app.allWidgets():
        _retranslate_widget(widget)
        for action in widget.actions():
            _retranslate_action(action)
            submenu = action.menu()
            if submenu is not None:
                _retranslate_widget(submenu)
                for sub_action in submenu.actions():
                    _retranslate_action(sub_action)


def set_language(language: object, *, retranslate: bool = True) -> str:
    """Switch the active UI language; returns the normalised language code."""
    global _language
    normalised = normalize_language(language)
    changed = normalised != _language
    _language = normalised
    _translation_cache.clear()
    if retranslate and changed:
        retranslate_application()
        _notify_language_listeners()
    return normalised


def load_language_setting(settings) -> str:
    lang = normalize_language(settings.value(LANGUAGE_KEY, DEFAULT_LANGUAGE))
    set_language(lang, retranslate=False)
    return lang


def save_language_setting(settings, language: object) -> str:
    lang = normalize_language(language)
    settings.setValue(LANGUAGE_KEY, lang)
    settings.sync()
    return lang


def combo_source_text(combo: QComboBox) -> str:
    """Return the original (source-language) text of the current combo item."""
    index = combo.currentIndex()
    if index < 0:
        return ""
    raw = combo.itemData(index, RAW_ROLE)
    if raw is not None:
        return str(raw)
    return combo.itemText(index)


def widget_source_text(widget) -> str:
    """Return stored source text for a label/button/item (or current text)."""
    raw = _raw_attr(widget, TEXT_RAW_ATTR)
    if raw is not None:
        return str(raw)
    if isinstance(widget, (QLabel, QAbstractButton)):
        return widget.text()
    if isinstance(widget, QTableWidgetItem):
        return widget.text()
    if isinstance(widget, QAction):
        return widget.text()
    return ""


install_qt_hooks()


def _on_theme_changed(_theme_name: str) -> None:
    # Rich-text labels store canonical colours as source; refresh them when the
    # palette changes so badges and analysis panes follow the new theme.
    retranslate_application()


try:
    from . import theme as _theme_module

    _theme_module.add_theme_listener(_on_theme_changed)
except Exception:  # pragma: no cover
    pass
