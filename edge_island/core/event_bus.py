"""Thread-safe Qt signal-based event bus for Edge Island."""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Callable

from PySide6.QtCore import QObject, Qt, Signal

from edge_island.core.logger import get_logger

log = get_logger("event_bus")
EventCallback = Callable[[str, Any], None]


class EventBus(QObject):
    """Decoupled publish/subscribe bus safe to emit from any thread."""

    _dispatched = Signal(str, object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._subscribers: dict[str, list[EventCallback]] = defaultdict(list)
        self._wildcard_subscribers: list[EventCallback] = []
        # QueuedConnection guarantees slots execute on the GUI thread when emitted from workers.
        self._dispatched.connect(self._deliver, Qt.ConnectionType.AutoConnection)

    def emit(self, event: str, data: Any = None) -> None:
        """Emit an event from any thread; listeners run on the bus's Qt thread."""
        self._dispatched.emit(event, data)

    def subscribe(self, event: str, callback: EventCallback) -> None:
        """Subscribe a callback to a named event, or '*' for all events."""
        if event == "*":
            if callback not in self._wildcard_subscribers:
                self._wildcard_subscribers.append(callback)
            return
        lst = self._subscribers[event]
        if callback not in lst:
            lst.append(callback)

    def unsubscribe(self, event: str, callback: EventCallback) -> None:
        """Unsubscribe a callback from a named event or '*'."""
        if event == "*":
            if callback in self._wildcard_subscribers:
                self._wildcard_subscribers.remove(callback)
            return
        lst = self._subscribers.get(event)
        if lst and callback in lst:
            lst.remove(callback)

    def _deliver(self, event: str, data: Any) -> None:
        for cb in list(self._subscribers.get(event, ())):
            try:
                cb(event, data)
            except Exception:
                log.exception("Subscriber error handling event '%s'", event)
        for cb in list(self._wildcard_subscribers):
            try:
                cb(event, data)
            except Exception:
                log.exception("Wildcard subscriber error handling event '%s'", event)
