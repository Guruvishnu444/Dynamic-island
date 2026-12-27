"""Playback buttons, timeline, spectrum and scrolling labels."""

from __future__ import annotations

import time
from typing import Any

from PySide6.QtCore import QEasingCurve, QRectF, QSize, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QColor, QMouseEvent, QImage, QLinearGradient, QPainter, QPalette, QPen
from PySide6.QtWidgets import QLabel, QPushButton, QStyle, QStyleOptionButton, QSlider, QWidget

from edge_island.core.theme import THEME_COLORS, qcolor_from_hex
from edge_island.modules.media_art import elide_text, marquee_offset


class _MusicSpectrumWidget(QWidget):
    """Compact mirrored spectrum that uses loopback bins when opted in."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._levels = [0.05] * 24
        self._color = qcolor_from_hex(THEME_COLORS["accent"])
        self.end_color = QColor(self._color)
        self._active = False
        self.setMinimumWidth(72)
        self.setMaximumWidth(104)
        self.setFixedHeight(54)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def sizeHint(self) -> QSize:
        return QSize(104, 54)

    def set_levels(self, levels: list[float], color: str, active: bool) -> None:
        self._levels = [max(0.035, min(1.0, float(value))) for value in levels[:24]]
        self._levels.extend([0.035] * (24 - len(self._levels)))
        self._color = QColor(color)
        self._active = bool(active)
        self.update()

    def paintEvent(self, _event: Any) -> None:
        width = self.width()
        height = self.height()
        if width <= 0 or height <= 0:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        count = len(self._levels)
        gap = min(2.0, width / (count * 2.0))
        bar_width = max(1.5, (width - gap * (count - 1)) / count)
        center_y = height / 2.0
        maximum_bar = height * 0.78

        baseline = QColor(self._color)
        baseline.setAlpha(28 if self._active else 14)
        painter.setPen(QPen(baseline, 1.0))
        painter.drawLine(0, round(center_y), width, round(center_y))

        start = QColor(self._color)
        end = QColor(self.end_color)
        start.setAlpha(219 if self._active else 62)
        end.setAlpha(232 if self._active else 76)
        gradient = QLinearGradient(0.0, 0.0, float(width), 0.0)
        gradient.setColorAt(0.0, start)
        gradient.setColorAt(0.48, start.lighter(120))
        gradient.setColorAt(1.0, end)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(gradient)

        for index, level in enumerate(self._levels):
            bar_height = max(3.0, maximum_bar * level)
            x = index * (bar_width + gap)
            rect = QRectF(x, center_y - bar_height / 2.0, bar_width, bar_height)
            painter.drawRoundedRect(rect, bar_width / 2.0, bar_width / 2.0)


class _ProgressSlider(QSlider):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setFixedHeight(20)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("Playback position")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._track = QColor()
        self._accent = QColor()
        self._end_color = QColor()
        self._hovered = False
        self._dragging = False

    def set_theme_colors(self, track: str, accent: str, end: str) -> None:
        self._track = qcolor_from_hex(track)
        self._accent = qcolor_from_hex(accent)
        self._end_color = qcolor_from_hex(end)
        self.update()

    def _value_from_x(self, x: float) -> int:
        inset = 7.0
        span = max(1.0, self.width() - inset * 2)
        ratio = max(0.0, min(1.0, (x - inset) / span))
        return round(self.minimum() + ratio * (self.maximum() - self.minimum()))

    def enterEvent(self, event: Any) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: Any) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self._dragging = True
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.setSliderDown(True)
            self.setValue(self._value_from_x(event.position().x()))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging:
            self.setValue(self._value_from_x(event.position().x()))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self.setValue(self._value_from_x(event.position().x()))
            self._dragging = False
            self.setSliderDown(False)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: Any) -> None:
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Home,
                           Qt.Key.Key_End, Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
            self.setSliderDown(True)
            super().keyPressEvent(event)
            self.setSliderDown(False)
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        inset = 7.0
        center_y = self.height() / 2.0
        thickness = 6.0 if self._hovered or self._dragging else 4.0
        track = QRectF(inset, center_y - thickness / 2, max(1.0, self.width() - 2 * inset), thickness)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._track)
        painter.drawRoundedRect(track, 2.0, 2.0)

        value_range = max(1, self.maximum() - self.minimum())
        ratio = max(0.0, min(1.0, (self.value() - self.minimum()) / value_range))
        head_x = track.left() + ratio * track.width()
        fill = QRectF(track.left(), track.top(), max(0.0, head_x - track.left()), track.height())
        gradient = QLinearGradient(track.left(), 0, max(track.left()+1, head_x), 0)
        gradient.setColorAt(0, self._accent)
        gradient.setColorAt(1, self._end_color)
        painter.setBrush(gradient if self.isEnabled() else self.palette().color(QPalette.ColorRole.Mid))
        painter.drawRoundedRect(fill, 2.0, 2.0)

        radius = 6.0 if self._hovered or self._dragging else 4.5
        painter.setBrush(self._end_color if self.isEnabled() else self.palette().color(QPalette.ColorRole.Mid))
        if self.hasFocus():
            painter.setPen(QPen(qcolor_from_hex(THEME_COLORS["text_primary"]), 1.0))
        painter.drawEllipse(QRectF(head_x - radius, center_y - radius, radius * 2, radius * 2))


class _FeedbackButton(QPushButton):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("transport", True)
        self.setProperty("primary", False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._press_scale = 1.0
        self._animations_enabled = True
        self._press_animation = QVariantAnimation(self)
        self._press_animation.valueChanged.connect(self._set_press_scale)
        self.pressed.connect(lambda: self._animate_press_scale(0.89))
        self.released.connect(lambda: self._animate_press_scale(1.0))

    def set_animations_enabled(self, enabled: bool) -> None:
        self._animations_enabled = bool(enabled)
        if not self._animations_enabled:
            self._press_animation.stop()
            self._press_scale = 1.0
            self.update()

    def _animate_press_scale(self, target: float) -> None:
        if not self._animations_enabled:
            self._press_scale = 1.0
            self.update()
            return
        self._press_animation.stop()
        self._press_animation.setStartValue(self._press_scale)
        self._press_animation.setEndValue(target)
        pressed = target < self._press_scale
        self._press_animation.setDuration(70 if pressed else 140)
        self._press_animation.setEasingCurve(
            QEasingCurve.Type.OutCubic if pressed else QEasingCurve.Type.OutBack
        )
        self._press_animation.start()

    def _set_press_scale(self, value: Any) -> None:
        self._press_scale = float(value)
        self.update()

    def paintEvent(self, _event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.translate(self.width() / 2.0, self.height() / 2.0)
        painter.scale(self._press_scale, self._press_scale)
        painter.translate(-self.width() / 2.0, -self.height() / 2.0)
        option = QStyleOptionButton()
        self.initStyleOption(option)
        self.style().drawControl(QStyle.ControlElement.CE_PushButton, option, painter, self)


class _MarqueeLabel(QLabel):
    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full_text = text
        self._active = False
        self._slide_offset = 0.0
        self._started_mono = time.monotonic()
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self.update)

    def set_marquee_text(self, text: str) -> None:
        if text != self._full_text:
            self._full_text = text
            self._started_mono = time.monotonic()
        super().setText(text)
        self._sync_timer()
        self.update()

    def set_active(self, active: bool) -> None:
        if self._active == active:
            return
        self._active = bool(active)
        self._sync_timer()
        self.update()

    def set_slide_offset(self, offset: float) -> None:
        self._slide_offset = float(offset)
        self.update()

    def _sync_timer(self) -> None:
        overflows = self.fontMetrics().horizontalAdvance(self._full_text) > self.width()
        if self._active and overflows and not self._timer.isActive():
            self._started_mono = time.monotonic()
            self._timer.start()
        elif (not self._active or not overflows) and self._timer.isActive():
            self._timer.stop()

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        self._sync_timer()

    def paintEvent(self, _event: Any) -> None:
        if not self._full_text or self.width() <= 0 or self.height() <= 0:
            return
        metrics = self.fontMetrics()
        text_width = metrics.horizontalAdvance(self._full_text)
        overflow = text_width > self.width()
        if not overflow or not self._active:
            direction = self.layoutDirection()
            display = elide_text(self._full_text, metrics, self.width(), direction)
            painter = QPainter(self)
            painter.setFont(self.font())
            painter.setPen(self.palette().color(QPalette.ColorRole.WindowText))
            painter.translate(self._slide_offset, 0.0)
            painter.drawText(
                self.rect(),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                display,
            )
            return

        dpr = self.devicePixelRatioF()
        layer = QImage(self.size() * dpr, QImage.Format.Format_ARGB32_Premultiplied)
        layer.setDevicePixelRatio(dpr)
        layer.fill(Qt.GlobalColor.transparent)
        painter = QPainter(layer)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setFont(self.font())
        painter.setPen(self.palette().color(QPalette.ColorRole.WindowText))
        painter.translate(self._slide_offset, 0.0)
        baseline = (self.height() + metrics.ascent() - metrics.descent()) / 2
        gap = 36.0
        offset = marquee_offset(time.monotonic() - self._started_mono, text_width, self.width(), gap_px=gap)
        if self.layoutDirection() == Qt.LayoutDirection.RightToLeft:
            first_x = self.width() - text_width + offset
            painter.drawText(first_x, baseline, self._full_text)
            painter.drawText(first_x - text_width - gap, baseline, self._full_text)
        else:
            first_x = -offset
            painter.drawText(first_x, baseline, self._full_text)
            painter.drawText(first_x + text_width + gap, baseline, self._full_text)
        painter.end()

        mask = QLinearGradient(0, 0, self.width(), 0)
        mask.setColorAt(0.0, qcolor_from_hex(THEME_COLORS["transparent"]))
        mask.setColorAt(0.08, qcolor_from_hex(THEME_COLORS["mask_black"]))
        mask.setColorAt(0.92, qcolor_from_hex(THEME_COLORS["mask_black"]))
        mask.setColorAt(1.0, qcolor_from_hex(THEME_COLORS["transparent"]))
        mask_painter = QPainter(layer)
        mask_painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        mask_painter.fillRect(layer.rect(), mask)
        mask_painter.end()
        target = QPainter(self)
        target.drawImage(0, 0, layer)
