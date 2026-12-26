"""Shared scroll settings for item views embedded in the island."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QAbstractItemView, QLabel, QSizePolicy, QVBoxLayout, QWidget

from edge_island.core.module_base import IslandModule
from edge_island.core.theme import DEFAULT_THEME
from edge_island.ui.widgets.icons import make_pixmap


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

    def paintEvent(self, event) -> None:
        owner = self._owner
        theme = owner.ctx.theme if owner.ctx else None
        data = theme.page_data(owner.id) if theme else DEFAULT_THEME
        first = QColor(data["accent"])
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if owner.id == "file_tray":
            edge = QColor(first)
            edge.setAlpha(98)
            p.setPen(QPen(edge, 1, Qt.PenStyle.DashLine))
            edge.setAlpha(10)
            p.setBrush(edge)
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 14, 14)
        show_art = self.height() >= 74
        y = (self.height() - (72 if show_art else 38)) / 2
        if show_art:
            icon = {"sticky_notes": "pages", "file_tray": "folder", "clipboard": "clipboard"}[owner.id]
            p.drawPixmap(round(self.width() / 2 - 14), round(y), make_pixmap(icon, first, 28))
            y += 34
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
