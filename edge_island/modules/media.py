"""Event-driven Windows SMTC media controller, album art tinting, and multi-session switcher."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from io import BytesIO
import threading
import time
from typing import Any, Optional

from PySide6.QtCore import QFileInfo, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QFont, QImage, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFileIconProvider,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from edge_island.core.activity_manager import Activity
from edge_island.core.logger import get_logger
from edge_island.core.module_base import IslandModule, ModuleContext
from edge_island.ui.widgets.icons import make_icon, make_pixmap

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


def _extract_dominant_hex(raw_bytes: bytes) -> Optional[str]:
    """Extract a vibrant dominant hex color from album art bytes."""
    try:
        from PIL import Image

        with Image.open(BytesIO(raw_bytes)) as img:
            small = img.convert("RGB").resize((24, 24), Image.Resampling.BILINEAR)
            pixels = list(small.getdata())
    except Exception:
        return None

    best_score = -1.0
    best_rgb: Optional[tuple[int, int, int]] = None
    total_r = total_g = total_b = 0

    for r, g, b in pixels:
        total_r += r
        total_g += g
        total_b += b
        mx = max(r, g, b)
        mn = min(r, g, b)
        sat = (mx - mn) / 255.0
        lum = (r * 0.299 + g * 0.587 + b * 0.114) / 255.0
        # Prefer saturated, mid-luminance colors over dark/white backgrounds
        lum_weight = 1.0 - abs(lum - 0.55) * 1.4
        score = sat * max(0.15, lum_weight)
        if score > best_score:
            best_score = score
            best_rgb = (r, g, b)

    if best_rgb is not None and best_score > 0.12:
        return f"#{best_rgb[0]:02X}{best_rgb[1]:02X}{best_rgb[2]:02X}"
    if pixels:
        n = len(pixels)
        return f"#{total_r // n:02X}{total_g // n:02X}{total_b // n:02X}"
    return None


def _format_duration(seconds: float) -> str:
    sec = max(0, int(seconds))
    m, s = divmod(sec, 60)
    h, m = divmod(m, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


@dataclass
class MediaSnapshot:
    session_id: str = ""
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
    art_key: str = ""
    art_bytes: Optional[bytes] = None
    tint_hex: Optional[str] = None
    updated_mono: float = 0.0
    available_sessions: list[tuple[str, str]] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.available_sessions is None:
            self.available_sessions = []


class _MediaSignals(QObject):
    snapshot_ready = Signal(object)


class MediaModule(IslandModule):
    id = "media"
    name = "Now Playing"
    description = "Event-driven Windows SMTC media controls, album art tint, and session switcher."
    priority = 60
    default_enabled = True

    def __init__(self) -> None:
        super().__init__()
        self._signals = _MediaSignals()
        self._signals.snapshot_ready.connect(self._apply_snapshot)

        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._stop_event: Optional[asyncio.Event] = None
        self._manager = None
        self._sessions_by_id: dict[str, Any] = {}
        self._session_tokens: dict[str, list[tuple[str, Any]]] = {}
        self._selected_session_id: Optional[str] = None
        self._mgr_tokens: list[tuple[str, Any]] = []

        self._snapshot = MediaSnapshot()
        self._art_cache: dict[str, tuple[QPixmap, Optional[str]]] = {}
        self._app_icon_cache: dict[str, QPixmap] = {}
        self._icon_provider = QFileIconProvider()
        self._seeking = False
        self._island_visible = True
        self._smtc_available = True

        self._tick_timer = QTimer()
        self._tick_timer.setInterval(1000)
        self._tick_timer.timeout.connect(self._on_progress_tick)

        # Compact UI
        self._compact: Optional[QWidget] = None
        self._c_art: Optional[QLabel] = None
        self._c_title: Optional[QLabel] = None
        self._c_play: Optional[QPushButton] = None

        # Expanded UI
        self._expanded: Optional[QWidget] = None
        self._e_session_box: Optional[QComboBox] = None
        self._e_art: Optional[QLabel] = None
        self._e_title: Optional[QLabel] = None
        self._e_artist: Optional[QLabel] = None
        self._e_app: Optional[QLabel] = None
        self._e_pos_lbl: Optional[QLabel] = None
        self._e_dur_lbl: Optional[QLabel] = None
        self._e_seek: Optional[QSlider] = None
        self._e_shuffle: Optional[QPushButton] = None
        self._e_prev: Optional[QPushButton] = None
        self._e_play: Optional[QPushButton] = None
        self._e_next: Optional[QPushButton] = None
        self._e_repeat: Optional[QPushButton] = None
        self._updating_session_box = False

    def start(self, ctx: ModuleContext) -> None:
        self.ctx = ctx
        ctx.event_bus.subscribe("media_action", self._on_media_action)
        ctx.event_bus.subscribe("island_state_changed", self._on_island_state)
        ctx.event_bus.subscribe("island_paused", self._on_island_paused)
        ctx.event_bus.subscribe("theme_reloaded", self._on_theme_reloaded)

        self._thread = threading.Thread(
            target=self._run_worker,
            name="EdgeIsland-SMTC",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._tick_timer.stop()
        if self.ctx:
            self.ctx.event_bus.unsubscribe("media_action", self._on_media_action)
            self.ctx.event_bus.unsubscribe("island_state_changed", self._on_island_state)
            self.ctx.event_bus.unsubscribe("island_paused", self._on_island_paused)
            self.ctx.event_bus.unsubscribe("theme_reloaded", self._on_theme_reloaded)
            self.ctx.activity_manager.clear_source(self.id)

        if self._loop and self._stop_event:
            try:
                self._loop.call_soon_threadsafe(self._stop_event.set)
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None

    def is_active(self) -> bool:
        return bool(self._snapshot.title) and self._snapshot.status in ("PLAYING", "PAUSED", "OPENED")

    def compact_view(self) -> Optional[QWidget]:
        if self._compact is None:
            w = QWidget()
            lay = QHBoxLayout(w)
            lay.setContentsMargins(2, 0, 2, 0)
            lay.setSpacing(8)

            self._c_art = QLabel("")
            self._c_art.setFixedSize(24, 24)
            self._c_art.setAlignment(Qt.AlignmentFlag.AlignCenter)

            self._c_title = QLabel("No media")
            self._c_title.setMinimumWidth(60)

            self._c_play = QPushButton("")
            self._c_play.setFixedSize(26, 24)
            self._c_play.setToolTip("Play / Pause")
            self._c_play.clicked.connect(lambda: self._dispatch_control("play_pause"))

            lay.addWidget(self._c_art)
            lay.addWidget(self._c_title, 1)
            lay.addWidget(self._c_play)
            self._compact = w
        self._sync_ui()
        return self._compact

    def expanded_view(self) -> Optional[QWidget]:
        if self._expanded is None:
            w = QWidget()
            root = QVBoxLayout(w)
            root.setContentsMargins(2, 2, 2, 2)
            root.setSpacing(8)

            # Top row: album art + track info + session switcher
            top = QHBoxLayout()
            top.setSpacing(10)

            self._e_art = QLabel("")
            self._e_art.setFixedSize(64, 64)
            self._e_art.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._e_art.setStyleSheet("border-radius: 10px; background: rgba(128, 128, 128, 0.14);")

            info = QVBoxLayout()
            info.setSpacing(2)

            meta_row = QHBoxLayout()
            self._e_app = QLabel("Media")
            self._e_app.setProperty("muted", True)
            self._e_session_box = QComboBox()
            self._e_session_box.setMaximumWidth(150)
            self._e_session_box.setToolTip("Switch active media source")
            self._e_session_box.currentIndexChanged.connect(self._on_session_selected)
            meta_row.addWidget(self._e_app, 1)
            meta_row.addWidget(self._e_session_box)

            self._e_title = QLabel("Nothing playing")
            tf = QFont()
            tf.setBold(True)
            self._e_title.setFont(tf)

            self._e_artist = QLabel("Play audio in Spotify, Chrome, VLC, etc.")
            self._e_artist.setProperty("muted", True)

            info.addLayout(meta_row)
            info.addWidget(self._e_title)
            info.addWidget(self._e_artist)
            info.addStretch(1)

            top.addWidget(self._e_art)
            top.addLayout(info, 1)
            root.addLayout(top)

            # Progress row
            prog = QHBoxLayout()
            prog.setSpacing(6)
            self._e_pos_lbl = QLabel("0:00")
            self._e_pos_lbl.setProperty("muted", True)
            self._e_pos_lbl.setFixedWidth(38)

            self._e_seek = QSlider(Qt.Orientation.Horizontal)
            self._e_seek.setRange(0, 1000)
            self._e_seek.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
            self._e_seek.sliderReleased.connect(self._on_seek_released)

            self._e_dur_lbl = QLabel("0:00")
            self._e_dur_lbl.setProperty("muted", True)
            self._e_dur_lbl.setFixedWidth(38)
            self._e_dur_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

            prog.addWidget(self._e_pos_lbl)
            prog.addWidget(self._e_seek, 1)
            prog.addWidget(self._e_dur_lbl)
            root.addLayout(prog)

            # Transport controls
            ctrls = QHBoxLayout()
            ctrls.setSpacing(8)
            self._e_shuffle = QPushButton("")
            self._e_shuffle.setFixedSize(32, 28)
            self._e_shuffle.setCheckable(True)
            self._e_shuffle.setToolTip("Toggle shuffle")
            self._e_shuffle.clicked.connect(lambda: self._dispatch_control("shuffle"))

            self._e_prev = QPushButton("")
            self._e_prev.setFixedSize(38, 30)
            self._e_prev.setToolTip("Previous track")
            self._e_prev.clicked.connect(lambda: self._dispatch_control("prev"))

            self._e_play = QPushButton("")
            self._e_play.setFixedSize(46, 32)
            self._e_play.setToolTip("Play / Pause")
            self._e_play.clicked.connect(lambda: self._dispatch_control("play_pause"))

            self._e_next = QPushButton("")
            self._e_next.setFixedSize(38, 30)
            self._e_next.setToolTip("Next track")
            self._e_next.clicked.connect(lambda: self._dispatch_control("next"))

            self._e_repeat = QPushButton("")
            self._e_repeat.setFixedSize(32, 28)
            self._e_repeat.setCheckable(True)
            self._e_repeat.setToolTip("Cycle repeat mode")
            self._e_repeat.clicked.connect(lambda: self._dispatch_control("repeat"))

            ctrls.addStretch(1)
            ctrls.addWidget(self._e_shuffle)
            ctrls.addWidget(self._e_prev)
            ctrls.addWidget(self._e_play)
            ctrls.addWidget(self._e_next)
            ctrls.addWidget(self._e_repeat)
            ctrls.addStretch(1)
            root.addLayout(ctrls)

            self._expanded = w
        self._sync_ui()
        return self._expanded

    def _run_worker(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._stop_event = asyncio.Event()
        try:
            loop.run_until_complete(self._async_main())
        except Exception:
            log.exception("SMTC worker loop crashed")
        finally:
            loop.close()
            self._loop = None

    async def _async_main(self) -> None:
        try:
            from winrt.windows.media.control import (
                GlobalSystemMediaTransportControlsSessionManager as SM,
            )

            self._manager = await SM.request_async()
        except Exception as exc:
            log.warning("Windows SMTC unavailable (%s); using Win32 media-key fallback", exc)
            self._smtc_available = False
            self._signals.snapshot_ready.emit(
                MediaSnapshot(
                    app_name="Media Keys",
                    title="",
                    artist="SMTC unavailable (Win32 media-key fallback active)",
                    status="CLOSED",
                    can_play_pause=True,
                    can_next=True,
                    can_prev=True,
                )
            )
            return

        loop = asyncio.get_running_loop()

        def _schedule_refresh(*_args) -> None:
            loop.call_soon_threadsafe(lambda: asyncio.create_task(self._refresh_sessions()))

        self._mgr_tokens.append(
            ("sessions", self._manager.add_sessions_changed(_schedule_refresh))
        )
        self._mgr_tokens.append(
            ("current", self._manager.add_current_session_changed(_schedule_refresh))
        )

        await self._refresh_sessions()
        assert self._stop_event is not None
        await self._stop_event.wait()

        # Cleanup WinRT handlers
        for sid, toks in list(self._session_tokens.items()):
            sess = self._sessions_by_id.get(sid)
            if sess is not None:
                self._detach_session_handlers(sess, toks)
        self._session_tokens.clear()

        for kind, tok in self._mgr_tokens:
            try:
                if kind == "sessions":
                    self._manager.remove_sessions_changed(tok)
                else:
                    self._manager.remove_current_session_changed(tok)
            except Exception:
                pass
        self._mgr_tokens.clear()

    def _attach_session_handlers(self, sid: str, session: Any) -> None:
        if sid in self._session_tokens or self._loop is None:
            return
        loop = self._loop

        def _on_change(*_args) -> None:
            loop.call_soon_threadsafe(lambda: asyncio.create_task(self._emit_snapshot()))

        toks = [
            ("media", session.add_media_properties_changed(_on_change)),
            ("playback", session.add_playback_info_changed(_on_change)),
            ("timeline", session.add_timeline_properties_changed(_on_change)),
        ]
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
                pass

    async def _refresh_sessions(self) -> None:
        if self._manager is None:
            return
        sessions = list(self._manager.get_sessions())
        new_map: dict[str, Any] = {}
        for idx, s in enumerate(sessions):
            aumid = s.source_app_user_model_id or f"session_{idx}"
            sid = f"{aumid}#{idx}" if aumid in new_map else aumid
            new_map[sid] = s
            if sid not in self._sessions_by_id:
                self._attach_session_handlers(sid, s)

        for old_sid, old_sess in list(self._sessions_by_id.items()):
            if old_sid not in new_map:
                toks = self._session_tokens.pop(old_sid, [])
                self._detach_session_handlers(old_sess, toks)

        self._sessions_by_id = new_map
        if self._selected_session_id not in self._sessions_by_id:
            cur = self._manager.get_current_session()
            if cur is not None:
                cur_aumid = cur.source_app_user_model_id or ""
                self._selected_session_id = next(
                    (k for k, v in new_map.items() if k.startswith(cur_aumid)),
                    next(iter(new_map), None),
                )
            else:
                self._selected_session_id = next(iter(new_map), None)

        await self._emit_snapshot()

    async def _emit_snapshot(self) -> None:
        if not self._sessions_by_id or self._selected_session_id not in self._sessions_by_id:
            self._signals.snapshot_ready.emit(MediaSnapshot())
            return

        sid = self._selected_session_id
        session = self._sessions_by_id[sid]
        aumid = session.source_app_user_model_id or sid
        app_name = _friendly_app_name(aumid)

        info = session.get_playback_info()
        tl = session.get_timeline_properties()
        try:
            props = await session.try_get_media_properties_async()
        except Exception:
            props = None

        status_name = info.playback_status.name if info and info.playback_status else "CLOSED"
        controls = info.controls if info else None

        title = (props.title or "").strip() if props else ""
        artist = (props.artist or "").strip() if props else ""
        album = (props.album_title or "").strip() if props else ""

        art_key = f"{title}|{artist}|{album}" if (title or artist) else ""
        art_bytes: Optional[bytes] = None
        tint_hex: Optional[str] = None
        if props and props.thumbnail and art_key and art_key not in self._art_cache:
            art_bytes = await self._read_thumbnail(props.thumbnail)
            if art_bytes:
                tint_hex = _extract_dominant_hex(art_bytes)
        elif art_key in self._art_cache:
            tint_hex = self._art_cache[art_key][1]

        pos_sec = max(0.0, tl.position.total_seconds()) if tl and tl.position else 0.0
        end_sec = max(0.0, tl.end_time.total_seconds()) if tl and tl.end_time else 0.0
        repeat_mode = info.auto_repeat_mode.name if info and info.auto_repeat_mode else "NONE"

        available = [(k, _friendly_app_name(k)) for k in self._sessions_by_id.keys()]
        snap = MediaSnapshot(
            session_id=sid,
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
            tint_hex=tint_hex,
            updated_mono=time.monotonic(),
            available_sessions=available,
        )
        self._signals.snapshot_ready.emit(snap)

    @staticmethod
    async def _read_thumbnail(thumb_ref: Any) -> Optional[bytes]:
        from winrt.windows.storage.streams import DataReader

        try:
            stream = await thumb_ref.open_read_async()
            size = int(stream.size)
            if size <= 0 or size > 5 * 1024 * 1024:
                stream.close()
                return None
            reader = DataReader(stream.get_input_stream_at(0))
            loaded = await reader.load_async(size)
            buf = bytearray(loaded)
            reader.read_bytes(buf)
            reader.close()
            stream.close()
            return bytes(buf)
        except Exception:
            log.debug("Could not read SMTC thumbnail", exc_info=True)
            return None

    def _apply_snapshot(self, snap: MediaSnapshot) -> None:
        if snap.art_bytes and snap.art_key:
            qimg = QImage.fromData(snap.art_bytes)
            if not qimg.isNull():
                pix = QPixmap.fromImage(qimg).scaled(
                    64,
                    64,
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
                if len(self._art_cache) > 24:
                    self._art_cache.clear()
                self._art_cache[snap.art_key] = (pix, snap.tint_hex)

        self._snapshot = snap
        self._sync_ui()
        self._update_tick_timer()

        if self.ctx:
            self.ctx.event_bus.emit("media_updated", snap)
            self.ctx.event_bus.emit("media_tint_changed", snap.tint_hex or "")

            if snap.title and snap.status in ("PLAYING", "PAUSED"):
                self.ctx.activity_manager.push(
                    Activity(
                        id="media_now_playing",
                        source=self.id,
                        priority=self.priority,
                        title=snap.title,
                        subtitle=snap.artist or snap.app_name,
                        compact_widget=self.compact_view(),
                        tint_color=snap.tint_hex,
                        duration_ms=0,
                    )
                )
            else:
                self.ctx.activity_manager.remove("media_now_playing")

    def _update_tick_timer(self) -> None:
        should_run = self._snapshot.is_playing and self._island_visible and self._snapshot.duration_sec > 0
        if should_run and not self._tick_timer.isActive():
            self._tick_timer.start()
        elif not should_run and self._tick_timer.isActive():
            self._tick_timer.stop()

    def _on_progress_tick(self) -> None:
        if not self._snapshot.is_playing or self._seeking:
            return
        elapsed = time.monotonic() - self._snapshot.updated_mono
        cur = min(self._snapshot.duration_sec, self._snapshot.position_sec + elapsed)
        if self._e_pos_lbl:
            self._e_pos_lbl.setText(_format_duration(cur))
        if self._e_seek and self._snapshot.duration_sec > 0:
            val = int((cur / self._snapshot.duration_sec) * 1000)
            self._e_seek.blockSignals(True)
            self._e_seek.setValue(val)
            self._e_seek.blockSignals(False)

    def _on_theme_reloaded(self, _event: str, _data: Any) -> None:
        self._sync_ui()

    def _sync_ui(self) -> None:
        s = self._snapshot
        pix = self._art_cache.get(s.art_key, (None, None))[0]
        fg = str(self.ctx.theme.data.get("text_primary", "#F4F6FB")) if self.ctx else "#F4F6FB"
        muted = str(self.ctx.theme.data.get("text_secondary", "#9BA5BB")) if self.ctx else "#9BA5BB"

        if self._compact is not None:
            if pix is not None and not pix.isNull():
                self._c_art.setPixmap(pix.scaled(22, 22, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            else:
                self._c_art.setPixmap(make_pixmap("music", muted, 16))
            display = f"{s.title} — {s.artist}" if (s.title and s.artist) else (s.title or "No media")
            compact_w = int(self.ctx.config.get("sizes", "compact_width", default=290)) if self.ctx else 290
            elided = self._c_title.fontMetrics().elidedText(
                display, Qt.TextElideMode.ElideRight, max(80, compact_w - 92)
            )
            self._c_title.setText(elided)
            self._c_title.setToolTip(display)
            self._c_play.setIcon(make_icon("pause" if s.is_playing else "play", fg, 14))

        if self._expanded is not None:
            if pix is not None and not pix.isNull():
                self._e_art.setPixmap(pix)
            else:
                self._e_art.setPixmap(make_pixmap("music", muted, 28))

            self._e_app.setText(s.app_name or "Media")
            self._e_title.setText(s.title or ("Media Controls" if not self._smtc_available else "Nothing playing"))
            sub = s.artist
            if s.album and s.artist:
                sub = f"{s.artist} · {s.album}"
            elif s.album:
                sub = s.album
            self._e_artist.setText(sub or "Play audio in Spotify, Chrome, VLC, etc.")

            self._e_play.setIcon(make_icon("pause" if s.is_playing else "play", fg, 16))
            self._e_prev.setIcon(make_icon("prev", fg, 14))
            self._e_next.setIcon(make_icon("next", fg, 14))
            self._e_shuffle.setIcon(make_icon("shuffle", fg, 14))
            rep_name = "repeat_one" if s.repeat_mode == "TRACK" else "repeat"
            self._e_repeat.setIcon(make_icon(rep_name, fg, 14))

            self._e_play.setEnabled(s.can_play_pause or bool(s.session_id) or not self._smtc_available)
            self._e_next.setEnabled(s.can_next or not self._smtc_available)
            self._e_prev.setEnabled(s.can_prev or not self._smtc_available)
            self._e_shuffle.setEnabled(s.can_shuffle)
            self._e_repeat.setEnabled(s.can_repeat)
            self._e_shuffle.setChecked(bool(s.shuffle))
            self._e_repeat.setChecked(s.repeat_mode in ("TRACK", "LIST"))

            self._e_seek.setEnabled(s.can_seek)
            self._e_dur_lbl.setText(_format_duration(s.duration_sec))
            self._e_pos_lbl.setText(_format_duration(s.position_sec))
            if s.duration_sec > 0 and not self._seeking:
                self._e_seek.blockSignals(True)
                self._e_seek.setValue(int((s.position_sec / s.duration_sec) * 1000))
                self._e_seek.blockSignals(False)
            elif s.duration_sec <= 0:
                self._e_seek.setValue(0)

            self._updating_session_box = True
            try:
                self._e_session_box.clear()
                for sid, label in s.available_sessions:
                    self._e_session_box.addItem(label, sid)
                idx = self._e_session_box.findData(s.session_id)
                if idx >= 0:
                    self._e_session_box.setCurrentIndex(idx)
                self._e_session_box.setVisible(len(s.available_sessions) > 1)
            finally:
                self._updating_session_box = False

    def _on_session_selected(self, idx: int) -> None:
        if self._updating_session_box or idx < 0 or self._e_session_box is None:
            return
        sid = self._e_session_box.itemData(idx)
        if sid and sid != self._selected_session_id and self._loop is not None:
            self._selected_session_id = str(sid)
            asyncio.run_coroutine_threadsafe(self._emit_snapshot(), self._loop)

    def _on_seek_released(self) -> None:
        self._seeking = False
        if not self._e_seek or self._snapshot.duration_sec <= 0:
            return
        ratio = self._e_seek.value() / 1000.0
        target_sec = ratio * self._snapshot.duration_sec
        self._dispatch_control("seek", target_sec)

    def _dispatch_control(self, action: str, arg: Any = None) -> None:
        if not self._smtc_available or self._loop is None:
            self._send_media_vk(action)
            return
        asyncio.run_coroutine_threadsafe(self._exec_control(action, arg), self._loop)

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
        from winrt.windows.media import MediaPlaybackAutoRepeatMode as ARM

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

    def _on_media_action(self, _event: str, payload: Any) -> None:
        if isinstance(payload, str):
            self._dispatch_control(payload)
        elif isinstance(payload, dict):
            self._dispatch_control(str(payload.get("action", "")), payload.get("arg"))

    def _on_island_state(self, _event: str, state: Any) -> None:
        self._island_visible = state != "hidden"
        self._update_tick_timer()

    def _on_island_paused(self, _event: str, paused: Any) -> None:
        self._island_visible = not bool(paused)
        self._update_tick_timer()
