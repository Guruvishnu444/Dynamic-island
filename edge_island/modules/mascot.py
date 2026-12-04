"""Expressive round buddy character on the left side of the floating island."""

from __future__ import annotations

import math
import random
from typing import Any, Optional

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QCursor,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import QWidget

from edge_island.core.module_base import IslandModule, ModuleContext


class MascotBuddyWidget(QWidget):
    """Small dark round character with bright expressive eyes that reacts subtly."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._size_px = 22
        self.setFixedSize(self._size_px, self._size_px)
        self.setToolTip("Edge Island Buddy")

        self._accent = QColor("#5B8CFF")
        self._eye_override: Optional[QColor] = None
        self._is_light_theme = False
        self._island_state = "idle"

        # Current and target animated state
        self._gaze_x = 0.25
        self._gaze_y = -0.18
        self._target_gaze_x = 0.25
        self._target_gaze_y = -0.18

        self._blink = 0.0
        self._target_blink = 0.0

        self._happy = 0.0
        self._target_happy = 0.0

        self._bounce = 0.0
        self._bounce_vel = 0.0
        self._playing = False

    def set_island_state(self, state: str) -> None:
        self._island_state = state
        px = 22 if state == "idle" else 24
        if px != self._size_px:
            self._size_px = px
            self.setFixedSize(px, px)
            self.update()

    def set_theme_colors(self, accent: QColor, is_light: bool) -> None:
        self._accent = accent
        self._is_light_theme = is_light
        self.update()

    def set_eye_override(self, color: Optional[QColor]) -> None:
        self._eye_override = color
        self.update()

    def set_playing(self, playing: bool) -> None:
        if playing != self._playing:
            self._playing = playing
            self.update()

    def set_target_gaze(self, gx: float, gy: float) -> None:
        self._target_gaze_x = max(-1.0, min(1.0, gx))
        self._target_gaze_y = max(-1.0, min(1.0, gy))

    def set_target_blink(self, amount: float) -> None:
        self._target_blink = max(0.0, min(1.0, amount))

    def set_target_happy(self, amount: float, pop: bool = False) -> None:
        self._target_happy = max(0.0, min(1.0, amount))
        if pop:
            self._bounce_vel = 0.42

    def step(self) -> bool:
        """Advance smooth interpolation by one frame; return True if still animating."""
        changed = False

        for attr, target_attr, speed in (
            ("_gaze_x", "_target_gaze_x", 0.24),
            ("_gaze_y", "_target_gaze_y", 0.24),
            ("_blink", "_target_blink", 0.48),
            ("_happy", "_target_happy", 0.22),
        ):
            cur = getattr(self, attr)
            tgt = getattr(self, target_attr)
            diff = tgt - cur
            if abs(diff) > 0.01:
                setattr(self, attr, cur + diff * speed)
                changed = True
            elif cur != tgt:
                setattr(self, attr, tgt)
                changed = True

        # Subtle spring bounce when excited/expanded
        if abs(self._bounce) > 0.005 or abs(self._bounce_vel) > 0.005:
            self._bounce_vel += -0.28 * self._bounce
            self._bounce_vel *= 0.72
            self._bounce += self._bounce_vel
            changed = True
        elif self._bounce != 0.0:
            self._bounce = 0.0
            self._bounce_vel = 0.0
            changed = True

        if changed:
            self.update()
        return changed

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        s = float(min(self.width(), self.height()))
        pad = 1.5
        d = s - pad * 2.0
        cx = s / 2.0
        cy = s / 2.0 - self._bounce * (s * 0.10)
        r = d / 2.0
        face_rect = QRectF(cx - r, cy - r, d, d)

        # Subtle dark spherical body with soft top-left specular shading
        grad = QRadialGradient(
            QPointF(cx - r * 0.34, cy - r * 0.36),
            r * 1.45,
        )
        grad.setColorAt(0.0, QColor("#293040"))
        grad.setColorAt(0.45, QColor("#12151E"))
        grad.setColorAt(1.0, QColor("#07080C"))

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(grad)
        p.drawEllipse(face_rect)

        # Crisp rim so the dark sphere stays defined on both dark and light pills
        rim_color = QColor("#222836") if self._is_light_theme else QColor("#39435A")
        if self._happy > 0.15:
            rim_color = self._blend(rim_color, self._accent, 0.45 * self._happy)
        p.setPen(QPen(rim_color, 1.05))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(face_rect)

        # Bright expressive eyes positioned with subtle 2.5D spherical offset
        eye_color = self._eye_override or QColor("#F5F8FF")
        glow_color = QColor(self._accent)
        glow_color.setAlpha(int(65 + 55 * self._happy))

        eye_center_x = cx + self._gaze_x * (r * 0.36)
        eye_center_y = cy + self._gaze_y * (r * 0.30)
        tilt_deg = self._gaze_x * 11.0

        p.save()
        p.translate(eye_center_x, eye_center_y)
        p.rotate(tilt_deg)

        spacing = r * 0.56
        eye_w = max(2.2, r * 0.30)
        base_h = max(3.6, r * 0.58)
        eye_h = max(1.3, base_h * (1.0 - self._blink * 0.84) * (1.0 + self._happy * 0.14))

        for side in (-1.0, 1.0):
            # Perspective foreshortening on the outer eye when glancing sideways
            side_scale = 1.0 - max(0.0, side * self._gaze_x) * 0.16
            ew = eye_w * side_scale
            ex = side * (spacing * 0.5) - ew / 2.0
            ey = -eye_h / 2.0

            if self._happy > 0.25 and self._blink < 0.4:
                # Playful curved bright arch eye when delighted/expanded
                arch_w = ew * 1.45
                arch_h = eye_h * 0.72
                path = QPainterPath()
                ax = side * (spacing * 0.5) - arch_w / 2.0
                ay = -arch_h * 0.15
                path.moveTo(ax, ay + arch_h * 0.55)
                path.quadTo(ax + arch_w / 2.0, ay - arch_h * 0.65, ax + arch_w, ay + arch_h * 0.55)
                p.setPen(QPen(glow_color, ew * 1.35, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawPath(path)
                p.setPen(QPen(eye_color, max(1.8, ew * 0.85), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawPath(path)
            else:
                # Soft eye halo + bright rounded capsule
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(glow_color)
                p.drawRoundedRect(
                    QRectF(ex - 0.8, ey - 0.8, ew + 1.6, eye_h + 1.6),
                    (ew + 1.6) / 2.0,
                    (ew + 1.6) / 2.0,
                )
                p.setBrush(eye_color)
                p.drawRoundedRect(
                    QRectF(ex, ey, ew, eye_h),
                    ew / 2.0,
                    ew / 2.0,
                )

        p.restore()

    @staticmethod
    def _blend(c1: QColor, c2: QColor, t: float) -> QColor:
        t = max(0.0, min(1.0, t))
        return QColor(
            int(c1.red() * (1 - t) + c2.red() * t),
            int(c1.green() * (1 - t) + c2.green() * t),
            int(c1.blue() * (1 - t) + c2.blue() * t),
            int(c1.alpha() * (1 - t) + c2.alpha() * t),
        )


class MascotModule(IslandModule):
    id = "mascot"
    name = "Island Buddy"
    description = "Small round character on the left side of the island that blinks, tracks hover, and reacts."
    priority = 15
    default_enabled = True

    def __init__(self) -> None:
        super().__init__()
        self._buddy: Optional[MascotBuddyWidget] = None

        self._anim_timer = QTimer()
        self._anim_timer.setInterval(33)
        self._anim_timer.timeout.connect(self._on_anim_tick)

        self._ambient_timer = QTimer()
        self._ambient_timer.setSingleShot(True)
        self._ambient_timer.timeout.connect(self._on_ambient_tick)

        self._happy_reset_timer = QTimer()
        self._happy_reset_timer.setSingleShot(True)
        self._happy_reset_timer.timeout.connect(self._end_happy)

        self._hovered = False
        self._paused = False
        self._tucked = False
        self._island_state = "idle"

    def start(self, ctx: ModuleContext) -> None:
        self.ctx = ctx
        self._buddy = MascotBuddyWidget()
        self._apply_theme_and_settings()

        if ctx.island_window is not None:
            ctx.island_window.set_mascot_widget(self._buddy)
            self._tucked = bool(getattr(ctx.island_window, "_edge_tucked", False))
            self._island_state = ctx.island_window.state.value

        ctx.event_bus.subscribe("theme_reloaded", self._on_theme_reloaded)
        ctx.event_bus.subscribe("media_updated", self._on_media_updated)
        ctx.event_bus.subscribe("media_tint_changed", self._on_tint_changed)
        ctx.event_bus.subscribe("island_state_changed", self._on_state_changed)
        ctx.event_bus.subscribe("island_edge_tucked", self._on_edge_tucked)
        ctx.event_bus.subscribe("island_hover_changed", self._on_hover_changed)
        ctx.event_bus.subscribe("island_interacted", self._on_interacted)
        ctx.event_bus.subscribe("island_paused", self._on_paused)
        self._sync_activity()

    def stop(self) -> None:
        self._anim_timer.stop()
        self._ambient_timer.stop()
        self._happy_reset_timer.stop()
        if self.ctx:
            for ev, cb in (
                ("theme_reloaded", self._on_theme_reloaded),
                ("media_updated", self._on_media_updated),
                ("media_tint_changed", self._on_tint_changed),
                ("island_state_changed", self._on_state_changed),
                ("island_edge_tucked", self._on_edge_tucked),
                ("island_hover_changed", self._on_hover_changed),
                ("island_interacted", self._on_interacted),
                ("island_paused", self._on_paused),
            ):
                self.ctx.event_bus.unsubscribe(ev, cb)
            if self.ctx.island_window is not None:
                self.ctx.island_window.set_mascot_widget(None)
        self._buddy = None

    def on_event(self, event: str, _data: Any) -> None:
        if event == "config_reloaded":
            self._apply_theme_and_settings()

    def _apply_theme_and_settings(self) -> None:
        if not self._buddy or not self.ctx:
            return
        accent = self.ctx.theme.color("accent")
        self._buddy.set_theme_colors(accent, self.ctx.theme.is_light())
        override = str(self.settings().get("eye_color", "")).strip()
        self._buddy.set_eye_override(QColor(override) if override else None)

    def _on_theme_reloaded(self, _event: str, _data: Any) -> None:
        self._apply_theme_and_settings()

    def _on_media_updated(self, _event: str, snap: Any) -> None:
        if self._buddy:
            self._buddy.set_playing(bool(getattr(snap, "is_playing", False)))

    def _on_tint_changed(self, _event: str, color_hex: Any) -> None:
        if self._buddy and self.ctx:
            if isinstance(color_hex, str) and color_hex:
                self._buddy.set_theme_colors(QColor(color_hex), self.ctx.theme.is_light())
            else:
                self._buddy.set_theme_colors(self.ctx.theme.color("accent"), self.ctx.theme.is_light())

    def _on_state_changed(self, _event: str, state: Any) -> None:
        prev = self._island_state
        self._island_state = str(state)
        if self._buddy:
            self._buddy.set_island_state(self._island_state)
        if self._island_state == "expanded" and prev != "expanded":
            self._trigger_happy(1150, pop=True)
        elif self._island_state == "compact" and prev == "idle":
            self._trigger_happy(750, pop=True)
        self._sync_activity()

    def _on_edge_tucked(self, _event: str, tucked: Any) -> None:
        self._tucked = bool(tucked)
        if not self._tucked:
            self._trigger_blink()
        self._sync_activity()

    def _on_hover_changed(self, _event: str, hovered: Any) -> None:
        self._hovered = bool(hovered)
        if self._hovered:
            self._update_cursor_gaze()
            if not self._anim_timer.isActive():
                self._anim_timer.start()
        else:
            if self._buddy:
                self._buddy.set_target_gaze(0.25, -0.18)
                self._kick_anim()

    def _on_interacted(self, _event: str, _kind: Any) -> None:
        self._trigger_happy(800, pop=True)

    def _on_paused(self, _event: str, paused: Any) -> None:
        self._paused = bool(paused)
        self._sync_activity()

    def _is_alive_on_screen(self) -> bool:
        return (
            self._buddy is not None
            and not self._paused
            and not self._tucked
            and self._island_state != "hidden"
        )

    def _sync_activity(self) -> None:
        if not self._is_alive_on_screen():
            self._anim_timer.stop()
            self._ambient_timer.stop()
            self._happy_reset_timer.stop()
            return
        if not self._ambient_timer.isActive():
            self._ambient_timer.start(random.randint(2200, 4200))

    def _kick_anim(self) -> None:
        if self._is_alive_on_screen() and not self._anim_timer.isActive():
            self._anim_timer.start()

    def _update_cursor_gaze(self) -> None:
        if not self._buddy or not self._buddy.isVisible():
            return
        cur = QCursor.pos()
        center = self._buddy.mapToGlobal(self._buddy.rect().center())
        dx = float(cur.x() - center.x())
        dy = float(cur.y() - center.y())
        dist = max(1.0, math.hypot(dx, dy))
        scale = min(1.0, dist / 180.0)
        self._buddy.set_target_gaze((dx / dist) * scale, (dy / dist) * scale)

    def _on_anim_tick(self) -> None:
        if not self._is_alive_on_screen() or self._buddy is None:
            self._anim_timer.stop()
            return
        if self._hovered:
            self._update_cursor_gaze()
        still_moving = self._buddy.step()
        if not still_moving and not self._hovered:
            self._anim_timer.stop()

    def _on_ambient_tick(self) -> None:
        if not self._is_alive_on_screen() or self._buddy is None:
            return
        if not self._hovered:
            if random.random() < 0.65:
                self._trigger_blink()
            else:
                # Subtle curious glance
                gx = random.uniform(-0.55, 0.55)
                gy = random.uniform(-0.35, 0.20)
                self._buddy.set_target_gaze(gx, gy)
                self._kick_anim()
        self._ambient_timer.start(random.randint(2400, 4600))

    def _trigger_blink(self) -> None:
        if not self._buddy or not self._is_alive_on_screen():
            return
        self._buddy.set_target_blink(1.0)
        self._kick_anim()
        QTimer.singleShot(
            135,
            lambda: (self._buddy.set_target_blink(0.0), self._kick_anim())
            if self._buddy
            else None,
        )

    def _trigger_happy(self, duration_ms: int, pop: bool = False) -> None:
        if not self._buddy or not self._is_alive_on_screen():
            return
        self._buddy.set_target_happy(1.0, pop=pop)
        self._kick_anim()
        self._happy_reset_timer.start(duration_ms)

    def _end_happy(self) -> None:
        if self._buddy:
            self._buddy.set_target_happy(0.0)
            self._kick_anim()
