"""Windows media sessions, transport commands and worker snapshots."""

from __future__ import annotations

import asyncio
import base64
import json
import subprocess
import time
from collections.abc import Callable, Coroutine
from contextlib import closing
from dataclasses import dataclass
from typing import Any, Optional

from PySide6.QtGui import QImage

from edge_island.core.logger import get_logger
from edge_island.modules._media_powershell import _PS_SMTC_HELPER
from edge_island.modules.media_art import (
    ArtworkKey,
    artwork_key,
    decode_thumbnail_chunks,
    validate_thumbnail,
)

log = get_logger("modules.media")

_APP_NAME_MAP = {
    "spotify": "Spotify",
    "chrome": "Chrome",
    "msedge": "Edge",
    "firefox": "Firefox",
    "brave": "Brave",
    "opera": "Opera",
    "vlc": "VLC",
    "foobar2000": "foobar2000",
    "musicbee": "MusicBee",
    "itunes": "iTunes",
    "applemusic": "Apple Music",
    "microsoft.zunemusic": "Media Player",
}


def _friendly_app_name(aumid: str) -> str:
    if not aumid:
        return "Media"
    low = aumid.lower()
    for key, label in _APP_NAME_MAP.items():
        if key in low:
            return label
    base = aumid.split("!")[0].split("\\")[-1].removesuffix(".exe")
    return base[:18].capitalize() if base else "Media"


@dataclass
class MediaSnapshot:
    session_id: str = ""
    app_id: str = ""
    app_name: str = ""
    title: str = ""
    artist: str = ""
    album: str = ""
    status: str = "CLOSED"
    is_playing: bool = False
    position_sec: float = 0.0
    duration_sec: float = 0.0
    can_play_pause: bool = False
    can_next: bool = False
    can_prev: bool = False
    can_seek: bool = False
    can_shuffle: bool = False
    can_repeat: bool = False
    shuffle: bool = False
    repeat_mode: str = "NONE"
    art_key: ArtworkKey = ("", "", "", "")
    art_bytes: Optional[bytes] = None
    updated_mono: float = 0.0
    available_sessions: list[tuple[str, str]] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.available_sessions is None:
            self.available_sessions = []


