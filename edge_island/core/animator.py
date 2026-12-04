"""Smooth spring/ease geometry, radius, and opacity animator for the Edge Island shell."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QEasingCurve, QObject, QRectF, QVariantAnimation, Signal


_EASING_MAP: dict[str, QEasingCurve.Type] = {
    "OutBack": QEasingCurve.Type.OutBack,
    "OutCubic": QEasingCurve.Type.OutCubic,
    "OutQuint": QEasingCurve.Type.OutQuint,
    "InOutCubic": QEasingCurve.Type.InOutCubic,
}


class IslandAnimator(QObject):
    """Animates island rect, corner radius, and shell opacity with zero idle CPU overhead."""

    frame_updated = Signal(QRectF, float, float)
    finished = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._anim = QVariantAnimation(self)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.valueChanged.connect(self._on_value_changed)
        self._anim.finished.connect(self.finished.emit)

        self._base_duration_ms = 260
        self._base_easing = "OutBack"
        self._base_overshoot = 1.15

        self._from_rect = QRectF()
        self._to_rect = QRectF()
        self._from_radius = 18.0
        self._to_radius = 18.0
        self._from_opacity = 1.0
        self._to_opacity = 1.0
        self._current_rect = QRectF()
        self._current_radius = 18.0
        self._current_opacity = 1.0

    @property
    def is_running(self) -> bool:
        return self._anim.state() == QVariantAnimation.State.Running

    def configure(self, duration_ms: int, easing: str, overshoot: float = 1.15) -> None:
        self._base_duration_ms = max(50, duration_ms)
        self._base_easing = easing if easing in _EASING_MAP else "OutBack"
        self._base_overshoot = overshoot
        self._apply_curve(self._base_duration_ms, self._base_easing, self._base_overshoot)

    def _apply_curve(self, duration_ms: int, easing: str, overshoot: float) -> None:
        self._anim.setDuration(max(50, duration_ms))
        curve = QEasingCurve(_EASING_MAP.get(easing, QEasingCurve.Type.OutBack))
        if curve.type() == QEasingCurve.Type.OutBack:
            curve.setOvershoot(overshoot)
        self._anim.setEasingCurve(curve)

    def snap(self, rect: QRectF, radius: float, opacity: float = 1.0) -> None:
        """Immediately jump to target rect, radius, and opacity without animating."""
        self._anim.stop()
        self._from_rect = QRectF(rect)
        self._to_rect = QRectF(rect)
        self._current_rect = QRectF(rect)
        self._from_radius = radius
        self._to_radius = radius
        self._current_radius = radius
        self._from_opacity = opacity
        self._to_opacity = opacity
        self._current_opacity = opacity
        self.frame_updated.emit(self._current_rect, self._current_radius, self._current_opacity)

    def animate_to(
        self,
        rect: QRectF,
        radius: float,
        opacity: float = 1.0,
        duration_ms: Optional[int] = None,
        easing: Optional[str] = None,
    ) -> None:
        """Smoothly morph from current geometry/radius/opacity to target."""
        if self._current_rect.isEmpty():
            self.snap(rect, radius, opacity)
            return
        if (
            self._current_rect == rect
            and abs(self._current_radius - radius) < 0.1
            and abs(self._current_opacity - opacity) < 0.01
        ):
            return

        self._anim.stop()
        self._apply_curve(
            duration_ms if duration_ms is not None else self._base_duration_ms,
            easing if easing is not None else self._base_easing,
            self._base_overshoot,
        )
        self._from_rect = QRectF(self._current_rect)
        self._to_rect = QRectF(rect)
        self._from_radius = self._current_radius
        self._to_radius = radius
        self._from_opacity = self._current_opacity
        self._to_opacity = max(0.0, min(1.0, opacity))
        self._anim.start()

    def stop(self) -> None:
        self._anim.stop()

    def _on_value_changed(self, t_val: object) -> None:
        t = float(t_val)
        x = self._from_rect.x() + (self._to_rect.x() - self._from_rect.x()) * t
        y = self._from_rect.y() + (self._to_rect.y() - self._from_rect.y()) * t
        w = max(2.0, self._from_rect.width() + (self._to_rect.width() - self._from_rect.width()) * t)
        h = max(2.0, self._from_rect.height() + (self._to_rect.height() - self._from_rect.height()) * t)
        r = max(1.0, self._from_radius + (self._to_radius - self._from_radius) * t)
        op = max(0.0, min(1.0, self._from_opacity + (self._to_opacity - self._from_opacity) * t))
        self._current_rect = QRectF(x, y, w, h)
        self._current_radius = r
        self._current_opacity = op
        self.frame_updated.emit(self._current_rect, self._current_radius, self._current_opacity)
