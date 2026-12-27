"""Page indicators and stacked page transitions."""

from __future__ import annotations

import time

from PySide6.QtCore import QEasingCurve, QRectF, Qt, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent, QPainter, QPaintEvent, QPixmap
from PySide6.QtWidgets import QSizePolicy, QStackedWidget, QWidget

from edge_island.core.theme import THEME_COLORS


class PaginationDotsBar(QWidget):
    """Centered page dots with stable click targets as the selection moves."""

    CELL_SIZE = 24

    page_clicked = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._count = 1
        self._current = 0
        self._active_color = QColor(THEME_COLORS["accent"])
        self._inactive_color = QColor(THEME_COLORS["text_secondary"])
        self._position = 0.0
        self._hover_index = -1
        self._labels: list[str] = []
        self._page_colors: list[QColor] = []
        self.setFixedHeight(self.CELL_SIZE)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAccessibleName("Island pages")

    def set_labels(self, labels: list[str]) -> None:
        self._labels = labels
        self._clear_hover()

    def set_pages(self, count: int, current: int) -> None:
        self._count = max(1, count)
        self._current = max(0, min(current, self._count - 1))
        self.set_position(float(self._current))
        label = self._labels[self._current] if self._current < len(self._labels) else ""
        self.setAccessibleDescription(f"{label} ({self._current + 1} of {self._count})")
        self.setVisible(count > 1)

    def set_position(self, position: float) -> None:
        self._position = position % self._count
        self.update()

    def set_colors(
        self, active: QColor, inactive: QColor, page_colors: list[QColor] | None = None,
    ) -> None:
        self._active_color = active
        self._inactive_color = inactive
        self._page_colors = page_colors or []
        self.update()

    def _dot_rects(self) -> list[QRectF]:
        step = min(self.CELL_SIZE, self.width() / self._count)
        left = (self.width() - step * self._count) / 2.0
        return [QRectF(left + i * step, 0, step, self.height()) for i in range(self._count)]

    def _clear_hover(self) -> None:
        self._hover_index = -1
        self.setToolTip("")
        self.unsetCursor()
        self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        index = next((i for i, r in enumerate(self._dot_rects()) if r.contains(event.position())), -1)
        if index != self._hover_index:
            self._hover_index = index
            label = self._labels[index] if 0 <= index < len(self._labels) else ""
            self.setToolTip(f"{label}   Ctrl+{index+1}" if label and index < 9 else label)
            self.setCursor(Qt.CursorShape.PointingHandCursor if index >= 0 else Qt.CursorShape.ArrowCursor)
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        self._clear_hover()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            for idx, r in enumerate(self._dot_rects()):
                if r.contains(pos):
                    self.page_clicked.emit(idx)
                    event.accept()
                    return
        super().mousePressEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        target = {
            Qt.Key.Key_Left: (self._current - 1) % self._count,
            Qt.Key.Key_Right: (self._current + 1) % self._count,
            Qt.Key.Key_Home: 0,
            Qt.Key.Key_End: self._count - 1,
        }.get(event.key())
        if target is None:
            super().keyPressEvent(event)
            return
        self.page_clicked.emit(target)
        event.accept()

    def paintEvent(self, _event: QPaintEvent) -> None:
        if self._count <= 1:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        for index, cell in enumerate(self._dot_rects()):
            # Follow fractional scroll positions, including the last-to-first wrap.
            distance = abs(index - self._position)
            weight = max(0.0, 1.0 - min(distance, self._count - distance))
            hovered = index == self._hover_index
            size = 3.5 if hovered else 2.5
            radius = min(cell.width() * 0.4, size + (4.0 - size) * weight)
            center = cell.center()
            if self.hasFocus() and index == self._current:
                painter.setOpacity(1.0)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(self._inactive_color)
                painter.drawEllipse(center, radius + 2.5, radius + 2.5)
                painter.setPen(Qt.PenStyle.NoPen)
            painter.setOpacity(1.0 if hovered else 0.60)
            painter.setBrush(self._inactive_color)
            painter.drawEllipse(center, radius, radius)
            if weight:
                color = self._page_colors[index] if index < len(self._page_colors) else self._active_color
                painter.setOpacity(weight)
                painter.setBrush(color)
                painter.drawEllipse(center, radius, radius)


