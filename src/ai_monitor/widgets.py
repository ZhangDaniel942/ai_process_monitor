"""Reusable UI building blocks for the AI Process Monitor."""

from __future__ import annotations

from PySide6.QtCore import (
    Property, QEasingCurve, QEvent, QPoint, QPointF, QPropertyAnimation,
    QRectF, QSize, Qt, QTimer,
)
from PySide6.QtGui import (
    QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractItemView, QApplication, QComboBox, QFrame,
    QGraphicsDropShadowEffect, QHBoxLayout, QLabel, QLineEdit, QListView,
    QSizePolicy, QStyle, QStyledItemDelegate, QStyleOptionComboBox,
    QStyleOptionViewItem, QStylePainter, QTableWidgetItem, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from . import theme
from .i18n import translate
from .logos import logo_key_for_category, logo_pixmap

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

# Status pill tone names; concrete colours come from the active theme.
PILL_TONES = {
    "运行中": "green",
    "休眠": "slate",
    "空闲": "slate",
    "休眠/后台": "slate",
    "已结束": "slate",
    "磁盘等待": "sky",
    "唤醒中": "amber",
    "已停止": "amber",
    "已挂起": "amber",
    "僵尸": "red",
    "已退出": "red",
    "调试暂停": "violet",
    # launchd / Windows service states
    "已注册": "sky",
    "已暂停": "amber",
    "停止中": "amber",
    "启动中": "sky",
    "未知": "slate",
    "退出码 0": "slate",
    # Environment Center source states
    "生效中": "green",
    "配置生效": "blue",
    "Shell 配置": "sky",
    "仅声明": "amber",
    # Config Center states
    "可编辑": "green",
    "需管理员": "blue",
    "只读": "slate",
    "敏感": "amber",
    "有风险": "red",
    "已备份": "sky",
    "未备份": "amber",
    "已删除": "red",
    # Port Monitor protocols
    "TCP": "blue",
    "UDP": "violet",
    # HuggingFace cache monitor repo types and states
    "模型": "blue",
    "数据集": "violet",
    "Space": "teal",
    "已缓存": "green",
    "未缓存": "slate",
    "受限": "amber",
    "私有": "red",
    # process ownership markers
    "系统": "amber",
    "用户": "slate",
    "用户级": "slate",
    "系统级": "amber",
}


def pill_tone(text: str) -> str:
    """Resolve a status label (in either UI language) to its tone name."""
    if text in PILL_TONES:
        return PILL_TONES[text]
    for source, tone_name in PILL_TONES.items():
        if translate(source) == text:
            return tone_name
    return "slate"


def pill_style(text: str) -> tuple[str, str, str]:
    return theme.tone(pill_tone(text))


def _resolve_color(value: str) -> str:
    """Resolve a palette token name; literal colour strings pass through."""
    if value in theme.PALETTES[theme.THEME_LIGHT] or value in theme.PALETTES[theme.THEME_DARK]:
        return theme.color(value)
    return value


def process_status_text(raw: str | None) -> str:
    key = str(raw or "").strip().lower()
    return PROCESS_STATUS_TEXT.get(key, str(raw or "—"))


def format_idle_duration(seconds: float | None) -> str:
    """Human-readable continuous idle duration."""
    if seconds is None:
        return "—"
    total = max(0, int(seconds))
    if total < 60:
        return translate(f"{total} 秒")
    minutes, secs = divmod(total, 60)
    if minutes < 60:
        return translate(f"{minutes} 分 {secs:02d} 秒")
    hours, mins = divmod(minutes, 60)
    if hours < 24:
        return translate(f"{hours} 小时 {mins:02d} 分")
    days, hrs = divmod(hours, 24)
    return translate(f"{days} 天 {hrs:02d} 小时")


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
    item.setData(Qt.ItemDataRole.TextAlignmentRole, align)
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
    pen = QPen(QColor(theme.TEXT_MUTED), 3.2)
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
    gradient.setColorAt(0.0, QColor(theme.ACCENT_GRADIENT_START))
    gradient.setColorAt(1.0, QColor(theme.ACCENT_GRADIENT_END))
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

        off = QColor(theme.TOGGLE_OFF)
        on = QColor(theme.ACCENT)
        track_color = QColor(
            round(off.red() + (on.red() - off.red()) * t),
            round(off.green() + (on.green() - off.green()) * t),
            round(off.blue() + (on.blue() - off.blue()) * t),
        )
        if not self.isEnabled():
            track_color = QColor(theme.TOGGLE_OFF_DISABLED)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track_color)
        painter.drawRoundedRect(track, 11.0, 11.0)

        knob_x = track.left() + 3.0 + (track.width() - 22.0) * t
        painter.setPen(QPen(QColor(theme.TOGGLE_KNOB_BORDER), 1.0))
        painter.setBrush(QColor(theme.TOGGLE_KNOB))
        painter.drawEllipse(QRectF(knob_x, track.top() + 3.0, 16.0, 16.0))

        if self._focus_visible:
            painter.setPen(QPen(QColor(theme.TOGGLE_FOCUS), 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(track.adjusted(-2.5, -2.5, 2.5, 2.5), 13.5, 13.5)

        painter.setPen(QColor(theme.TEXT if self.isEnabled() else theme.TEXT_MUTED))
        painter.setFont(self.font())
        text_rect = QRectF(track.right() + 10.0, 0.0, self.width() - track.right() - 10.0, self.height())
        painter.drawText(text_rect, ALIGN_LEFT, self.text())
        painter.end()


class _ComboItemDelegate(QStyledItemDelegate):
    """Rounded popup rows with a subtle hover wash and a check for the current item."""

    ROW_HEIGHT = 32
    LEFT_PAD = 12
    RIGHT_PAD = 34

    def sizeHint(self, option, index) -> QSize:
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        width = self.LEFT_PAD + self.RIGHT_PAD + option.fontMetrics.horizontalAdvance(text)
        return QSize(width, self.ROW_HEIGHT)

    def paint(self, painter, option, index) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = str(opt.text or "")
        selected = bool(opt.state & QStyle.StateFlag.State_Selected)
        hovered = bool(opt.state & QStyle.StateFlag.State_MouseOver)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        row = QRectF(opt.rect).adjusted(3.0, 1.0, -3.0, -1.0)
        if selected:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.ACCENT_SOFT))
            painter.drawRoundedRect(row, 7.0, 7.0)
        elif hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.SURFACE_HOVER))
            painter.drawRoundedRect(row, 7.0, 7.0)

        fg = QColor(theme.ACCENT_HOVER if selected else theme.TEXT_BODY)
        painter.setPen(fg)
        painter.setFont(opt.font)
        text_rect = QRectF(
            opt.rect.x() + self.LEFT_PAD,
            opt.rect.y(),
            opt.rect.width() - self.LEFT_PAD - self.RIGHT_PAD,
            opt.rect.height(),
        )
        elided = opt.fontMetrics.elidedText(
            text, Qt.TextElideMode.ElideRight, int(text_rect.width())
        )
        painter.drawText(text_rect, ALIGN_LEFT, elided)

        if selected:
            cx = opt.rect.right() - 15.0
            cy = opt.rect.center().y() + 0.5
            pen = QPen(QColor(theme.ACCENT), 1.9)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            check = QPainterPath()
            check.moveTo(cx - 4.5, cy)
            check.lineTo(cx - 1.2, cy + 3.2)
            check.lineTo(cx + 4.6, cy - 3.4)
            painter.drawPath(check)
        painter.restore()


