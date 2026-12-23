"""Priority queue of live activities for the Dynamic Island compact pill."""

from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Callable, Optional

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QWidget

from edge_island.core.event_bus import EventBus


@dataclass
class Activity:
    """Represents a live or transient activity rendered in the compact pill."""

    id: str
    source: str
    priority: int = 50
    title: str = ""
    subtitle: str = ""
    icon: Optional[QPixmap] = None
    compact_widget: Optional[QWidget] = None
    widget_factory: Optional[Callable[[], QWidget]] = None
    duration_ms: int = 0
    progress: Optional[float] = None
    created_at: float = field(default_factory=time.monotonic)
    expires_at: Optional[float] = None


class ActivityManager(QObject):
    """Manages active and transient activities sorted by priority."""

    active_changed = Signal(object)  # Activity | None

    def __init__(self, event_bus: EventBus, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._bus = event_bus
        self._activities: dict[str, Activity] = {}
        self._current_id: Optional[str] = None

        self._expiry_timer = QTimer(self)
        self._expiry_timer.setSingleShot(True)
        self._expiry_timer.timeout.connect(self._prune_expired)

    @property
    def current(self) -> Optional[Activity]:
        if self._current_id is None:
            return None
        return self._activities.get(self._current_id)

    def all_activities(self) -> list[Activity]:
        """Return active activities sorted highest priority first."""
        return sorted(
            self._activities.values(),
            key=lambda a: (a.priority, a.created_at),
            reverse=True,
        )

    def push(self, activity: Activity) -> None:
        """Insert or update an activity and schedule expiry if transient."""
        now = time.monotonic()
        activity.created_at = now
        if activity.duration_ms > 0:
            activity.expires_at = now + (activity.duration_ms / 1000.0)
        else:
            activity.expires_at = None

        self._activities[activity.id] = activity
        self._reschedule_timer()
        self._recompute_current(force_emit=True)

    def remove(self, activity_id: str) -> None:
        """Remove an activity by ID if present."""
        if activity_id in self._activities:
            self._activities.pop(activity_id, None)
            self._reschedule_timer()
            self._recompute_current(force_emit=True)

    def clear_source(self, source: str) -> None:
        """Remove all activities belonging to a given module source."""
        removed = [k for k, v in self._activities.items() if v.source == source]
        if not removed:
            return
        for k in removed:
            self._activities.pop(k, None)
        self._reschedule_timer()
        self._recompute_current(force_emit=True)

    def stop(self) -> None:
        """Stop expiry scheduling and release activities during app shutdown."""
        self._expiry_timer.stop()
        self._activities.clear()
        self._current_id = None
        self.active_changed.emit(None)

    def _prune_expired(self) -> None:
        now = time.monotonic()
        expired = [
            k
            for k, v in self._activities.items()
            if v.expires_at is not None and v.expires_at <= now + 0.01
        ]
        for k in expired:
            self._activities.pop(k, None)
            self._bus.emit("activity_expired", k)
        self._reschedule_timer()
        self._recompute_current(force_emit=bool(expired))

    def _reschedule_timer(self) -> None:
        now = time.monotonic()
        soonest: Optional[float] = None
        for act in self._activities.values():
            if act.expires_at is not None:
                rem = max(0.01, act.expires_at - now)
                if soonest is None or rem < soonest:
                    soonest = rem
        if soonest is None:
            self._expiry_timer.stop()
        else:
            self._expiry_timer.start(int(soonest * 1000) + 15)

    def _recompute_current(self, force_emit: bool = False) -> None:
        ordered = self.all_activities()
        top = ordered[0] if ordered else None
        top_id = top.id if top else None
        if force_emit or top_id != self._current_id:
            self._current_id = top_id
            self.active_changed.emit(top)
            self._bus.emit("activity_changed", top)
