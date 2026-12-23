"""Spring-physics geometry, radius, and opacity animator with zero idle CPU cost."""

from __future__ import annotations

import math
import time
from typing import Optional

from PySide6.QtCore import QObject, QRectF, QTimer, Qt, Signal

from edge_island.core.winutil import set_efficiency_throttling_disabled

SPRING_PRESETS: dict[str, tuple[float, float]] = {
    "Smooth": (260.0, 32.0),
    "Snappy": (340.0, 28.0),
    "Bouncy": (420.0, 20.0),
}


def refresh_interval_ms(refresh_hz: float) -> int:
    """Return a bounded timer interval for the current display refresh rate."""
    try:
        hz = float(refresh_hz)
    except (TypeError, ValueError):
        hz = 60.0
    if not math.isfinite(hz) or hz <= 10.0 or hz > 360.0:
        hz = 60.0
    return max(4, min(33, int(round(1000.0 / hz))))


class IslandAnimator(QObject):
    """Animates island rect, corner radius, and opacity via damped spring physics."""

    frame_updated = Signal(QRectF, float, float)
    finished = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._step)

        self._stiffness = 340.0
        self._damping = 28.0
        self._active_spring = (self._stiffness, self._damping)
        self._speed = 1.0
        self._throttling_disabled = False

        self._cur = [0.0, 0.0, 0.0, 0.0, 18.0, 1.0]  # x, y, w, h, radius, opacity
        self._vel = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        self._target = [0.0, 0.0, 0.0, 0.0, 18.0, 1.0]
        self._has_state = False
        self._last_mono = 0.0
        self._timed_from: list[float] | None = None
        self._duration = 0.0

    @property
    def is_running(self) -> bool:
        return self._timer.isActive()

    def set_refresh_rate(self, hz: float) -> None:
        interval = refresh_interval_ms(hz)
        if self._timer.interval() != interval:
            self._timer.setInterval(interval)

    def configure_spring(
        self,
        preset: str = "Snappy",
        speed: float = 1.0,
        stiffness: Optional[float] = None,
        damping: Optional[float] = None,
    ) -> None:
        if preset in SPRING_PRESETS:
            k, c = SPRING_PRESETS[preset]
        else:
            k, c = SPRING_PRESETS["Snappy"]
        if stiffness is not None and preset not in SPRING_PRESETS:
            k = float(stiffness)
        if damping is not None and preset not in SPRING_PRESETS:
            c = float(damping)
        elif stiffness is not None and damping is not None and preset == "Custom":
            k, c = float(stiffness), float(damping)
        self._stiffness = max(60.0, min(900.0, k))
        self._damping = max(6.0, min(80.0, c))
        self._speed = max(0.5, min(2.0, float(speed)))

    def _set_throttling(self, disable_eco: bool) -> None:
        if disable_eco != self._throttling_disabled:
            self._throttling_disabled = disable_eco
            set_efficiency_throttling_disabled(disable_eco)

    def snap(self, rect: QRectF, radius: float, opacity: float = 1.0) -> None:
        """Immediately jump to target geometry without animating."""
        self.stop()
        vals = [
            float(rect.x()),
            float(rect.y()),
            max(2.0, float(rect.width())),
            max(2.0, float(rect.height())),
            max(1.0, float(radius)),
            max(0.0, min(1.0, float(opacity))),
        ]
        self._cur = list(vals)
        self._target = list(vals)
        self._vel = [0.0] * 6
        self._has_state = True
        self.frame_updated.emit(QRectF(vals[0], vals[1], vals[2], vals[3]), vals[4], vals[5])

    def animate_to(
        self,
        rect: QRectF,
        radius: float,
        opacity: float = 1.0,
        stiffness_override: Optional[float] = None,
        damping_override: Optional[float] = None,
        *,
        duration_ms: int = 0,
    ) -> None:
        """Use the configured spring, or a timed ease-out for short transitions."""
        if not self._has_state:
            self.snap(rect, radius, opacity)
            return

        tgt = [
            float(rect.x()),
            float(rect.y()),
            max(2.0, float(rect.width())),
            max(2.0, float(rect.height())),
            max(1.0, float(radius)),
            max(0.0, min(1.0, float(opacity))),
        ]
        if (
            abs(self._cur[0] - tgt[0]) < 0.25
            and abs(self._cur[1] - tgt[1]) < 0.25
            and abs(self._cur[2] - tgt[2]) < 0.25
            and abs(self._cur[3] - tgt[3]) < 0.25
            and abs(self._cur[4] - tgt[4]) < 0.2
            and abs(self._cur[5] - tgt[5]) < 0.01
            and max(abs(v) for v in self._vel) < 0.5
        ):
            self.snap(rect, radius, opacity)
            return

        # Overrides belong to this transition, even if it is interrupted.
        self._active_spring = (
            self._stiffness if stiffness_override is None else float(stiffness_override),
            self._damping if damping_override is None else float(damping_override),
        )

        self._target = tgt
        if duration_ms > 0:
            self._timed_from = self._cur.copy()
            self._duration = duration_ms / (1000.0 * self._speed)
            self._last_mono = time.monotonic()
            self._vel = [0.0] * 6
        elif self._timed_from is not None:
            self._timed_from = None
            self._last_mono = time.monotonic()
        if not self._timer.isActive():
            self._last_mono = time.monotonic()
            self._set_throttling(True)
            self._timer.start()

    def stop(self) -> None:
        self._timer.stop()
        self._timed_from = None
        self._set_throttling(False)

    def _step(self) -> None:
        now = time.monotonic()
        if self._timed_from is not None:
            # Derive every frame from elapsed time so a busy event loop cannot
            # stretch a short exit into a long tail of subpixel spring updates.
            remaining = max(0.0, 1.0 - (now - self._last_mono) / self._duration)
            weight = remaining * remaining
            self._cur = [end + (start - end) * weight for start, end in zip(self._timed_from, self._target)]
            if remaining == 0.0:
                self.stop()
            self.frame_updated.emit(QRectF(*self._cur[:4]), self._cur[4], self._cur[5])
            if remaining == 0.0:
                self.finished.emit()
            return

        dt = min(0.05, max(0.001, now - self._last_mono)) * self._speed
        self._last_mono = now

        # Sub-step spring integration for unconditional stability across refresh rates
        substeps = max(1, int(dt / 0.004) + 1)
        h = dt / substeps
        k, c = self._active_spring

        for _ in range(substeps):
            for i in range(6):
                disp = self._target[i] - self._cur[i]
                acc = k * disp - c * self._vel[i]
                self._vel[i] += acc * h
                self._cur[i] += self._vel[i] * h

        self._cur[2] = max(2.0, self._cur[2])
        self._cur[3] = max(2.0, self._cur[3])
        self._cur[4] = max(1.0, min(self._cur[2] / 2.0, self._cur[3] / 2.0, self._cur[4]))
        self._cur[5] = max(0.0, min(1.0, self._cur[5]))

        settled = all(
            abs(self._target[i] - self._cur[i]) < (0.01 if i == 5 else 0.35)
            and abs(self._vel[i]) < (0.05 if i == 5 else 1.2)
            for i in range(6)
        )

        if settled:
            self._cur = list(self._target)
            self._vel = [0.0] * 6
            self._timer.stop()
            self._set_throttling(False)
            self.frame_updated.emit(
                QRectF(self._cur[0], self._cur[1], self._cur[2], self._cur[3]),
                self._cur[4],
                self._cur[5],
            )
            self.finished.emit()
            return

        self.frame_updated.emit(
            QRectF(self._cur[0], self._cur[1], self._cur[2], self._cur[3]),
            self._cur[4],
            self._cur[5],
        )
