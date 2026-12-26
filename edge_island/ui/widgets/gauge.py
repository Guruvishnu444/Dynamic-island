"""Circular progress controls for countdowns and system measurements."""

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import QProgressBar, QSizePolicy

from edge_island.core.module_base import IslandModule
from edge_island.core.theme import DEFAULT_THEME, blend_color
from edge_island.ui.widgets.icons import make_pixmap


class RingGauge(QProgressBar):
    """Retain the native progress range, value, and accessibility semantics."""

    def __init__(self, owner: IslandModule, caption: str = "") -> None:
        super().__init__()
        self._owner = owner
        self._caption = caption
        self.setAccessibleName(caption or "Elapsed time")
        self.setTextVisible(False)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setRange(0, 100)
        self.setValue(0)

    def sizeHint(self) -> QSize:
        return QSize(104, 104) if self._caption else QSize(68, 68)

    def minimumSizeHint(self) -> QSize:
        return QSize(76, 76) if self._caption else QSize(48, 48)

    def paintEvent(self, event) -> None:
        theme = self._owner.ctx.theme if self._owner.ctx else None
        data = theme.data if theme else DEFAULT_THEME
        colors = theme.page_accents(self._owner.id) if theme else (data["accent"], data["accent"])
        start, end = map(QColor, colors)
        if self._caption == "RAM":
            start, end = end, start
        elif self._caption == "Disk":
            start = blend_color(start, QColor("white"), 0.4)
        if self._caption and self.value() > 90:
            start = end = QColor(data["danger"])

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        center = QRectF(self.rect()).center()
        size = min(self.width(), self.height(), self.sizeHint().height()) - 11
        ring = QRectF(0, 0, size, size)
        ring.moveCenter(center)
        width = 5.0 if self._caption else 3.5
        track = QColor(start)
        track.setAlpha(40)
        start_angle, sweep = (222, 264) if self._caption else (90, 360)
        painter.setPen(QPen(track, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawArc(ring, start_angle * 16, -sweep * 16)
        fraction = (self.value() - self.minimum()) / max(1, self.maximum() - self.minimum())
        if not self._caption:
            fraction = 1.0 - fraction
        gradient = QLinearGradient(ring.topLeft(), ring.bottomRight())
        gradient.setColorAt(0, start)
        gradient.setColorAt(1, end)
        painter.setPen(QPen(QBrush(gradient), width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        if fraction > 0:
            painter.drawArc(ring, start_angle * 16, -round(sweep * 16 * fraction))
        if not self._caption:
            painter.drawPixmap(round(center.x() - 12), round(center.y() - 12), make_pixmap("timer", start, 24))
            return
        font = QFont(self.font())
        font.setWeight(QFont.Weight.DemiBold)
        font.setPixelSize(min(23, round(size * 0.25)))
        painter.setFont(font)
        painter.setPen(QColor(data["text_primary"]))
        painter.drawText(ring.translated(0, -4), Qt.AlignmentFlag.AlignCenter, f"{self.value()}%")
        font.setPixelSize(11)
        painter.setFont(font)
        painter.setPen(start)
        painter.drawText(ring.translated(0, 18), Qt.AlignmentFlag.AlignCenter, self._caption.upper())
