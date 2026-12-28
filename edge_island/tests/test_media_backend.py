"""Exercise the media worker with controllable Windows session stand-ins."""

from __future__ import annotations

import asyncio
import threading
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from PySide6.QtGui import QColor, QImage

from edge_island.modules.media import MediaModule, MediaSnapshot
from edge_island.modules.media_art import artwork_key
from edge_island.tests.qt_helpers import _png, _qt_app


def _cover() -> bytes:
    image = QImage(128, 128, QImage.Format.Format_RGB32)
    image.fill(QColor("blue"))
    return _png(image)


def _session(app_id: str, title: str) -> Mock:
    session = Mock(source_app_user_model_id=app_id)
    session.get_playback_info.return_value = None
    session.get_timeline_properties.return_value = None
    session.try_get_media_properties_async = AsyncMock(return_value=SimpleNamespace(
        title=title, artist="", album_title="", thumbnail=object(),
    ))
    return session


def test_slow_cover_cannot_replace_a_newer_track_or_source() -> None:
    _qt_app()
    media = MediaModule()
    media._selected_session_id = "player"
    player = _session("player", "First")
    media._sessions_by_id = {"player": player, "other": _session("other", "Third")}
    cover = _cover()
    received = []
    media._signals.snapshot_ready.connect(lambda snap: received.append(snap.title))

    async def run() -> None:
        started = asyncio.Event()
        release = asyncio.Event()

        async def read(_thumbnail):
            if not started.is_set():
                started.set()
                await release.wait()
            return cover

        with patch.object(media, "_read_thumbnail", read):
            slow = asyncio.create_task(media._emit_snapshot())
            await started.wait()
            player.try_get_media_properties_async.return_value.title = "Second"
            await media._emit_snapshot()
            release.set()
            await slow
            assert received == ["Second"]

            started.clear()
            release.clear()
            slow = asyncio.create_task(media._emit_snapshot())
            await started.wait()
            media._selected_session_id = "other"
            release.set()
            await slow
            await media._emit_snapshot()
            assert received == ["Second", "Third"]

    asyncio.run(asyncio.wait_for(run(), timeout=3))


def test_delayed_artwork_keeps_current_playback_state() -> None:
    _qt_app()
    media = MediaModule()
    media._selected_session_id = "player"
    media._sessions_by_id = {"player": _session("player", "Track")}
    key = artwork_key("player", "Track", "", "")
    playing = MediaSnapshot(
        session_id="player", app_id="player", title="Track", art_key=key,
        is_playing=True, status="PLAYING", position_sec=1, updated_mono=10,
    )
    paused = replace(playing, is_playing=False, status="PAUSED", position_sec=45, updated_mono=12)
    cover = _cover()

    async def read(_thumbnail):
        media._apply_snapshot(paused)
        return cover

    with patch.object(media, "_read_thumbnail", read), patch("asyncio.sleep", new_callable=AsyncMock):
        asyncio.run(media._retry_artwork(playing))

    assert media._snapshot == replace(paused, art_bytes=cover)
    assert media._art_cache.get(key) is not None


def test_delayed_artwork_is_discarded_after_switching_players() -> None:
    _qt_app()
    media = MediaModule()
    media._selected_session_id = "player"
    media._sessions_by_id = {"player": _session("player", "Track")}
    key = artwork_key("player", "Track", "", "")
    original = MediaSnapshot(session_id="player", app_id="player", title="Track", art_key=key)
    other = replace(original, session_id="player#1")

    async def read(_thumbnail):
        media._selected_session_id = other.session_id
        media._apply_snapshot(other)
        return _cover()

    with patch.object(media, "_read_thumbnail", read), patch("asyncio.sleep", new_callable=AsyncMock):
        asyncio.run(media._retry_artwork(original))

    assert media._snapshot == other
    assert media._art_cache.get(key) is None


def test_queued_cover_updates_the_tile_without_resetting_a_seek() -> None:
    app = _qt_app()
    media = MediaModule()
    media._selected_session_id = "player"
    key = artwork_key("player", "Track", "", "")
    track = MediaSnapshot(
        session_id="player", app_id="player", title="Track", art_key=key,
        duration_sec=100, position_sec=10, can_seek=True,
    )
    view = media.expanded_view()
    try:
        media._apply_snapshot(track)
        placeholder = media._e_art.pixmap().cacheKey()
        cover = _cover()
        worker = threading.Thread(target=media._signals.artwork_ready.emit, args=("player", key, cover))
        worker.start()
        worker.join(timeout=3)
        assert not worker.is_alive()
        assert media._snapshot.art_bytes is None
        media._begin_seek()
        media._e_seek.setValue(700)
        app.processEvents()
        assert media._snapshot.art_bytes == cover
        assert media._e_art.pixmap().cacheKey() != placeholder
        assert media._e_seek.value() == 700
        assert media._seeking
    finally:
        view.close()
        media.stop()


