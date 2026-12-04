"""Mascot module (disabled by default): animated eyes following cursor and reacting to music."""

from __future__ import annotations

import math
from typing import Any, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPaintEvent
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from edge_island.core.module_base import IslandModule, ModuleContext
from edge_island.core.winutil import get_cursor_pos


class _MascotEyesWidget(QWidget):
    """Compact animated eyes widget that tracks cursor & music playback."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(40, 20)
        self._dx: float = 0.0
        self._dy: float = 0.0
        self._is_playing: bool = False
        self._blink: bool = False
        self._bounce_phase: float = 0.0
        self._eye_color = QColor("#5B8CFF")

    def set_eye_color(self, color: QColor) -> None:
        self._eye_color = color
        self.update()

    def set_playing(self, playing: bool) -> None:
        self._is_playing = playing
        self.update()

    def set_gaze(self, dx: float, dy: float) -> None:
        if abs(dx - self._dx) > 0.03 or abs(dy - self._dy) > 0.03:
            self._dx = dx
            self._dy = dy
            self.update()

    def step_animation(self) -> None:
        if self._is_playing:
            self._bounce_phase = (self._bounce_phase + 0.35) % (math.pi * 2)
            self.update()

    def trigger_blink(self, closed: bool) -> None:
        self._blink = closed
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)

        bounce_y = math.sin(self._bounce_phase) * 1.4 if self._is_playing else 0.0
        eye_h = 2.0 if self._blink else (11.0 if self._is_playing else 9.0)

        for cx in (11.0, 29.0):
            cy = 10.0 + bounce_y
            p.setBrush(QColor("#F4F6FB"))
            p.drawRoundedRect(cx - 6.0, cy - eye_h / 2.0, 12.0, eye_h, 5.0, 5.0)
            if not self._blink:
                p.setBrush(self._eye_color)
                px = cx + self._dx * 2.8 - 2.5
                py = cy + self._dy * 2.0 - 2.5
                p.drawEllipse(px, py, 5.0, 5.0)


class MascotModule(IslandModule):
    id = "mascot"
    name = "Mascot Eyes"
    description = "Animated eyes on the idle pill that follow your cursor and bounce to music."
    priority = 15
    default_enabled = False

    def __init__(self) -> None:
        super().__init__()
        self._eyes: Optional[_MascotEyesWidget] = None
        self._expanded: Optional[QWidget] = None
        self._timer = QTimer()
        self._timer.setInterval(65)
        self._timer.timeout.connect(self._tick)

        self._blink_timer = QTimer()
        self._blink_timer.setInterval(4200)
        self._blink_timer.timeout.connect(self._do_blink)

        self._visible = True

    def start(self, ctx: ModuleContext) -> None:
        self.ctx = ctx
        self._eyes = _MascotEyesWidget()
        self._apply_color()
        if ctx.island_window is not None:
            ctx.island_window.set_idle_accessory(self._eyes)

        ctx.event_bus.subscribe("media_updated", self._on_media_updated)
        ctx.event_bus.subscribe("media_tint_changed", self._on_tint_changed)
        ctx.event_bus.subscribe("island_state_changed", self._on_state_changed)
        ctx.event_bus.subscribe("island_paused", self._on_paused)
        self._sync_timers()

    def stop(self) -> None:
        self._timer.stop()
        self._blink_timer.stop()
        if self.ctx:
            self.ctx.event_bus.unsubscribe("media_updated", self._on_media_updated)
            self.ctx.event_bus.unsubscribe("media_tint_changed", self._on_tint_changed)
            self.ctx.event_bus.unsubscribe("island_state_changed", self._on_state_changed)
            self.ctx.event_bus.unsubscribe("island_paused", self._on_paused)
            if self.ctx.island_window is not None:
                self.ctx.island_window.set_idle_accessory(None)
        self._eyes = None

    def expanded_view(self) -> Optional[QWidget]:
        if self._expanded is None:
            w = QWidget()
            lay = QVBoxLayout(w)
            lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl = QLabel("Mascot Eyes active on the idle pill.\nTracks cursor and dances while music plays.")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setWordWrap(True)
            lay.addWidget(lbl)
            self._expanded = w
        return self._expanded

    def _apply_color(self) -> None:
        if not self._eyes or not self.ctx:
            return
        override = str(self.settings().get("eye_color", "")).strip()
        c = QColor(override) if override else self.ctx.theme.color("accent")
        self._eyes.set_eye_color(c)

    def _on_media_updated(self, _event: str, snap: Any) -> None:
        if self._eyes:
            self._eyes.set_playing(bool(getattr(snap, "is_playing", False)))

    def _on_tint_changed(self, _event: str, color_hex: Any) -> None:
        if self._eyes and isinstance(color_hex, str) and color_hex and not self.settings().get("eye_color"):
            self._eyes.set_eye_color(QColor(color_hex))

    def _on_state_changed(self, _event: str, state: Any) -> None:
        self._visible = state == "idle"
        self._sync_timers()

    def _on_paused(self, _event: str, paused: Any) -> None:
        self._visible = not bool(paused)
        self._sync_timers()

    def _sync_timers(self) -> None:
        if self._visible and self._eyes is not None:
            if not self._timer.isActive():
                self._timer.start()
            if not self._blink_timer.isActive():
                self._blink_timer.start()
        else:
            self._timer.stop()
            self._blink_timer.stop()

    def _tick(self) -> None:
        if self._eyes is None or not self._eyes.isVisible():
            return
        cx, cy = get_cursor_pos()
        top_left = self._eyes.mapToGlobal(self._eyes.rect().center())
        dx = cx - top_left.x()
        dy = cy - top_left.y()
        dist = max(1.0, math.hypot(dx, dy))
        scale = min(1.0, dist / 260.0)
        self._eyes.set_gaze((dx / dist) * scale, (dy / dist) * scale)
        self._eyes.step_animation()

    def _do_blink(self) -> None:
        if self._eyes is None or not self._eyes.isVisible():
            return
        self._eyes.trigger_blink(True)
        QTimer.singleShot(130, lambda: self._eyes.trigger_blink(False) if self._eyes else None)
