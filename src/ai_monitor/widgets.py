"""Reusable UI building blocks for the AI Process Monitor."""

from __future__ import annotations

from PySide6.QtCore import (
    Property, QEasingCurve, QEvent, QPointF, QPropertyAnimation, QRectF, QSize, Qt,
)
from PySide6.QtGui import (
    QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractButton, QApplication, QComboBox, QFrame, QHBoxLayout, QLabel,
    QLineEdit, QSizePolicy, QStyle, QStyledItemDelegate, QStyleOptionComboBox,
    QStyleOptionViewItem, QStylePainter, QTableWidgetItem, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from .logos import logo_key_for_category, logo_pixmap
from .theme import (
    ACCENT, ACCENT_HOVER, BORDER, SURFACE_ALT, TEXT, TEXT_MUTED, TEXT_SECONDARY,
    category_color,
)

ALIGN_LEFT = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
ALIGN_RIGHT = int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
ALIGN_CENTER = int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)

SORT_ROLE = int(Qt.ItemDataRole.UserRole) + 1
DOT_COLOR_ROLE = int(Qt.ItemDataRole.UserRole) + 2
LOGO_KEY_ROLE = int(Qt.ItemDataRole.UserRole) + 3

# Wide enough to grab comfortably while still looking like a slim divider.
SPLITTER_HANDLE_WIDTH = 10


def configure_splitter(splitter, *, handle_width: int = SPLITTER_HANDLE_WIDTH):
    """Make a splitter reliably draggable (wide invisible hit area + feedback).

    The visible divider is painted thin by the stylesheet, but the handle's
    hit target stays ``handle_width`` pixels wide and shows a resize cursor and
    tooltip so users do not have to hunt for a 4px line.
    """
    splitter.setChildrenCollapsible(False)
    splitter.setHandleWidth(handle_width)
    horizontal = splitter.orientation() == Qt.Orientation.Horizontal
    cursor = (
        Qt.CursorShape.SplitHCursor if horizontal else Qt.CursorShape.SplitVCursor
    )
    tooltip = "拖动调整左右宽度" if horizontal else "拖动调整上下高度"
    for index in range(1, splitter.count()):
        handle = splitter.handle(index)
        if handle is not None:
            handle.setCursor(cursor)
            handle.setToolTip(tooltip)
    return splitter

# Raw psutil status -> Chinese label
PROCESS_STATUS_TEXT = {
    "running": "运行中",
    "sleeping": "休眠",
    "idle": "空闲",
    "stopped": "已停止",
    "zombie": "僵尸",
    "disk-sleep": "磁盘等待",
    "waking": "唤醒中",
    "parked": "已挂起",
    "dead": "已退出",
    "tracing-stop": "调试暂停",
}

# Status pill colors: foreground, background, border
PILL_STYLES = {
    "运行中": ("#047857", "#ECFDF5", "#A7F3D0"),
    "休眠": ("#475569", "#F1F5F9", "#E2E8F0"),
    "空闲": ("#475569", "#F1F5F9", "#E2E8F0"),
    "休眠/后台": ("#475569", "#F1F5F9", "#E2E8F0"),
    "已结束": ("#475569", "#F1F5F9", "#E2E8F0"),
    "磁盘等待": ("#0369A1", "#F0F9FF", "#BAE6FD"),
    "唤醒中": ("#B45309", "#FFFBEB", "#FDE68A"),
    "已停止": ("#B45309", "#FFFBEB", "#FDE68A"),
    "已挂起": ("#B45309", "#FFFBEB", "#FDE68A"),
    "僵尸": ("#B91C1C", "#FEF2F2", "#FECACA"),
    "已退出": ("#B91C1C", "#FEF2F2", "#FECACA"),
    "调试暂停": ("#6D28D9", "#F5F3FF", "#DDD6FE"),
    # launchd service states
    "已注册": ("#0369A1", "#F0F9FF", "#BAE6FD"),
    # Environment Center source states
    "生效中": ("#047857", "#ECFDF5", "#A7F3D0"),
    "配置生效": ("#1D4ED8", "#EFF6FF", "#BFDBFE"),
    "Shell 配置": ("#0369A1", "#F0F9FF", "#BAE6FD"),
    "仅声明": ("#B45309", "#FFFBEB", "#FDE68A"),
    # Port Monitor protocols
    "TCP": ("#1D4ED8", "#EFF6FF", "#BFDBFE"),
    "UDP": ("#6D28D9", "#F5F3FF", "#DDD6FE"),
    # HuggingFace cache monitor repo types and states
    "模型": ("#1D4ED8", "#EFF6FF", "#BFDBFE"),
    "数据集": ("#6D28D9", "#F5F3FF", "#DDD6FE"),
    "Space": ("#0D9488", "#F0FDFA", "#99F6E4"),
    "已缓存": ("#047857", "#ECFDF5", "#A7F3D0"),
    "未缓存": ("#475569", "#F1F5F9", "#E2E8F0"),
    "受限": ("#B45309", "#FFFBEB", "#FDE68A"),
    "私有": ("#B91C1C", "#FEF2F2", "#FECACA"),
    # process ownership markers
    "系统": ("#B45309", "#FFFBEB", "#FDE68A"),
    "用户": ("#475569", "#F1F5F9", "#E2E8F0"),
    "用户级": ("#475569", "#F1F5F9", "#E2E8F0"),
    "系统级": ("#B45309", "#FFFBEB", "#FDE68A"),
}


