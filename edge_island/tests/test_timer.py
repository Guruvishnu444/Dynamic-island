from __future__ import annotations

from edge_island.modules.timer import TimerModule
from edge_island.tests.qt_helpers import _qt_app


def test_timer_uses_elapsed_monotonic_seconds(monkeypatch) -> None:
    _qt_app()
    module = TimerModule()
    module._running = True
    module._mode = "stopwatch"
    module._seconds = 10
    module._last_tick_mono = 100.0
    monkeypatch.setattr("edge_island.modules.timer.time.monotonic", lambda: 105.8)
    module._on_tick()
    assert module._seconds == 15

    module._mode = "timer"
    module._seconds = 10
    module._last_tick_mono = 200.0
    monkeypatch.setattr("edge_island.modules.timer.time.monotonic", lambda: 204.9)
    module._on_tick()
    assert module._seconds == 6
    module.stop()


def test_timer_resume_preserves_partial_seconds_and_reset_preserves_preset(monkeypatch) -> None:
    _qt_app()
    timer = TimerModule()
    timer.expanded_view()
    now = 100.0
    monkeypatch.setattr("edge_island.modules.timer.time.monotonic", lambda: now)
    try:
        timer._start_preset(15)
        now += 2.75
        timer._toggle_run()
        assert timer._seconds == 898
        assert timer._e_status.text() == "Paused"
        now += 10
        timer._toggle_run()
        assert timer._timer.interval() == 250
        now += 0.25
        timer._on_tick()
        assert timer._seconds == 897
        assert timer._progress.value() == 3
        timer._reset()
        assert timer._seconds == 900
        assert timer._e_start_btn.text() == "Start"
    finally:
        timer.stop()
