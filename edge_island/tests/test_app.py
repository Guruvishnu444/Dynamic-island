from __future__ import annotations

import json
from pathlib import Path

from edge_island.core.app import EdgeIslandApp
from edge_island.tests.qt_helpers import _ConfigStub, _qt_app


class _WindowStub:
    def __init__(self) -> None:
        self.indicator_states: list[tuple[bool, bool]] = []

    def set_privacy_indicators(self, camera: bool, microphone: bool) -> None:
        self.indicator_states.append((camera, microphone))


def _controller(tmp_path: Path) -> EdgeIslandApp:
    return EdgeIslandApp(_qt_app(), app_dir=tmp_path / "app", data_dir=tmp_path / "data")


def test_controller_timers_belong_to_an_initialized_qt_app(tmp_path: Path) -> None:
    qt_app = _qt_app()
    controller = _controller(tmp_path)
    assert controller.qt_app is qt_app
    assert all(
        timer.thread() == qt_app.thread()
        for timer in (
            controller._autohide_timer,
            controller._privacy_timer,
            controller._lock_keys_timer,
            controller._dnd_timer,
        )
    )
    controller._cleanup()
    controller._cleanup()


def test_privacy_indicators_refresh_after_disable_and_pause(tmp_path: Path, monkeypatch) -> None:
    controller = _controller(tmp_path)
    controller.config = _ConfigStub({("indicators", "privacy_dots"): True})
    controller._window = _WindowStub()
    monkeypatch.setattr("edge_island.core.app.check_privacy_sensors", lambda: (True, False))

    controller._sync_indicator_timers()
    assert controller._window.indicator_states[-1] == (True, False)

    controller.config.values[("indicators", "privacy_dots")] = False
    controller._sync_indicator_timers()
    assert controller._last_privacy is None
    controller.config.values[("indicators", "privacy_dots")] = True
    controller._sync_indicator_timers()
    assert controller._window.indicator_states[-1] == (True, False)

    controller._paused = True
    controller._sync_indicator_timers()
    assert controller._last_privacy is None
    controller._paused = False
    controller._sync_indicator_timers()
    assert controller._window.indicator_states[-1] == (True, False)
    controller._cleanup()


def test_legacy_config_migrates_once_without_overwriting_user_state(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    (app_dir / "config.json").write_text('{"source": true}', encoding="utf-8")
    (app_dir / "themes").mkdir()
    (app_dir / "themes" / "default.json").write_text("{}", encoding="utf-8")
    data_dir = tmp_path / "data"
    controller = EdgeIslandApp(_qt_app(), app_dir=app_dir, data_dir=data_dir)

    controller._prepare_user_state()
    migrated = data_dir / "config.json"
    assert migrated.read_text(encoding="utf-8") == '{"source": true}'
    migrated.write_text('{"user": true}', encoding="utf-8")
    controller._prepare_user_state()
    assert migrated.read_text(encoding="utf-8") == '{"user": true}'
    assert (app_dir / "config.json").read_text(encoding="utf-8") == '{"source": true}'
    assert (data_dir / "themes" / "default.json").exists()
    controller._cleanup()


def test_dnd_polling_is_independent_of_fullscreen_timer(tmp_path: Path, monkeypatch) -> None:
    controller = _controller(tmp_path)
    controller.config = _ConfigStub({("indicators", "dnd_pill"): True})
    monkeypatch.setattr("edge_island.core.app.query_dnd_state", lambda: False)

    controller._sync_dnd_timer()
    assert controller._dnd_timer.isActive()
    assert not controller._autohide_timer.isActive()
    controller.config.values[("indicators", "dnd_pill")] = False
    controller._sync_dnd_timer()
    assert not controller._dnd_timer.isActive()
    controller._cleanup()


class _FakeSocket:
    def __init__(self, chunks: list[bytes]) -> None:
        self.chunks = chunks
        self.closed = False

    def readAll(self) -> bytes:
        return self.chunks.pop(0) if self.chunks else b""

    def disconnectFromServer(self) -> None:
        self.closed = True

    def deleteLater(self) -> None:
        pass


def test_ipc_parser_handles_partial_reads_and_exact_command(tmp_path: Path) -> None:
    controller = _controller(tmp_path)
    calls: list[bool] = []
    controller._pop_out_from_ipc = lambda: calls.append(True)

    partial = _FakeSocket([b"POP", b"_OUT\n"])
    controller._ipc_buffers[partial] = bytearray()
    controller._read_ipc_socket(partial)
    assert calls == []
    controller._read_ipc_socket(partial)
    assert calls == [True]
    assert partial.closed

    spoofed = _FakeSocket([b"XPOP_OUT\n"])
    controller._ipc_buffers[spoofed] = bytearray()
    controller._read_ipc_socket(spoofed)
    assert calls == [True]
    controller._cleanup()


def test_prism_upgrade_preserves_an_edited_theme(tmp_path: Path) -> None:
    import json
    from edge_island.core.app import LEGACY_PRISM

    controller = EdgeIslandApp(_qt_app(), app_dir=Path(__file__).resolve().parents[1], data_dir=tmp_path)
    target = tmp_path / "themes" / "prism.json"
    target.parent.mkdir()
    try:
        target.write_text(json.dumps(LEGACY_PRISM), encoding="utf-8")
        controller._prepare_user_state()
        updated = json.loads(target.read_text(encoding="utf-8"))
        assert updated["accent"] == "#FF915C"
        custom = {**LEGACY_PRISM, "accent": "#6CDDEF"}
        target.write_text(json.dumps(custom), encoding="utf-8")
        controller._prepare_user_state()
        assert json.loads(target.read_text(encoding="utf-8")) == custom
    finally:
        controller._cleanup()