def process_status_text(raw: str | None) -> str:
    key = str(raw or "").strip().lower()
    return PROCESS_STATUS_TEXT.get(key, str(raw or "—"))


def format_idle_duration(seconds: float | None) -> str:
    """Human-readable continuous idle duration."""
    if seconds is None:
        return "—"
    total = max(0, int(seconds))
    if total < 60:
        return f"{total} 秒"
    minutes, secs = divmod(total, 60)
    if minutes < 60:
        return f"{minutes} 分 {secs:02d} 秒"
    hours, mins = divmod(minutes, 60)
    if hours < 24:
        return f"{hours} 小时 {mins:02d} 分"
    days, hrs = divmod(hours, 24)
    return f"{days} 天 {hrs:02d} 小时"


def make_item(
    text: str,
    *,
    sort_value=None,
    align: int = ALIGN_LEFT,
    color: str | None = None,
    tooltip: str | None = None,
) -> "SortableTableItem":
    """Create a table item with optional numeric/text sort key and styling."""
    item = SortableTableItem(str(text))
    if sort_value is not None:
        item.setData(SORT_ROLE, sort_value)
    item.setTextAlignment(align)
    if color:
        item.setForeground(QColor(color))
    if tooltip:
        item.setToolTip(tooltip)
    return item


def search_icon() -> QIcon:
    """Paint a small magnifier icon so the app needs no image assets."""
    pixmap = QPixmap(32, 32)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(QColor(TEXT_MUTED), 3.2)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawEllipse(QRectF(5.5, 5.5, 15.0, 15.0))
    painter.drawLine(QPointF(18.5, 18.5), QPointF(26.5, 26.5))
    painter.end()
    return QIcon(pixmap)