def test_cancelled_cover_read_closes_both_windows_streams() -> None:
    _qt_app()
    media = MediaModule()
    stream = Mock(size=512)
    thumb = Mock(open_read_async=AsyncMock(return_value=stream))
    streams = Mock()
    reader = streams.DataReader.return_value
    reader.load_async = AsyncMock(side_effect=asyncio.CancelledError)
    with patch.dict("sys.modules", {"winrt.windows.storage.streams": streams}):
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(media._read_thumbnail(thumb))
    reader.close.assert_called_once_with()
    stream.close.assert_called_once_with()


def test_failed_winrt_start_detaches_partial_subscriptions() -> None:
    _qt_app()
    media = MediaModule()
    player = _session("player", "Track")
    player.add_playback_info_changed.side_effect = OSError("session closed")
    manager = Mock()
    manager.get_sessions.return_value = [player]
    ctrl = Mock()
    ctrl.GlobalSystemMediaTransportControlsSessionManager.request_async = AsyncMock(return_value=manager)
    with patch.dict("sys.modules", {"winrt.windows.media.control": ctrl}):
        assert media._run_winrt_loop("winrt") == (False, "session closed")

    player.remove_media_properties_changed.assert_called_once_with(player.add_media_properties_changed.return_value)
    manager.remove_sessions_changed.assert_called_once_with(manager.add_sessions_changed.return_value)
    manager.remove_current_session_changed.assert_called_once_with(manager.add_current_session_changed.return_value)
    assert media._manager is None
    assert media._loop is None
    assert not media._smtc_available
    assert not media._sessions_by_id
    assert not media._session_tokens
    # A callback already in flight must be safe even after the loop closes.
    player.add_media_properties_changed.call_args.args[0]()
    manager.add_sessions_changed.call_args.args[0]()


def test_shutdown_drains_pending_artwork_without_restarting_the_page() -> None:
    _qt_app()
    media = MediaModule()
    manager = Mock()
    ctrl = Mock()
    ctrl.GlobalSystemMediaTransportControlsSessionManager.request_async = AsyncMock(return_value=manager)
    pending = []

    async def refresh():
        media._selected_session_id = "player"
        media._start_artwork_retry(MediaSnapshot(session_id="player"))
        pending.extend(media._art_retry_tasks.values())
        await asyncio.sleep(0)
        media.stop()

    with (
        patch.dict("sys.modules", {"winrt.windows.media.control": ctrl}),
        patch.object(media, "_refresh_sessions", refresh),
    ):
        assert media._run_winrt_loop("winrt") == (True, "")
    assert len(pending) == 1 and pending[0].cancelled()
    assert not media._art_retry_tasks
    media._signals.snapshot_ready.emit(MediaSnapshot(title="Late update", is_playing=True))
    assert not media._snapshot.title
    assert not media._tick_timer.isActive()
    manager.add_sessions_changed.call_args.args[0]()


def test_reopened_player_receives_callbacks_and_controls() -> None:
    _qt_app()
    media = MediaModule()
    original = _session("player", "First")
    reopened = _session("player", "Second")
    manager = Mock()
    manager.get_sessions.side_effect = [[original], [reopened]]
    manager.get_current_session.return_value = original
    media._manager = manager
    media._smtc_available = True
    cover = _cover()

    async def run() -> None:
        media._loop = asyncio.get_running_loop()
        played = asyncio.Event()
        refreshed = asyncio.Event()
        reopened.try_toggle_play_pause_async = AsyncMock(side_effect=played.set)
        await media._refresh_sessions()
        await media._refresh_sessions()
        original.remove_timeline_properties_changed.assert_called_once_with(
            original.add_timeline_properties_changed.return_value
        )
        assert media._snapshot.title == "Second"
        reopened.try_get_media_properties_async.return_value.title = "Third"
        media._signals.snapshot_ready.connect(lambda _snap: refreshed.set())
        reopened.add_media_properties_changed.call_args.args[0]()
        media._dispatch_control("play_pause")
        await asyncio.gather(played.wait(), refreshed.wait())
        assert media._snapshot.title == "Third"
        reopened.try_toggle_play_pause_async.assert_awaited_once_with()

    with (
        patch.dict("sys.modules", {"winrt.windows.media": Mock()}),
        patch.object(media, "_read_thumbnail", AsyncMock(return_value=cover)),
    ):
        asyncio.run(asyncio.wait_for(run(), timeout=3))


def test_closed_loop_ignores_controls_and_source_changes() -> None:
    _qt_app()
    media = MediaModule()
    media._smtc_available = True
    media._loop = asyncio.new_event_loop()
    media._loop.close()
    media._e_session_box = Mock()
    media._e_session_box.itemData.return_value = "other"
    with patch.object(media, "_send_media_vk") as keys:
        media._dispatch_control("play_pause")
        media._on_session_selected(1)
        keys.assert_not_called()