class MediaBackendMixin:
    def _run_worker(self) -> None:
        errors: list[str] = []
        for pkg in ("winrt", "winsdk"):
            if self._stop_flag.is_set():
                return
            ok, reason = self._run_winrt_loop(pkg)
            if ok:
                return
            if reason:
                errors.append(f"{pkg}: {reason}")

        # PowerShell can use the Windows Runtime when neither Python binding works.
        if not self._stop_flag.is_set():
            ok, reason = self._run_powershell_helper()
            if ok:
                return
            if reason:
                errors.append(f"powershell: {reason}")

        if self._stop_flag.is_set():
            return
        self.backend_name = "win32-keys"
        self._backend_detail = "; ".join(errors) if errors else "SMTC unavailable"
        self._smtc_available = False
        log.warning("All SMTC backends unavailable (%s); using Win32 media-key fallback", self._backend_detail)
        self._signals.snapshot_ready.emit(
            MediaSnapshot(
                app_name="Media Keys",
                title="",
                artist="Win32 media-key fallback active",
                status="CLOSED",
                can_play_pause=True,
                can_next=True,
                can_prev=True,
            )
        )
        self._signals.fallback_notice.emit(self._backend_detail)

    def _run_winrt_loop(self, pkg: str) -> tuple[bool, str]:
        try:
            # Drain pending reads and retries before trying another backend.
            return asyncio.run(self._async_main(pkg))
        except Exception as exc:
            log.debug("Windows media session loop failed", exc_info=True)
            return False, str(exc)
        finally:
            self._loop = None
            self._stop_event = None
            self._smtc_available = False
            self._detach_winrt()

    def _queue_winrt(
        self,
        loop: asyncio.AbstractEventLoop | None,
        operation: Callable[..., Coroutine[Any, Any, None]],
        *args: Any,
    ) -> None:
        """Create coroutines on their owning loop, ignoring late Windows callbacks."""
        if loop is None or loop is not self._loop or self._stop_flag.is_set():
            return

        async def run() -> None:
            if loop is self._loop and not self._stop_flag.is_set():
                try:
                    await operation(*args)
                except Exception:
                    log.debug("Windows media operation %s failed", operation.__name__, exc_info=True)

        def submit() -> None:
            asyncio.create_task(run())

        try:
            loop.call_soon_threadsafe(submit)
        except RuntimeError:
            log.debug("Media worker closed before the operation could be queued", exc_info=True)

    async def _async_main(self, pkg: str) -> tuple[bool, str]:
        self._stop_event = asyncio.Event()
        loop = asyncio.get_running_loop()
        self._loop = loop
        if self._stop_flag.is_set():
            return True, ""
        try:
            import importlib

            ctrl_mod = importlib.import_module(f"{pkg}.windows.media.control")
            SM = ctrl_mod.GlobalSystemMediaTransportControlsSessionManager
            self._manager = await SM.request_async()
        except Exception as exc:
            log.debug("Windows media session manager unavailable", exc_info=True)
            return False, str(exc)

        if self._stop_flag.is_set():
            return True, ""
        self._winrt_pkg = pkg
        self.backend_name = pkg
        self._backend_detail = "Native WinRT SMTC"
        self._smtc_available = True
        log.info("Media module connected via '%s' SMTC backend", pkg)

        def _schedule_refresh(*_args) -> None:
            self._queue_winrt(loop, self._refresh_sessions)

        self._mgr_tokens.append(
            ("sessions", self._manager.add_sessions_changed(_schedule_refresh))
        )
        self._mgr_tokens.append(
            ("current", self._manager.add_current_session_changed(_schedule_refresh))
        )

        await self._refresh_sessions()
        await self._stop_event.wait()
        return True, ""

    def _detach_winrt(self) -> None:
        self._art_retry_tasks.clear()

        for sid, toks in list(self._session_tokens.items()):
            sess = self._sessions_by_id.get(sid)
            if sess is not None:
                self._detach_session_handlers(sess, toks)
        self._session_tokens.clear()
        self._sessions_by_id.clear()
        self._selected_session_id = None

        for kind, tok in self._mgr_tokens:
            try:
                if kind == "sessions":
                    self._manager.remove_sessions_changed(tok)
                else:
                    self._manager.remove_current_session_changed(tok)
            except Exception:
                log.debug("Could not detach a media session manager handler", exc_info=True)
        self._mgr_tokens.clear()
        self._manager = None

    def _run_powershell_helper(self) -> tuple[bool, str]:
        enc = base64.b64encode(_PS_SMTC_HELPER.encode("utf-16-le")).decode("ascii")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        try:
            proc = subprocess.Popen(
                [
                    "powershell.exe",
                    "-NoLogo",
                    "-NoProfile",
                    "-NonInteractive",
                    "-OutputFormat",
                    "Text",
                    "-EncodedCommand",
                    enc,
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=flags,
            )
        except (OSError, ValueError) as exc:
            log.debug("Could not start the PowerShell media helper", exc_info=True)
            return False, str(exc)

        self._ps_proc = proc
        first_line = proc.stdout.readline() if proc.stdout else ""
        try:
            hello = json.loads(first_line) if first_line.strip() else {}
        except (ValueError, RecursionError):
            log.debug("Invalid media helper handshake", exc_info=True)
            hello = {}
        if not hello.get("ok"):
            reason = str(hello.get("reason") or (proc.stderr.read() if proc.stderr else "") or "helper exited").strip()
            try:
                proc.terminate()
            except OSError:
                log.debug("Could not terminate the failed media helper", exc_info=True)
            self._ps_proc = None
            return False, reason[:140]

        self.backend_name = "powershell-winrt"
        self._backend_detail = f"Signed PowerShell ({hello.get('mode', 'FullLanguage')})"
        self._smtc_available = True
        log.info("Media module connected via signed powershell.exe WindowsRuntime helper")

        assert proc.stdout is not None
        pending_art: dict[str, Any] | None = None
        pending_chunks: list[str] = []
        for raw_line in proc.stdout:
            if self._stop_flag.is_set():
                break
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except (ValueError, RecursionError):
                log.debug("Ignoring a malformed media helper message", exc_info=True)
                continue
            event = msg.get("event")
            if event == "snap":
                if pending_art is not None:
                    self._emit_powershell_snapshot(pending_art, None)
                    pending_art = None
                    pending_chunks = []
                if msg.get("empty"):
                    self._signals.snapshot_ready.emit(MediaSnapshot())
                    continue
                if int(msg.get("art_chunk_count", 0) or 0) > 0:
                    pending_art = msg
                    pending_chunks = []
                else:
                    self._emit_powershell_snapshot(msg, None)
            elif event == "art_chunk" and pending_art is not None:
                if str(msg.get("key", "")) == str(pending_art.get("art_key", "")):
                    pending_chunks.append(str(msg.get("data", "")))
                    expected = int(pending_art.get("art_chunk_count", 0) or 0)
                    if len(pending_chunks) == expected:
                        art_bytes: Optional[bytes] = None
                        try:
                            declared = int(pending_art.get("art_byte_count", 0) or 0)
                            art_bytes = decode_thumbnail_chunks(pending_chunks, declared)
                        except (ValueError, TypeError):
                            log.warning("PowerShell thumbnail base64 decoding failed")
                        self._emit_powershell_snapshot(pending_art, art_bytes)
                        pending_art = None
                        pending_chunks = []

        if pending_art is not None:
            self._emit_powershell_snapshot(pending_art, None)

        rc = proc.wait()
        self._ps_proc = None
        if not self._stop_flag.is_set():
            return False, f"PowerShell helper terminated (rc={rc})"
        return True, ""

    def _emit_powershell_snapshot(
        self, msg: dict[str, Any], art_bytes: Optional[bytes]
    ) -> None:
        aumid = str(msg.get("aumid", ""))
        title = str(msg.get("title", ""))
        artist = str(msg.get("artist", ""))
        album = str(msg.get("album", ""))
        status_name = str(msg.get("status", "CLOSED"))
        sessions_list = [
            (str(s), _friendly_app_name(str(s))) for s in msg.get("sessions", [])
        ]
        self._signals.snapshot_ready.emit(
            MediaSnapshot(
                session_id=str(msg.get("sid", "")),
                app_id=aumid,
                app_name=_friendly_app_name(aumid),
                title=title,
                artist=artist,
                album=album,
                status=status_name,
                is_playing=(status_name == "PLAYING"),
                position_sec=float(msg.get("pos", 0.0) or 0.0),
                duration_sec=float(msg.get("dur", 0.0) or 0.0),
                can_play_pause=bool(msg.get("can_pp", False)),
                can_next=bool(msg.get("can_next", False)),
                can_prev=bool(msg.get("can_prev", False)),
                can_seek=bool(msg.get("can_seek", False)),
                can_shuffle=bool(msg.get("can_shuf", False)),
                can_repeat=bool(msg.get("can_rep", False)),
                shuffle=bool(msg.get("shuf", False)),
                repeat_mode=str(msg.get("rep", "NONE")),
                art_key=artwork_key(aumid, title, artist, album),
                art_bytes=art_bytes,
                updated_mono=time.monotonic(),
                available_sessions=sessions_list,
            )
        )

    def _attach_session_handlers(self, sid: str, session: Any) -> None:
        if sid in self._session_tokens or self._loop is None:
            return
        loop = self._loop

        def _on_change(*_args) -> None:
            self._queue_winrt(loop, self._emit_snapshot)

        toks = []
        try:
            toks.append(("media", session.add_media_properties_changed(_on_change)))
            toks.append(("playback", session.add_playback_info_changed(_on_change)))
            toks.append(("timeline", session.add_timeline_properties_changed(_on_change)))
        except Exception:
            self._detach_session_handlers(session, toks)
            raise
        self._session_tokens[sid] = toks

    @staticmethod
    def _detach_session_handlers(session: Any, toks: list[tuple[str, Any]]) -> None:
        for kind, tok in toks:
            try:
                if kind == "media":
                    session.remove_media_properties_changed(tok)
                elif kind == "playback":
                    session.remove_playback_info_changed(tok)
                elif kind == "timeline":
                    session.remove_timeline_properties_changed(tok)
            except Exception:
                log.debug("Could not detach a media session handler", exc_info=True)

    async def _refresh_sessions(self) -> None:
        if self._manager is None:
            return
        sessions = list(self._manager.get_sessions())
        new_map: dict[str, Any] = {}
        for idx, s in enumerate(sessions):
            aumid = s.source_app_user_model_id or f"session_{idx}"
            sid = f"{aumid}#{idx}" if aumid in new_map else aumid
            new_map[sid] = s

        for old_sid, old_sess in list(self._sessions_by_id.items()):
            if new_map.get(old_sid) is not old_sess:
                toks = self._session_tokens.pop(old_sid, [])
                self._detach_session_handlers(old_sess, toks)

        self._sessions_by_id = new_map
        for sid, session in new_map.items():
            self._attach_session_handlers(sid, session)
        if self._selected_session_id not in self._sessions_by_id:
            cur = self._manager.get_current_session()
            if cur is not None:
                cur_aumid = cur.source_app_user_model_id or ""
                self._selected_session_id = next(
                    (k for k in new_map if k.startswith(cur_aumid)),
                    next(iter(new_map), None),
                )
            else:
                self._selected_session_id = next(iter(new_map), None)

        await self._emit_snapshot()

    async def _emit_snapshot(self) -> None:
        # WinRT events can overlap while track properties or thumbnails load.
        self._snapshot_revision += 1
        revision = self._snapshot_revision
        if self._stop_flag.is_set():
            return
        if not self._sessions_by_id or self._selected_session_id not in self._sessions_by_id:
            self._signals.snapshot_ready.emit(MediaSnapshot())
            return

        sid = self._selected_session_id
        session = self._sessions_by_id[sid]

        def still_current() -> bool:
            return (
                revision == self._snapshot_revision
                and not self._stop_flag.is_set()
                and self._selected_session_id == sid
                and self._sessions_by_id.get(sid) is session
            )

        aumid = session.source_app_user_model_id or sid
        app_name = _friendly_app_name(aumid)

        info = session.get_playback_info()
        tl = session.get_timeline_properties()
        try:
            props = await session.try_get_media_properties_async()
        except Exception:
            log.debug("Could not read track properties", exc_info=True)
            props = None
        if not still_current():
            return

        status_name = info.playback_status.name if info and info.playback_status else "CLOSED"
        controls = info.controls if info else None

        title = (props.title or "").strip() if props else ""
        artist = (props.artist or "").strip() if props else ""
        album = (props.album_title or "").strip() if props else ""

        art_key = artwork_key(aumid, title, artist, album)
        art_bytes: Optional[bytes] = None
        if props and props.thumbnail and (title or artist):
            art_bytes = await self._read_thumbnail(props.thumbnail)
            if not still_current():
                return

        pos_sec = max(0.0, tl.position.total_seconds()) if tl and tl.position else 0.0
        end_sec = max(0.0, tl.end_time.total_seconds()) if tl and tl.end_time else 0.0
        repeat_mode = info.auto_repeat_mode.name if info and info.auto_repeat_mode else "NONE"

        available = [(k, _friendly_app_name(k)) for k in self._sessions_by_id.keys()]
        snap = MediaSnapshot(
            session_id=sid,
            app_id=aumid,
            app_name=app_name,
            title=title,
            artist=artist,
            album=album,
            status=status_name,
            is_playing=(status_name == "PLAYING"),
            position_sec=pos_sec,
            duration_sec=end_sec,
            can_play_pause=bool(controls and (controls.is_play_pause_toggle_enabled or controls.is_play_enabled or controls.is_pause_enabled)),
            can_next=bool(controls and controls.is_next_enabled),
            can_prev=bool(controls and controls.is_previous_enabled),
            can_seek=bool(controls and controls.is_playback_position_enabled and end_sec > 0),
            can_shuffle=bool(controls and controls.is_shuffle_enabled),
            can_repeat=bool(controls and controls.is_repeat_enabled),
            shuffle=bool(info and info.is_shuffle_active),
            repeat_mode=repeat_mode,
            art_key=art_key,
            art_bytes=art_bytes,
            updated_mono=time.monotonic(),
            available_sessions=available,
        )
        self._signals.snapshot_ready.emit(snap)

        if props and (title or artist) and (sid, art_key) not in self._art_retry_tasks:
            validation = validate_thumbnail(art_bytes) if art_bytes else None
            if validation is None or validation.image is None:
                self._start_artwork_retry(snap)

    def _start_artwork_retry(self, snap: MediaSnapshot, app_icon: QImage | None = None) -> None:
        key = (snap.session_id, snap.art_key)
        if (
            self._stop_flag.is_set()
            or snap.session_id != self._selected_session_id
            or key in self._art_retry_tasks
        ):
            return
        self._art_retry_tasks[key] = asyncio.create_task(self._retry_artwork(snap, app_icon))

    async def _retry_artwork(
        self,
        snap: MediaSnapshot,
        app_icon: QImage | None = None,
    ) -> None:
        """Re-fetch properties after common browser artwork publication delays."""
        session_id, key = snap.session_id, snap.art_key
        try:
            retry_started = time.monotonic()
            for retry_at in (0.3, 1.0, 2.5):
                remaining = retry_at - (time.monotonic() - retry_started)
                if remaining > 0:
                    await asyncio.sleep(remaining)
                if self._stop_flag.is_set() or self._selected_session_id != session_id:
                    return
                session = self._sessions_by_id.get(session_id)
                if session is None:
                    return
                try:
                    props = await session.try_get_media_properties_async()
                except Exception:
                    log.debug("Could not refresh track properties for artwork", exc_info=True)
                    props = None
                title = (props.title or "").strip() if props else ""
                artist = (props.artist or "").strip() if props else ""
                album = (props.album_title or "").strip() if props else ""
                if artwork_key(snap.app_id, title, artist, album) != key:
                    return
                if not props or not props.thumbnail:
                    continue
                image_bytes = await self._read_thumbnail(props.thumbnail)
                if self._stop_flag.is_set() or self._sessions_by_id.get(session_id) is not session:
                    return
                if image_bytes:
                    if validate_thumbnail(image_bytes, app_icon=app_icon).image is None:
                        continue
                    self._signals.artwork_ready.emit(session_id, key, image_bytes)
                    return
        finally:
            self._art_retry_tasks.pop((session_id, key), None)

    def _schedule_artwork_retry(self, snap: MediaSnapshot, app_icon: QImage) -> None:
        """Retry browser metadata after rejecting a transient app-icon thumbnail."""
        loop = self._loop
        if loop is None or not loop.is_running() or not snap.session_id:
            return
        try:
            loop.call_soon_threadsafe(self._start_artwork_retry, snap, QImage(app_icon))
        except RuntimeError:
            log.debug("Could not schedule a delayed media-art retry", exc_info=True)

    async def _read_thumbnail(self, thumb_ref: Any) -> Optional[bytes]:
        import importlib

        try:
            streams = importlib.import_module(f"{self._winrt_pkg or 'winrt'}.windows.storage.streams")
            with closing(await thumb_ref.open_read_async()) as stream:
                size = int(stream.size)
                if size <= 0 or size > 5 * 1024 * 1024:
                    return None
                with closing(streams.DataReader(stream.get_input_stream_at(0))) as reader:
                    loaded = await reader.load_async(size)
                    buf = bytearray(loaded)
                    reader.read_bytes(buf)
                    return bytes(buf)
        except Exception:
            log.debug("Could not read SMTC thumbnail", exc_info=True)
            return None

    def _send_ps_cmd(self, payload: dict[str, Any]) -> None:
        proc = self._ps_proc
        if proc is not None and proc.stdin:
            try:
                proc.stdin.write(json.dumps(payload) + "\n")
                proc.stdin.flush()
            except (OSError, TypeError, ValueError, RecursionError):
                log.debug("Could not send a media playback command", exc_info=True)

    def _dispatch_control(self, action: str, arg: Any = None) -> None:
        if self._stop_flag.is_set():
            return
        if self._ps_proc is not None and self._smtc_available:
            self._send_ps_cmd({"cmd": action, "arg": arg})
            return
        if not self._smtc_available:
            self._send_media_vk(action)
            return
        self._queue_winrt(self._loop, self._exec_control, action, arg)

    @staticmethod
    def _send_media_vk(action: str) -> None:
        import ctypes

        vk_map = {"play_pause": 0xB3, "next": 0xB0, "prev": 0xB1}
        vk = vk_map.get(action)
        if not vk:
            return
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.keybd_event(vk, 0, 0, 0)
        user32.keybd_event(vk, 0, 2, 0)

    async def _exec_control(self, action: str, arg: Any) -> None:
        import importlib

        media_mod = importlib.import_module(f"{self._winrt_pkg or 'winrt'}.windows.media")
        ARM = media_mod.MediaPlaybackAutoRepeatMode

        sid = self._selected_session_id
        session = self._sessions_by_id.get(sid) if sid else None
        if session is None:
            return

        try:
            if action == "play_pause":
                await session.try_toggle_play_pause_async()
            elif action == "next":
                await session.try_skip_next_async()
            elif action == "prev":
                await session.try_skip_previous_async()
            elif action == "seek" and arg is not None:
                ticks = int(float(arg) * 10_000_000)
                await session.try_change_playback_position_async(ticks)
            elif action == "shuffle":
                await session.try_change_shuffle_active_async(not self._snapshot.shuffle)
            elif action == "repeat":
                nxt = {
                    "NONE": ARM.LIST,
                    "LIST": ARM.TRACK,
                    "TRACK": ARM.NONE,
                }.get(self._snapshot.repeat_mode, ARM.LIST)
                await session.try_change_auto_repeat_mode_async(nxt)
        except Exception:
            log.debug("Media action '%s' failed", action, exc_info=True)
