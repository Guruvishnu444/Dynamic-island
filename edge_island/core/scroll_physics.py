"""Pure page and scrollbar motion logic used by the island's scroll views."""

from __future__ import annotations

import math


MAX_QUEUED_WHEEL_PAGES = 3
TOUCH_SNAP_FRACTION = 0.35
TOUCH_IDLE_SECONDS = 0.09


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


class ScrollMomentumFilter:
    """Suppress OS momentum events after a touch gesture has committed a page."""

    def __init__(self) -> None:
        self._discard_momentum = False

    def begin(self) -> None:
        self._discard_momentum = False

    def mark_switched(self) -> None:
        self._discard_momentum = True

    def end(self) -> None:
        self._discard_momentum = True

    def accepts(self, phase: str) -> bool:
        normalized = phase.lower()
        if normalized == "begin":
            self.begin()
            return True
        if normalized == "momentum":
            return not self._discard_momentum
        return True


class PagePositionController:
    """Continuous page position with queued wheel steps and touchpad snapping."""

    def __init__(self, page_count: int = 1, initial_page: int = 0) -> None:
        self.page_count = max(1, int(page_count))
        self.position = float(max(0, min(self.page_count - 1, initial_page)))
        self.target = self.position
        self.velocity = 0.0
        self.gesture_start = self.position
        self.gesture_active = False
        self.last_input_at = 0.0
        self._last_sample_at: float | None = None
        self.momentum = ScrollMomentumFilter()

    @property
    def is_animating(self) -> bool:
        return abs(self.target - self.position) > 0.002 or abs(self.velocity) > 0.01

    def set_pages(self, page_count: int, current_page: int) -> None:
        self.page_count = max(1, int(page_count))
        self.position = float(max(0, min(self.page_count - 1, current_page)))
        self.target = self.position
        self.velocity = 0.0
        self.gesture_start = self.position
        self.gesture_active = False
        self._last_sample_at = None
        self.momentum = ScrollMomentumFilter()

    def _page_index(self, page: int) -> int:
        return int(page) % self.page_count

    def _bound_target(self, target: float, wrap: bool) -> float:
        if wrap:
            return target
        return _clamp(target, 0.0, float(self.page_count - 1))

    def queue_wheel(self, direction: int, notches: int, wrap: bool, now: float) -> None:
        """Queue full mouse wheel notches, capped at three pages ahead."""
        if not direction or not notches:
            return
        self.gesture_active = False
        step = 1 if direction > 0 else -1
        # Keep destinations on page boundaries even when input arrives mid-frame.
        requested = round(self.target) + step * abs(int(notches))
        limit = round(self.position) + step * MAX_QUEUED_WHEEL_PAGES
        if step > 0:
            requested = min(requested, limit)
        else:
            requested = max(requested, limit)
        self.target = self._bound_target(requested, wrap)
        if self.velocity * (self.target - self.position) <= 0:
            self.velocity = 0.0
        self.last_input_at = now
        self.momentum.mark_switched()

    def begin_touch(self, now: float) -> None:
        self.momentum.begin()
        self.gesture_active = True
        self.gesture_start = round(self.position)
        self.target = self.position
        self.velocity = 0.0
        self._last_sample_at = None
        self.last_input_at = now

    def touch_delta(self, delta_pages: float, now: float, wrap: bool) -> bool:
        """Apply a fine-grained signed page delta. Positive moves forward."""
        if not math.isfinite(delta_pages) or delta_pages == 0.0:
            return False
        if not self.gesture_active:
            self.begin_touch(now)

        previous = self.position
        raw_position = previous + float(delta_pages)
        low = self.gesture_start - 1.0
        high = self.gesture_start + 1.0
        if not wrap:
            low = max(0.0, low)
            high = min(float(self.page_count - 1), high)
        self.position = _clamp(raw_position, low, high)

        if self._last_sample_at is not None:
            dt = max(0.004, now - self._last_sample_at)
            sample = _clamp((self.position - previous) / dt, -8.0, 8.0)
            self.velocity += (sample - self.velocity) * (1.0 - math.exp(-dt / 0.024))
        self._last_sample_at = now
        self.target = self.position
        self.last_input_at = now
        return True

    def settle_touch(self, now: float, snap_strength: float = 0.5, wrap: bool = True) -> int:
        """Settle one touch gesture, using displacement and recent velocity."""
        origin = round(self.gesture_start)
        displacement = self.position - origin
        self.velocity *= _clamp(1.0 - (now - self.last_input_at) / TOUCH_IDLE_SECONDS, 0.0, 1.0)
        projected = displacement + self.velocity * TOUCH_IDLE_SECONDS * _clamp(snap_strength, 0.0, 1.0)
        flick = projected * displacement > 0 and abs(projected) >= TOUCH_SNAP_FRACTION
        if abs(displacement) >= TOUCH_SNAP_FRACTION or flick:
            candidate = float(origin + (1 if displacement > 0 else -1))
        else:
            candidate = float(origin)

        self.target = self._bound_target(candidate, wrap)
        if self.velocity * (self.target - self.position) <= 0:
            self.velocity = 0.0
        self.gesture_active = False
        self.last_input_at = now
        self.momentum.end()
        return self._page_index(round(self.target))

    def settle_if_idle(self, now: float, snap_strength: float = 0.5, wrap: bool = True) -> bool:
        if not self.gesture_active or now - self.last_input_at < TOUCH_IDLE_SECONDS:
            return False
        self.settle_touch(now, snap_strength, wrap)
        return True

    def step(self, dt: float, stiffness: float = 340.0, damping: float = 28.0) -> bool:
        """Advance the spring by measured elapsed time, independent of timer rate."""
        if self.gesture_active:
            return True
        if not self.is_animating:
            self.position = self.target
            self.velocity = 0.0
            return False
        remaining = _clamp(float(dt), 0.001, 0.05)
        k = max(1.0, float(stiffness))
        c = max(0.0, float(damping))
        while remaining > 0:
            h = min(remaining, 0.004)
            acceleration = k * (self.target - self.position) - c * self.velocity
            self.velocity += acceleration * h
            self.position += self.velocity * h
            remaining -= h
        if abs(self.target - self.position) < 0.002 and abs(self.velocity) < 0.01:
            self.position = self.target
            self.velocity = 0.0
        return self.is_animating

    def normalize_position(self, wrap: bool) -> int:
        """Commit the settled page and rebase wrapped motion to a stable index."""
        page = self._page_index(round(self.target)) if wrap else max(0, min(self.page_count - 1, round(self.target)))
        self.position = float(page)
        self.target = self.position
        self.velocity = 0.0
        self.gesture_start = self.position
        return page