def draw_brand_mark(painter: QPainter, size: float, x: float = 0.0, y: float = 0.0) -> None:
    """Paint the brand tile directly onto ``painter`` (leaves the background untouched)."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.translate(x, y)
    rect = QRectF(0, 0, size, size)
    gradient = QLinearGradient(0, 0, size, size)
    gradient.setColorAt(0.0, QColor("#3B82F6"))
    gradient.setColorAt(1.0, QColor("#7C3AED"))
    radius = size * 0.28
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(gradient)
    painter.drawRoundedRect(rect, radius, radius)

    scale = size / 38.0
    points = [(7, 20), (13, 20), (16, 12), (20, 27), (23, 17), (26, 20), (31, 20)]
    path = QPainterPath()
    path.moveTo(points[0][0] * scale, points[0][1] * scale)
    for px, py in points[1:]:
        path.lineTo(px * scale, py * scale)
    pen = QPen(QColor(255, 255, 255, 245), 2.6 * scale)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(path)
    painter.restore()


class BrandMark(QWidget):
    """Rounded gradient tile with a white pulse line."""

    def __init__(self, size: int = 40, parent: QWidget | None = None):
        super().__init__(parent)
        self._size = size
        self.setFixedSize(size, size)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        draw_brand_mark(painter, self._size)
        painter.end()


class ToggleSwitch(QAbstractButton):
    """Animated pill switch used instead of a plain checkbox."""

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setText(text)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._offset = 0.0
        self._focus_visible = False
        self._anim = QPropertyAnimation(self, b"offset", self)
        self._anim.setDuration(150)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.toggled.connect(self._on_toggled)

    def _get_offset(self) -> float:
        return self._offset

    def _set_offset(self, value: float) -> None:
        self._offset = float(value)
        self.update()

    offset = Property(float, _get_offset, _set_offset)

    def _on_toggled(self, checked: bool) -> None:
        self._anim.stop()
        target = 1.0 if checked else 0.0
        if not self.isVisible():
            self._offset = target
            self.update()
            return
        self._anim.setStartValue(self._offset)
        self._anim.setEndValue(target)
        self._anim.start()

    def set_checked_silently(self, checked: bool) -> None:
        """Set state without emitting ``toggled`` (used while loading prefs)."""
        self.blockSignals(True)
        try:
            self.setChecked(checked)
        finally:
            self.blockSignals(False)
        self._anim.stop()
        self._offset = 1.0 if checked else 0.0
        self.update()

    def focusInEvent(self, event) -> None:
        self._focus_visible = event.reason() == Qt.FocusReason.TabFocusReason
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event) -> None:
        self._focus_visible = False
        super().focusOutEvent(event)
        self.update()

    def sizeHint(self) -> QSize:
        metrics = self.fontMetrics()
        return QSize(42 + 10 + metrics.horizontalAdvance(self.text()) + 4, 32)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        track = QRectF(1.0, (self.height() - 22.0) / 2.0, 40.0, 22.0)
        t = max(0.0, min(1.0, self._offset))

        off = QColor("#CBD5E1")
        on = QColor(ACCENT)
        track_color = QColor(
            round(off.red() + (on.red() - off.red()) * t),
            round(off.green() + (on.green() - off.green()) * t),
            round(off.blue() + (on.blue() - off.blue()) * t),
        )
        if not self.isEnabled():
            track_color = QColor("#E2E8F0")
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track_color)
        painter.drawRoundedRect(track, 11.0, 11.0)

        knob_x = track.left() + 3.0 + (track.width() - 22.0) * t
        painter.setPen(QPen(QColor(15, 23, 42, 30), 1.0))
        painter.setBrush(QColor("#FFFFFF"))
        painter.drawEllipse(QRectF(knob_x, track.top() + 3.0, 16.0, 16.0))

        if self._focus_visible:
            painter.setPen(QPen(QColor(37, 99, 235, 110), 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(track.adjusted(-2.5, -2.5, 2.5, 2.5), 13.5, 13.5)

        painter.setPen(QColor(TEXT if self.isEnabled() else TEXT_MUTED))
        painter.setFont(self.font())
        text_rect = QRectF(track.right() + 10.0, 0.0, self.width() - track.right() - 10.0, self.height())
        painter.drawText(text_rect, ALIGN_LEFT, self.text())
        painter.end()


class StyledComboBox(QComboBox):
    """QComboBox with a crisp painted chevron (native arrow is hidden via QSS)."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMaxVisibleItems(14)

    def paintEvent(self, event) -> None:
        painter = QStylePainter(self)
        opt = QStyleOptionComboBox()
        self.initStyleOption(opt)
        painter.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, opt)
        painter.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, opt)

        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        cx = self.rect().right() - 16.0
        cy = self.rect().center().y() + 0.5
        pen = QPen(QColor(TEXT_SECONDARY), 1.7)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        path = QPainterPath()
        path.moveTo(cx - 4.0, cy - 2.0)
        path.lineTo(cx, cy + 2.0)
        path.lineTo(cx + 4.0, cy - 2.0)
        painter.drawPath(path)


