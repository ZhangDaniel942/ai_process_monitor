"""Safe Qt accessibility bridge for item views on macOS.

Qt 6.12.1 (and earlier) has a crash in the Cocoa accessibility bridge:
QMacAccessibilityElement indexes the table's rows array with -1 when a
cached table-cell interface reports no view row (for example after a
branch is collapsed or during a model reset).  The crash is triggered by
QTreeView/QTableView accessibility model-reset notifications, which our
trees emit on refresh and expand/collapse.

Until the Qt fix is available in the bundled wheels, expose item views
through a minimal QAccessibleWidget that does not implement the table
interface, so no cell interfaces are cached or deleted by Qt.
"""

from __future__ import annotations

from PySide6.QtGui import QAccessible
from PySide6.QtWidgets import (
    QAbstractItemView, QAccessibleWidget, QListView, QTableView, QTreeView,
)

_installed = False


class _SafeAccessibleView(QAccessibleWidget):
    """Accessible wrapper for item views without the Qt table interface."""

    def __init__(self, obj, role: QAccessible.Role) -> None:
        super().__init__(obj, role)
        self._role = role

    def role(self) -> QAccessible.Role:
        return self._role

    def childCount(self) -> int:
        return 0

    def child(self, index: int):
        return None

    def indexOfChild(self, child) -> int:
        return -1

    def focusChild(self):
        return None


def _accessible_factory(class_name: str, obj):
    if not isinstance(obj, (QTreeView, QTableView, QListView)):
        return None
    if not isinstance(obj, QAbstractItemView):
        return None
    if isinstance(obj, QTreeView):
        role = QAccessible.Role.Tree
    elif isinstance(obj, QTableView):
        role = QAccessible.Role.Table
    else:
        role = QAccessible.Role.List
    return _SafeAccessibleView(obj, role)


def install_safe_item_view_accessibility() -> None:
    """Install the item-view accessible factory once for the application."""
    global _installed
    if _installed:
        return
    _installed = True
    QAccessible.installFactory(_accessible_factory)
