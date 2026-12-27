from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from edge_island.core.activity_manager import ActivityManager
from edge_island.core.config import ConfigManager
from edge_island.core.event_bus import EventBus
from edge_island.core.module_base import ModuleContext
from edge_island.core.theme import ThemeManager
from edge_island.modules.media import MediaModule, MediaSnapshot
from edge_island.tests.qt_helpers import _qt_app


def test_media_layout_and_seeking_with_multiple_sources(tmp_path: Path, monkeypatch) -> None:
    app = _qt_app()
    bus = EventBus()
    config = ConfigManager(tmp_path / "config.json", bus)
    config.data["animation"]["reduce_motion"] = "on"
    theme = ThemeManager(tmp_path / "themes", bus)
    media = MediaModule()
    media.ctx = ModuleContext(tmp_path, config, theme, bus, ActivityManager(bus))
    actions = []
    monkeypatch.setattr(media, "_dispatch_control", lambda action, arg: actions.append((action, arg)))
    view = media.expanded_view()
    view.setStyleSheet(theme.build_widget_stylesheet())
    view.resize(408, 166)
    view.show()
    try:
        app.processEvents()
        assert media._e_title.width() > 200
        source = "An unusually long application name for a media player"
        media._apply_snapshot(MediaSnapshot(
            session_id="music", app_name=source, available_sessions=[("music", source), ("video", "Video")],
            title="A long track title " * 10, can_seek=True, duration_sec=200, position_sec=100,
        ))
        app.processEvents()
        assert media._e_session_box.isVisible()
        assert not media._e_app.isVisible()
        assert view.minimumSizeHint().width() <= 320
        assert view.width() == 408
        QTest.keyClick(media._e_seek, Qt.Key.Key_Right)
        assert len(actions) == 1
        assert actions[0][0] == "seek"
        assert actions[0][1] == media._snapshot.position_sec > 100
    finally:
        view.close()
        media.ctx.activity_manager.stop()


def test_playback_leaves_the_edge_clear_and_controls_available(tmp_path: Path) -> None:
    _qt_app()
    bus = EventBus()
    config = ConfigManager(tmp_path / "config.json", bus)
    activities = ActivityManager(bus)
    media = MediaModule()
    media.ctx = ModuleContext(tmp_path, config, ThemeManager(tmp_path / "themes", bus), bus, activities)
    try:
        media._on_current_page_changed("", "media")
        for status in ("PLAYING", "PAUSED", "PLAYING", "STOPPED"):
            media._apply_snapshot(MediaSnapshot(
                session_id="music", title="Test track", status=status, is_playing=status == "PLAYING"
            ))
            assert activities.current is None
            assert media.compact_view() is None
            assert not media._tick_timer.isActive()
            if status == "PLAYING":
                assert media.is_active()
                media._on_island_state("", "expanded")
                assert media._tick_timer.isActive()
                media._on_island_state("", "compact")
                assert not media._tick_timer.isActive()
    finally:
        media._tick_timer.stop()
        activities.stop()


def test_media_helper_rejects_a_malformed_handshake() -> None:
    _qt_app()
    media = MediaModule()
    with patch("edge_island.modules._media_backend.subprocess.Popen") as launch:
        proc = launch.return_value
        proc.stdout.readline.return_value = "invalid JSON"
        proc.stderr.read.return_value = "helper unavailable"
        assert media._run_powershell_helper() == (False, "helper unavailable")
        proc.terminate.assert_called_once_with()
    assert media._ps_proc is None


def test_closed_media_pipe_does_not_interrupt_shutdown() -> None:
    _qt_app()
    media = MediaModule()
    proc = Mock()
    proc.stdin.write.side_effect = BrokenPipeError
    media._ps_proc = proc
    media._send_ps_cmd({"cmd": "play_pause"})
    media.stop()
    proc.terminate.assert_called_once_with()
    assert media._ps_proc is None