class MetricCard(QFrame):
    """Summary card with accent dot, large value, unit and caption."""

    def __init__(
        self,
        title: str,
        value: str = "—",
        accent: str = ACCENT,
        unit: str = "",
        caption: str = "",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("metricCard")
        self.setMinimumHeight(104)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 13)
        layout.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(8)
        dot = QLabel()
        dot.setFixedSize(8, 8)
        dot.setStyleSheet(f"background: {accent}; border-radius: 4px;")
        self.title = QLabel(title)
        self.title.setObjectName("metricTitle")
        top.addWidget(dot)
        top.addWidget(self.title)
        top.addStretch(1)
        layout.addLayout(top)

        value_row = QHBoxLayout()
        value_row.setSpacing(6)
        self.value = QLabel(value)
        self.value.setObjectName("metricValue")
        self.unit = QLabel(unit)
        self.unit.setObjectName("metricUnit")
        value_row.addWidget(self.value, 0, Qt.AlignmentFlag.AlignBottom)
        value_row.addWidget(self.unit, 0, Qt.AlignmentFlag.AlignBottom)
        value_row.addStretch(1)
        layout.addLayout(value_row)

        self.caption = QLabel(caption)
        self.caption.setObjectName("metricCaption")
        if not caption:
            self.caption.hide()
        layout.addWidget(self.caption)
        layout.addStretch(1)

    def set_value(self, value: str, unit: str | None = None) -> None:
        self.value.setText(str(value))
        if unit is not None:
            self.unit.setText(unit)


class LegendChip(QFrame):
    """Small pill showing a chart series name and its latest value."""

    def __init__(self, name: str, color: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("legendChip")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 4, 11, 4)
        layout.setSpacing(6)
        dot = QLabel()
        dot.setFixedSize(8, 8)
        dot.setStyleSheet(f"background: {color}; border-radius: 4px;")
        self.name_label = QLabel(name)
        self.name_label.setObjectName("legendName")
        self.value_label = QLabel("—")
        self.value_label.setObjectName("legendValue")
        layout.addWidget(dot)
        layout.addWidget(self.name_label)
        layout.addWidget(self.value_label)

    def set_value(self, text: str, tooltip: str = "") -> None:
        self.value_label.setText(text)
        self.setToolTip(tooltip)


class EmptyOverlay(QLabel):
    """Centered empty-state hint layered over an item view's viewport."""

    def __init__(self, viewport: QWidget, text: str):
        super().__init__(text, viewport)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWordWrap(True)
        self.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12px; background: transparent;")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        viewport.installEventFilter(self)
        self.hide()

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Type.Resize:
            self.setGeometry(watched.rect())
        return False

    def set_shown(self, visible: bool) -> None:
        if visible:
            self.setGeometry(self.parentWidget().rect())
            self.show()
            self.raise_()
        else:
            self.hide()


def _sort_lt(mine, theirs, mine_text: str, theirs_text: str) -> bool:
    """Compare two optional sort keys, falling back to display text."""
    if isinstance(mine, (int, float)) and isinstance(theirs, (int, float)):
        return mine < theirs
    if isinstance(mine, str) and isinstance(theirs, str):
        return mine < theirs
    if isinstance(mine, (tuple, list)) and isinstance(theirs, (tuple, list)):
        return tuple(mine) < tuple(theirs)
    return mine_text < theirs_text


class SortableTableItem(QTableWidgetItem):
    """Table item that sorts by SORT_ROLE (numeric or text) when present."""

    def __lt__(self, other) -> bool:
        theirs = other.data(SORT_ROLE) if isinstance(other, QTableWidgetItem) else None
        theirs_text = other.text() if isinstance(other, QTableWidgetItem) else ""
        return _sort_lt(self.data(SORT_ROLE), theirs, self.text(), theirs_text)


class SortableTreeWidgetItem(QTreeWidgetItem):
    """Tree item that sorts each column by SORT_ROLE when present."""

    def __lt__(self, other) -> bool:
        tree = self.treeWidget()
        column = tree.sortColumn() if tree is not None else 0
        if isinstance(other, QTreeWidgetItem):
            theirs = other.data(column, SORT_ROLE)
            theirs_text = other.text(column)
        else:
            theirs = None
            theirs_text = ""
        return _sort_lt(
            self.data(column, SORT_ROLE), theirs, self.text(column), theirs_text
        )