class _SlideOverlay(QWidget):
    """Lightweight temporary painter overlay for crisp vertical page slides."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._old_pix = QPixmap()
        self._new_pix = QPixmap()
        self._direction = 1
        self._progress = 0.0
        self._mode = "slide_fade"
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.hide()

    def start(self, old_pix: QPixmap, new_pix: QPixmap, direction: int) -> None:
        self._old_pix = old_pix
        self._new_pix = new_pix
        self._direction = 1 if direction >= 0 else -1
        self._progress = 0.0
        self.setGeometry(self.parentWidget().rect())
        self.raise_()
        self.show()

    def set_progress(self, t: float) -> None:
        self._progress = max(0.0, min(1.0, t))
        self.update()

    def clear(self) -> None:
        self.hide()
        self._old_pix = QPixmap()
        self._new_pix = QPixmap()

    def set_mode(self, mode: str) -> None:
        self._mode = mode
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        height = self.height()
        if height <= 0:
            return
        p = QPainter(self)
        if self._mode == "fade":
            if not self._old_pix.isNull():
                p.setOpacity(1.0 - self._progress)
                p.drawPixmap(0, 0, self._old_pix)
            if not self._new_pix.isNull():
                p.setOpacity(self._progress)
                p.drawPixmap(0, 0, self._new_pix)
            return

        if self._mode == "shared_axis_y":
            # Short travel keeps text legible even during a quick swipe.
            height = min(44, round(height * 0.25))
        shift = self._progress * float(height)
        old_y = int(round(-self._direction * shift))
        new_y = int(round(self._direction * (float(height) - shift)))
        if not self._old_pix.isNull():
            p.setOpacity(1.0 - self._progress if self._mode in ("slide_fade", "shared_axis_y") else 1.0)
            p.drawPixmap(0, old_y, self._old_pix)
        if not self._new_pix.isNull():
            p.setOpacity(self._progress if self._mode in ("slide_fade", "shared_axis_y") else 1.0)
            p.drawPixmap(0, new_y, self._new_pix)


class SlidingPageStack(QStackedWidget):
    """QStackedWidget supporting vertical slide transitions."""

    frame_sampled = Signal(float)
    page_position_changed = Signal(float)
    transition_completed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._overlay = _SlideOverlay(self)
        self._last_frame_at: float | None = None
        self._slide_anim = QVariantAnimation(self)
        self._slide_anim.setDuration(180)
        self._slide_anim.setStartValue(0.0)
        self._slide_anim.setEndValue(1.0)
        self._slide_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._slide_anim.valueChanged.connect(self._on_animation_frame)
        self._slide_anim.finished.connect(self._on_animation_finished)
        self._mode = "slide_fade"
        self._motion_pair: tuple[int, int] | None = None
        self._slide_from = 0
        self._slide_to = 0
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)

    def configure_transition(self, mode: str, duration_ms: int) -> None:
        self._mode = mode if mode in ("shared_axis_y", "slide_fade", "slide", "fade", "none") else "shared_axis_y"
        self._slide_anim.setDuration(max(1, int(duration_ms)))
        if self._mode == "none":
            self.clear_motion_frame()

    def _on_animation_frame(self, value) -> None:
        now = time.monotonic()
        if self._last_frame_at is not None:
            self.frame_sampled.emit((now - self._last_frame_at) * 1000.0)
        self._last_frame_at = now
        self._overlay.set_progress(float(value))
        self.page_position_changed.emit(self._slide_from + (self._slide_to - self._slide_from) * float(value))

    def _on_animation_finished(self) -> None:
        self._last_frame_at = None
        self.clear_motion_frame()
        self.transition_completed.emit()

    def slide_to(self, target_idx: int, direction: int = 1) -> None:
        cur_idx = self.currentIndex()
        if target_idx == cur_idx or target_idx < 0 or target_idx >= self.count():
            return
        self.clear_motion_frame()
        if self._mode == "none" or self.width() <= 10 or not self.isVisible():
            self.setCurrentIndex(target_idx)
            return
        old_w = self.currentWidget()
        new_w = self.widget(target_idx)
        old_pix = old_w.grab() if old_w is not None else QPixmap()
        self.setCurrentIndex(target_idx)
        if new_w is not None:
            new_w.resize(self.size())
        new_pix = new_w.grab() if new_w is not None else QPixmap()
        if old_pix.isNull() or new_pix.isNull():
            return
        self._slide_from, self._slide_to = cur_idx, target_idx
        if abs(target_idx - cur_idx) == self.count() - 1 and (target_idx - cur_idx) * direction < 0:
            self._slide_to = cur_idx + direction
        new_w.hide()
        self._overlay.start(old_pix, new_pix, direction)
        self._overlay.set_mode(self._mode)
        self._last_frame_at = time.monotonic()
        self._slide_anim.start()

    def set_motion_frame(
        self,
        old_idx: int,
        new_idx: int,
        old_pix: QPixmap,
        new_pix: QPixmap,
        progress: float,
        direction: int,
        mode: str,
    ) -> None:
        pair = (old_idx, new_idx)
        if mode == "none":
            self._overlay.hide()
            self._motion_pair = pair
            return
        if pair != self._motion_pair:
            self._slide_anim.stop()
            self.currentWidget().hide()
            self._overlay.start(old_pix, new_pix, direction)
            self._motion_pair = pair
        self._overlay._direction = 1 if direction >= 0 else -1
        self._overlay.set_mode(mode)
        self._overlay.set_progress(progress)

    def finish_motion(self, target_idx: int) -> None:
        self.setCurrentIndex(target_idx)
        self.clear_motion_frame()

    def clear_motion_frame(self) -> None:
        self._slide_anim.stop()
        self._motion_pair = None
        self._overlay.clear()
        if self.currentWidget() is not None:
            self.currentWidget().show()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._overlay.isVisible():
            self._overlay.setGeometry(self.rect())
