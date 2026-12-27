from __future__ import annotations

from edge_island.core.activity_manager import ActivityManager
from edge_island.core.event_bus import EventBus
from edge_island.tests.qt_helpers import _qt_app


def test_event_bus_deduplicates_subscribers_and_unsubscribes() -> None:
    _qt_app()
    bus = EventBus()
    seen: list[tuple[str, object]] = []
    callback = lambda event, data: seen.append((event, data))
    bus.subscribe("sample", callback)
    bus.subscribe("sample", callback)
    bus.emit("sample", 7)
    assert seen == [("sample", 7)]
    bus.unsubscribe("sample", callback)
    bus.emit("sample", 8)
    assert seen == [("sample", 7)]


def test_activity_manager_stop_cancels_expiration_timer() -> None:
    _qt_app()
    manager = ActivityManager(EventBus())
    assert not manager._expiry_timer.isActive()
    manager.stop()
    assert not manager._expiry_timer.isActive()
