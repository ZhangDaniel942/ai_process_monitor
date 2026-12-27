"""Dependency-free history chart for CPU and memory samples."""

from __future__ import annotations

import bisect
from datetime import datetime

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from . import theme
from .i18n import translate


class HistoryChart(QWidget):
    """Line chart for CPU and memory history.

    CPU and memory are each scaled to their own min/max range (as documented
    in the app) so both curves stay readable on one plot; the legend chips in
    the header show the real latest values and peaks. Hovering reveals exact
    values for the nearest sample.
    """

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMinimumHeight(220)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._times: list[datetime] = []
        self._stamps: list[float] = []
        self._cpu: list[float] = []
        self._mem: list[float] = []
        self._hover: int | None = None
        self._plot = QRectF()

    def apply_app_theme(self) -> None:
        self.update()

    # ------------------------------------------------------------------ data
    def set_data(self, rows) -> None:
        """Accept ``(observed_at, cpu, memory_mb)`` rows ordered oldest first."""
        times: list[datetime] = []
        cpu: list[float] = []
        mem: list[float] = []
        for row in rows:
            try:
                times.append(datetime.fromisoformat(str(row[0])))
            except (TypeError, ValueError):
                continue
            cpu.append(float(row[1] or 0.0))
            mem.append(float(row[2] or 0.0))
        self._times, self._cpu, self._mem = times, cpu, mem
        self._stamps = [t.timestamp() for t in times]
        if self._hover is not None and self._hover >= len(times):
            self._hover = None
        self.update()

    def has_data(self) -> bool:
        return bool(self._times)

    # ---------------------------------------------------------------- helpers
    def _plot_rect(self) -> QRectF:
        return QRectF(self.rect()).adjusted(46, 12, -18, -30)

    def _x_for(self, rect: QRectF, index: int) -> float:
        if len(self._times) <= 1 or self._stamps[-1] - self._stamps[0] < 1e-6:
            return rect.center().x()
        ratio = (self._stamps[index] - self._stamps[0]) / (self._stamps[-1] - self._stamps[0])
        return rect.left() + rect.width() * ratio

    @staticmethod
    def _bounds(values: list[float]) -> tuple[float, float]:
        lo, hi = min(values), max(values)
        if hi - lo < 1e-9:
            pad = max(1.0, abs(hi) * 0.1)
            lo -= pad
            hi += pad
        return lo, hi

    # ---------------------------------------------------------------- painting
    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self._plot_rect()
        self._plot = rect
        if rect.width() <= 10 or rect.height() <= 10:
            return
        self._draw_grid(painter, rect)
        if not self._times:
            self._draw_empty(painter, rect)
            return
        self._draw_series(painter, rect, self._mem, QColor(theme.MEMORY_COLOR))
        self._draw_series(painter, rect, self._cpu, QColor(theme.CPU_COLOR))
        self._draw_x_labels(painter, rect)
        if self._hover is not None:
            self._draw_hover(painter, rect, self._hover)

    @staticmethod
    def _draw_grid(painter: QPainter, rect: QRectF) -> None:
        font = QFont(painter.font())
        font.setPixelSize(10)
        painter.setFont(font)
        grid_pen = QPen(QColor(theme.CHART_GRID), 1.0)
        for i in range(5):
            y = rect.top() + rect.height() * i / 4.0
            painter.setPen(grid_pen)
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
        painter.setPen(QPen(QColor(theme.CHART_AXIS), 1.0))
        painter.drawLine(QPointF(rect.left(), rect.bottom()), QPointF(rect.right(), rect.bottom()))
        painter.setPen(QColor(theme.CHART_LABEL))
        painter.drawText(QRectF(4, rect.top() - 7, 34, 14), int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter), translate("高"))
        painter.drawText(QRectF(4, rect.bottom() - 7, 34, 14), int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter), translate("低"))

    @staticmethod
    def _draw_empty(painter: QPainter, rect: QRectF) -> None:
        painter.save()
        title_font = QFont(painter.font())
        title_font.setPixelSize(13)
        title_font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(title_font)
        painter.setPen(QColor(theme.CHART_EMPTY_TITLE))
        painter.drawText(
            QRectF(rect.left(), rect.center().y() - 24, rect.width(), 22),
            int(Qt.AlignmentFlag.AlignCenter),
            translate("正在积累历史数据"),
        )
        sub_font = QFont(painter.font())
        sub_font.setPixelSize(11)
        sub_font.setWeight(QFont.Weight.Normal)
        painter.setFont(sub_font)
        painter.setPen(QColor(theme.CHART_LABEL))
        painter.drawText(
            QRectF(rect.left(), rect.center().y() + 2, rect.width(), 20),
            int(Qt.AlignmentFlag.AlignCenter),
            translate("每 15 秒采样一次，稍候即可看到资源趋势曲线"),
        )
        painter.restore()

    def _draw_series(self, painter: QPainter, rect: QRectF, values: list[float], color: QColor) -> None:
        if not values:
            return
        lo, hi = self._bounds(values)
        span = hi - lo

        def y_of(value: float) -> float:
            return rect.bottom() - (value - lo) / span * rect.height()

        path = QPainterPath()
        for i, value in enumerate(values):
            x = self._x_for(rect, i)
            y = y_of(value)
            if i == 0:
                path.moveTo(x, y)
            else:
                path.lineTo(x, y)

        if len(values) == 1:
            cx = rect.center().x()
            cy = y_of(values[0])
            painter.setPen(QPen(QColor(theme.CHART_POINT_RING), 2.0))
            painter.setBrush(color)
            painter.drawEllipse(QPointF(cx, cy), 4.5, 4.5)
            return

        area = QPainterPath(path)
        area.lineTo(rect.right(), rect.bottom())
        area.lineTo(rect.left(), rect.bottom())
        area.closeSubpath()
        gradient = QLinearGradient(0, rect.top(), 0, rect.bottom())
        top = QColor(color)
        top.setAlpha(56)
        bottom = QColor(color)
        bottom.setAlpha(4)
        gradient.setColorAt(0.0, top)
        gradient.setColorAt(1.0, bottom)
        painter.fillPath(area, QBrush(gradient))

        pen = QPen(color, 2.0)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)

    def _draw_x_labels(self, painter: QPainter, rect: QRectF) -> None:
        count = len(self._times)
        font = QFont(painter.font())
        font.setPixelSize(10)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        span_seconds = (self._times[-1] - self._times[0]).total_seconds() if count > 1 else 0.0
        crosses_days = count > 1 and self._times[0].date() != self._times[-1].date()
        fmt = "%m-%d %H:%M" if (crosses_days or span_seconds > 20 * 3600) else "%H:%M"
        painter.setPen(QColor(theme.CHART_LABEL))

        tick_count = min(count, 5 if rect.width() >= 520 else 3)
        if tick_count <= 1:
            indices = [0]
        else:
            indices = sorted({round(i * (count - 1) / (tick_count - 1)) for i in range(tick_count)})
        for i in indices:
            label = self._times[i].strftime(fmt)
            width = metrics.horizontalAdvance(label)
            center_x = self._x_for(rect, i)
            x = center_x - width / 2.0
            x = max(2.0, min(x, self.width() - width - 2.0))
            painter.drawText(
                QRectF(x, rect.bottom() + 8, width + 2, 16),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                label,
            )

    def _draw_hover(self, painter: QPainter, rect: QRectF, index: int) -> None:
        if index < 0 or index >= len(self._times):
            return
        x = self._x_for(rect, index)
        painter.save()
        painter.setPen(QPen(QColor(theme.CHART_HOVER_MUTED), 1.0, Qt.PenStyle.DashLine))
        painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))

        anchors: list[float] = []
        for values, color in ((self._mem, QColor(theme.MEMORY_COLOR)), (self._cpu, QColor(theme.CPU_COLOR))):
            lo, hi = self._bounds(values)
            y = rect.bottom() - (values[index] - lo) / (hi - lo) * rect.height()
            anchors.append(y)
            painter.setPen(QPen(QColor(theme.CHART_POINT_RING), 2.0))
            painter.setBrush(color)
            painter.drawEllipse(QPointF(x, y), 4.5, 4.5)

        time_text = self._times[index].strftime("%m-%d %H:%M:%S")
        cpu_text = f"CPU   {self._cpu[index]:.1f}%"
        mem_text = translate(f"内存  {self._mem[index]:,.1f} MB")
        font = QFont(self.font())
        font.setPixelSize(11)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        row_h = 17.0
        box_w = max(metrics.horizontalAdvance(time_text), metrics.horizontalAdvance(cpu_text) + 10.0, metrics.horizontalAdvance(mem_text) + 10.0) + 22.0
        box_h = row_h * 3 + 14.0
        bx = x + 14.0
        if bx + box_w > rect.right() - 4.0:
            bx = x - box_w - 14.0
        bx = max(rect.left() + 2.0, min(bx, self.width() - box_w - 2.0))
        by = min(anchors) - box_h - 10.0
        by = max(rect.top() + 4.0, min(by, rect.bottom() - box_h - 4.0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.CHART_HOVER_BG))
        painter.drawRoundedRect(QRectF(bx, by, box_w, box_h), 8.0, 8.0)

        tx = bx + 11.0
        ty = by + 7.0
        painter.setPen(QColor(theme.CHART_HOVER_MUTED))
        painter.drawText(QRectF(tx, ty, box_w - 20.0, row_h), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), time_text)
        ty += row_h
        for text, color in ((cpu_text, QColor(theme.CHART_HOVER_CPU)), (mem_text, QColor(theme.CHART_HOVER_MEM))):
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawEllipse(QPointF(tx + 3.5, ty + row_h / 2.0), 3.0, 3.0)
            painter.setPen(QColor(theme.CHART_HOVER_TEXT))
            painter.drawText(QRectF(tx + 13.0, ty, box_w - 22.0, row_h), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), text)
            ty += row_h
        painter.restore()

    # ---------------------------------------------------------------- events
    def mouseMoveEvent(self, event) -> None:
        if not self._times or self._plot.width() <= 0:
            self._hover = None
            return
        pos = event.position()
        if not self._plot.adjusted(-6, -6, 6, 6).contains(pos):
            if self._hover is not None:
                self._hover = None
                self.update()
            return
        count = len(self._times)
        if count == 1 or self._stamps[-1] - self._stamps[0] < 1e-6:
            index = 0
        else:
            fraction = (pos.x() - self._plot.left()) / self._plot.width()
            fraction = min(1.0, max(0.0, fraction))
            target = self._stamps[0] + fraction * (self._stamps[-1] - self._stamps[0])
            index = bisect.bisect_left(self._stamps, target)
            if index >= count:
                index = count - 1
            if index > 0 and abs(self._stamps[index - 1] - target) <= abs(self._stamps[index] - target):
                index -= 1
        if index != self._hover:
            self._hover = index
            self.update()

    def leaveEvent(self, event) -> None:
        if self._hover is not None:
            self._hover = None
            self.update()
        super().leaveEvent(event)