class _ComboPopupView(QListView):
    """List view hosted by the combo popup; rows are painted by _ComboItemDelegate."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setMouseTracking(True)
        self.setUniformItemSizes(True)
        self.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSelectionMode(QListView.SelectionMode.SingleSelection)
        self.setEditTriggers(QListView.EditTrigger.NoEditTriggers)
        self.setContentsMargins(0, 0, 0, 0)
        self.setItemDelegate(_ComboItemDelegate(self))


class StyledComboBox(QComboBox):
    """QComboBox with a crisp chevron and a rounded, elevated popup card."""

    POPUP_GAP = 4
    POPUP_SHADOW = 14
    POPUP_MAX_WIDTH = 560

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMaxVisibleItems(14)
        self.setView(_ComboPopupView(self))
        self.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.setMinimumContentsLength(4)
        self._hovered = False
        self._popup_open = False
        view = self.view()
        bar = view.verticalScrollBar()
        bar.valueChanged.connect(self._schedule_popup_sync)
        bar.rangeChanged.connect(self._schedule_popup_sync)

    # ---- popup container setup
    def _popup_container(self):
        view = self.view()
        container = view.window()
        if container is None or container is view:
            return None
        return container

    def _shadow_color(self) -> QColor:
        return (
            QColor(0, 0, 0, 120)
            if theme.current_theme() == theme.THEME_DARK
            else QColor(15, 23, 42, 42)
        )

    def _prepare_popup(self) -> None:
        container = self._popup_container()
        if container is None:
            return
        if not container.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground):
            container.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            container.setWindowFlags(
                Qt.WindowType.Popup
                | Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.NoDropShadowWindowHint
            )
            container.setObjectName("comboPopup")
            container.setStyleSheet(
                "QFrame#comboPopup { background: transparent; border: none; }"
            )
            view = self.view()
            # Qt's combo container layout adds fixed 7px shadow spacers and
            # arrow scroller widgets around the list view.  Replace those
            # layout items with just our view so the rounded card fits exactly
            # and the popup uses the slim scrollbar instead of arrow scrollers.
            layout = container.layout()
            m = self.POPUP_SHADOW
            if layout is not None:
                while layout.count():
                    layout.takeAt(0)
                layout.addWidget(view)
                layout.setContentsMargins(m, m, m, m)
                layout.setSpacing(0)
            for child in container.findChildren(
                QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly
            ):
                if child is not view and type(child) is QWidget:
                    child.hide()
                    child.installEventFilter(self)
            effect = QGraphicsDropShadowEffect(view)
            effect.setBlurRadius(22)
            effect.setOffset(0, 5)
            effect.setColor(self._shadow_color())
            view.setGraphicsEffect(effect)
            container.installEventFilter(self)

    def _schedule_popup_sync(self, *_args) -> None:
        if self._popup_open:
            QTimer.singleShot(0, self._sync_popup_style)

    def eventFilter(self, watched, event) -> bool:
        if watched is self._popup_container() and event.type() in (
            QEvent.Type.Resize, QEvent.Type.Show,
        ):
            self._schedule_popup_sync()
        elif (
            isinstance(watched, QWidget)
            and type(watched) is QWidget
            and watched.parent() is self._popup_container()
            and event.type() == QEvent.Type.Show
        ):
            # Keep Qt's arrow scroller widgets hidden even when its private
            # container tries to show them during scrolling.
            watched.hide()
            return True
        return super().eventFilter(watched, event)

    def _sync_popup_style(self) -> None:
        container = self._popup_container()
        if container is None or not container.isVisible():
            return
        view = self.view()
        # Qt's combo popup replaces the scrollbar with square arrow scrollers.
        # Keep our slim rounded scrollbar and hide those scroller widgets.
        for child in container.findChildren(
            QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly
        ):
            if child is not view and type(child) is QWidget and child.isVisible():
                child.hide()
        if view.verticalScrollBarPolicy() != Qt.ScrollBarPolicy.ScrollBarAsNeeded:
            view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        if view.horizontalScrollBarPolicy() != Qt.ScrollBarPolicy.ScrollBarAlwaysOff:
            view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        effect = view.graphicsEffect()
        if isinstance(effect, QGraphicsDropShadowEffect):
            effect.setColor(self._shadow_color())

    def _position_popup(self) -> None:
        container = self._popup_container()
        if container is None:
            return
        view = self.view()
        m = self.POPUP_SHADOW
        view.setContentsMargins(0, 0, 0, 0)
        hint = view.sizeHintForColumn(0) + 16
        width = min(max(max(self.width(), hint), 110), self.POPUP_MAX_WIDTH)
        row_h = _ComboItemDelegate.ROW_HEIGHT
        visible_rows = min(max(self.count(), 1), self.maxVisibleItems())
        height = visible_rows * row_h + 8
        screen = self.screen()
        area = screen.availableGeometry() if screen is not None else None
        if area is not None:
            width = min(width, max(110, area.width() - 24))
            height = min(height, max(row_h + 8, area.height() - 24))
        container.setFixedSize(width + m * 2, height + m * 2)
        layout = container.layout()
        if layout is not None:
            layout.setContentsMargins(m, m, m, m)
            layout.setSpacing(0)
            layout.activate()
        card_top_left = self.mapToGlobal(QPoint(0, self.height() + self.POPUP_GAP))
        x = card_top_left.x() - m
        y = card_top_left.y() - m
        if area is not None:
            if card_top_left.y() + height > area.bottom() + 1:
                above_y = self.mapToGlobal(QPoint(0, -self.POPUP_GAP)).y()
                if above_y - height >= area.top():
                    y = above_y - height - m
            y = max(area.top() - m, min(y, area.bottom() + 1 - height - m))
            x = max(area.left() - m, min(x, area.right() + 1 - width - m))
        container.move(x, y)
        # Qt scrolls to the current item before we resize the card to its
        # final row count; repeat after layout so the selection is visible.
        current = view.currentIndex()
        if current.isValid():
            view.scrollTo(current, QAbstractItemView.ScrollHint.PositionAtCenter)

    def showPopup(self) -> None:
        if not self.isEnabled() or self.count() == 0:
            return
        self._prepare_popup()
        self._popup_open = True
        super().showPopup()
        self._position_popup()
        self._sync_popup_style()
        self._schedule_popup_sync()
        self.update()

    def hidePopup(self) -> None:
        self._popup_open = False
        self.update()
        super().hidePopup()

    # ---- combo box surface
    def current_source_text(self) -> str:
        """Original (source-language) text of the current item."""
        from .i18n import combo_source_text
        return combo_source_text(self)

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:
        painter = QStylePainter(self)
        opt = QStyleOptionComboBox()
        self.initStyleOption(opt)
        painter.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, opt)
        painter.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, opt)

        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        cx = self.rect().right() - 17.0
        cy = self.rect().center().y() + 0.5
        if self.isEnabled() and (self._hovered or self._popup_open or self.hasFocus()):
            chip = QRectF(cx - 11.0, cy - 11.0, 22.0, 22.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.ACCENT_SOFT if (self._popup_open or self.hasFocus()) else theme.SURFACE_HOVER))
            painter.drawRoundedRect(chip, 7.0, 7.0)
        if not self.isEnabled():
            arrow = theme.TEXT_MUTED
        elif self._popup_open or self.hasFocus():
            arrow = theme.ACCENT
        elif self._hovered:
            arrow = theme.TEXT
        else:
            arrow = theme.TEXT_SECONDARY
        pen = QPen(QColor(arrow), 1.8)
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
        accent: str = "ACCENT",
        unit: str = "",
        caption: str = "",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("metricCard")
        self.setMinimumHeight(104)
        self._accent = accent
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 13)
        layout.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(8)
        dot = QLabel()
        dot.setFixedSize(8, 8)
        self._dot = dot
        self.apply_app_theme()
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

    def apply_app_theme(self) -> None:
        if hasattr(self, "_dot"):
            self._dot.setStyleSheet(
                f"background: {_resolve_color(self._accent)}; border-radius: 4px;"
            )

    def set_value(self, value: str, unit: str | None = None) -> None:
        self.value.setText(str(value))
        if unit is not None:
            self.unit.setText(unit)


class LegendChip(QFrame):
    """Small pill showing a chart series name and its latest value."""

    def __init__(self, name: str, color: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("legendChip")
        self._color = color
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 4, 11, 4)
        layout.setSpacing(6)
        dot = QLabel()
        dot.setFixedSize(8, 8)
        self._dot = dot
        self.apply_app_theme()
        self.name_label = QLabel(name)
        self.name_label.setObjectName("legendName")
        self.value_label = QLabel("—")
        self.value_label.setObjectName("legendValue")
        layout.addWidget(dot)
        layout.addWidget(self.name_label)
        layout.addWidget(self.value_label)

    def apply_app_theme(self) -> None:
        if hasattr(self, "_dot"):
            self._dot.setStyleSheet(
                f"background: {_resolve_color(self._color)}; border-radius: 4px;"
            )

    def set_value(self, text: str, tooltip: str = "") -> None:
        self.value_label.setText(text)
        self.setToolTip(tooltip)


class EmptyOverlay(QLabel):
    """Centered empty-state hint layered over an item view's viewport."""

    def __init__(self, viewport: QWidget, text: str):
        super().__init__(text, viewport)
        self.setObjectName("emptyOverlay")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWordWrap(True)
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

        fg, bg, border = pill_style(text)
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

        color = QColor(str(index.data(DOT_COLOR_ROLE) or theme.TEXT_MUTED))
        selected = bool(opt.state & QStyle.StateFlag.State_Selected)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        x = opt.rect.x() + 12.0
        cy = opt.rect.y() + opt.rect.height() / 2.0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(QPointF(x + 4.0, cy), 4.0, 4.0)
        painter.setPen(QColor(theme.ACCENT_HOVER if selected else theme.TEXT))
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
            painter.setPen(QColor(theme.TEXT_MUTED))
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
            color = QColor(theme.category_color(label))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawRoundedRect(target, 5.0, 5.0)
            words = [w for w in label.replace("_", " ").split() if w]
            initials = "".join(w[0] for w in words[:2]).upper() or "AI"
            font = QFont(opt.font)
            font.setBold(True)
            font.setPixelSize(10)
            painter.setFont(font)
            painter.setPen(QColor(theme.AVATAR_TEXT))
            painter.drawText(target, int(Qt.AlignmentFlag.AlignCenter), initials)
        painter.restore()