class PillDelegate(QStyledItemDelegate):
    """Paint a status value as a rounded pill with a colored dot."""

    def paint(self, painter, option, index) -> None:
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        widget = opt.widget
        style = widget.style() if widget is not None else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, widget)

        fg, bg, border = PILL_STYLES.get(text, ("#475569", "#F1F5F9", "#E2E8F0"))
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        metrics = opt.fontMetrics
        pill_h = 22.0
        pill_w = metrics.horizontalAdvance(text) + 32.0
        x = opt.rect.x() + 12.0
        y = opt.rect.y() + (opt.rect.height() - pill_h) / 2.0
        pill = QRectF(x + 0.5, y + 0.5, pill_w, pill_h - 1.0)
        painter.setPen(QPen(QColor(border), 1.0))
        painter.setBrush(QColor(bg))
        painter.drawRoundedRect(pill, pill.height() / 2.0, pill.height() / 2.0)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(fg))
        painter.drawEllipse(QPointF(x + 12.0, y + pill_h / 2.0), 3.0, 3.0)
        painter.setPen(QColor(fg))
        painter.setFont(opt.font)
        painter.drawText(
            QRectF(x + 20.0, y, pill_w - 24.0, pill_h),
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
            text,
        )
        painter.restore()


class DotDelegate(QStyledItemDelegate):
    """Paint a colored dot before the cell text (tool names / categories)."""

    def paint(self, painter, option, index) -> None:
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        widget = opt.widget
        style = widget.style() if widget is not None else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, widget)

        color = QColor(str(index.data(DOT_COLOR_ROLE) or TEXT_MUTED))
        selected = bool(opt.state & QStyle.StateFlag.State_Selected)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        x = opt.rect.x() + 12.0
        cy = opt.rect.y() + opt.rect.height() / 2.0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(QPointF(x + 4.0, cy), 4.0, 4.0)
        painter.setPen(QColor(ACCENT_HOVER if selected else TEXT))
        painter.setFont(opt.font)
        text_rect = QRectF(x + 16.0, opt.rect.y(), opt.rect.width() - 28.0, opt.rect.height())
        elided = opt.fontMetrics.elidedText(text, Qt.TextElideMode.ElideRight, int(text_rect.width()))
        painter.drawText(text_rect, ALIGN_LEFT, elided)
        painter.restore()


class LogoDelegate(QStyledItemDelegate):
    """Paint the AI tool's company/app logo in a cell.

    Falls back to a colored monogram badge for categories without a bundled
    logo, and a muted dash for non-AI processes.
    """

    def paint(self, painter, option, index) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        widget = opt.widget
        style = widget.style() if widget is not None else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, widget)

        category = str(index.data(Qt.ItemDataRole.DisplayRole) or "").strip()
        key = str(index.data(LOGO_KEY_ROLE) or "") or (logo_key_for_category(category) or "")
        if not category and not key:
            painter.save()
            painter.setPen(QColor(TEXT_MUTED))
            painter.drawText(opt.rect, ALIGN_CENTER, "—")
            painter.restore()
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        size = 22.0
        target = QRectF(
            opt.rect.center().x() - size / 2.0,
            opt.rect.center().y() - size / 2.0,
            size,
            size,
        )
        pixmap = logo_pixmap(key) if key else None
        if pixmap is not None and not pixmap.isNull():
            painter.drawPixmap(target.toRect(), pixmap)
        else:
            label = category or key
            color = QColor(category_color(label))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawRoundedRect(target, 5.0, 5.0)
            words = [w for w in label.replace("_", " ").split() if w]
            initials = "".join(w[0] for w in words[:2]).upper() or "AI"
            font = QFont(opt.font)
            font.setBold(True)
            font.setPixelSize(10)
            painter.setFont(font)
            painter.setPen(QColor("#FFFFFF"))
            painter.drawText(target, int(Qt.AlignmentFlag.AlignCenter), initials)
        painter.restore()
