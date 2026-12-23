"""Shared scroll settings for item views embedded in the island."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QAbstractItemView, QLabel, QSizePolicy, QVBoxLayout, QWidget

from edge_island.core.module_base import IslandModule
from edge_island.core.theme import DEFAULT_THEME


def configure_list_scrolling(view: QAbstractItemView) -> None:
    """Use Qt's native pixel scrolling and keep list content from scrolling sideways."""
    view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    view.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)


class RowLabel(QLabel):
    """Keep the row's actions visible even for long paths and clipboard text."""

    def __init__(self, text: str, *, keep_extension: bool = False) -> None:
        super().__init__()
        self._full_text = text
        self._elide = Qt.TextElideMode.ElideMiddle if keep_extension else Qt.TextElideMode.ElideRight
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setAccessibleName(text)
        self.setText(text)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.setText(self.fontMetrics().elidedText(self._full_text, self._elide, self.contentsRect().width()))


class EmptyMessage(QWidget):
    """An illustrated empty view that leaves the underlying drop target intact."""

    def __init__(self, owner: IslandModule, parent: QWidget) -> None:
        super().__init__(parent)
        self._owner = owner
        self._title = self._detail = ""
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def set_message(self, title: str, detail: str) -> None:
        self._title, self._detail = title, detail
        self.setAccessibleName(title)
        self.setAccessibleDescription(detail)
        self.update()

    def _illustration(self, p: QPainter, first: QColor, second: QColor) -> None:
        # All three drawings use the same 52-pixel canvas.
        gradient = QLinearGradient(-16, -19, 16, 19)
        gradient.setColorAt(0, first.lighter(120))
        gradient.setColorAt(1, second)
        ink = QColor(19, 14, 31, 164)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(second.darker(158))
        if self._owner.id == "file_tray":
            p.drawRoundedRect(QRectF(-22, -12, 44, 29), 5, 5)
            p.drawRoundedRect(QRectF(-22, -17, 21, 15), 4, 4)
            p.setBrush(QColor("#F2FFEA"))
            p.drawRoundedRect(QRectF(-17, -9, 34, 18), 3, 3)
            p.setBrush(gradient)
            p.drawRoundedRect(QRectF(-23, -5, 46, 23), 5, 5)
            p.setPen(QPen(ink, 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(-5, 3, 5, 3)
        elif self._owner.id == "clipboard":
            p.rotate(-8)
            p.drawRoundedRect(QRectF(-16, -19, 32, 39), 5, 5)
            p.rotate(13)
            p.setBrush(gradient)
            p.drawRoundedRect(QRectF(-15, -17, 32, 38), 5, 5)
            p.setBrush(QColor(255, 255, 255, 218))
            p.drawRoundedRect(QRectF(-6, -20, 14, 7), 3, 3)
            p.setPen(QPen(ink, 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.drawPolyline([QPointF(-6, 2), QPointF(-1, 7), QPointF(8, -3)])
        else:
            p.rotate(-14)
            p.drawRoundedRect(QRectF(-20, -17, 34, 36), 5, 5)
            p.rotate(21)
            p.setBrush(gradient)
            paper = QPainterPath()
            paper.addRoundedRect(QRectF(-14, -19, 34, 37), 5, 5)
            p.drawPath(paper)
            p.setPen(QPen(ink, 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            for y, end in ((-7, 12), (0, 12), (7, 4)):
                p.drawLine(-6, y, end, y)

    def paintEvent(self, event) -> None:
        owner = self._owner
        theme = owner.ctx.theme if owner.ctx else None
        data = theme.page_data(owner.id) if theme else DEFAULT_THEME
        pair = theme.page_accents(owner.id) if theme else (data["accent"], data["accent"])
        first, second = map(QColor, pair)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if owner.id == "file_tray":
            edge = QColor(first)
            edge.setAlpha(98)
            p.setPen(QPen(edge, 1, Qt.PenStyle.DashLine))
            edge.setAlpha(10)
            p.setBrush(edge)
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 14, 14)
        show_art = self.height() >= 83
        y = (self.height() - (88 if show_art else 38)) / 2
        if show_art:
            p.save()
            p.translate(self.width()/2, y + 21)
            self._illustration(p, first, second)
            p.restore()
            y += 50
        for text, color, size, weight in (
            (self._title, data["text_primary"], 14, QFont.Weight.DemiBold),
            (self._detail, data["text_secondary"], 12, QFont.Weight.Normal),
        ):
            font = QFont(self.font())
            font.setPixelSize(size)
            font.setWeight(weight)
            p.setFont(font)
            p.setPen(QColor(color))
            text = p.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, self.width()-12)
            p.drawText(QRectF(0, y, self.width(), 19), Qt.AlignmentFlag.AlignCenter, text)
            y += 19


def add_empty_message(view: QAbstractItemView, owner: IslandModule) -> EmptyMessage:
    viewport = view.viewport()
    hint = EmptyMessage(owner, viewport)
    layout = QVBoxLayout(viewport)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(hint)
    return hint
