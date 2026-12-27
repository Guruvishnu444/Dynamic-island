"""Event-driven Windows SMTC media controller, album art tinting, and multi-session switcher."""

from __future__ import annotations

import asyncio
import math
import subprocess
import threading
import time
from typing import Any, Optional

from PySide6.QtCore import (
    QEasingCurve,
    QFileInfo,
    QObject,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFileIconProvider,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)
import psutil

from edge_island.core.activity_manager import Activity
from edge_island.core.logger import get_logger
from edge_island.core.module_base import IslandModule, ModuleContext
from edge_island.core.theme import THEME_COLORS, contrast_text_for, qcolor_from_hex, qt_css_color
from edge_island.core.winutil import system_reduced_motion
from edge_island.modules._media_backend import MediaBackendMixin, MediaSnapshot
from edge_island.modules._media_widgets import (
    _FeedbackButton,
    _MarqueeLabel,
    _MusicSpectrumWidget,
    _ProgressSlider,
)
from edge_island.modules.media_art import (
    ArtworkKey,
    ArtworkMemoryCache,
    choose_artist_album_text,
    ease_bar_value,
    validate_thumbnail,
)
from edge_island.ui.widgets.icons import make_icon

log = get_logger("modules.media")

_APP_EXE_MAP = {
    "spotify": "spotify.exe",
    "chrome": "chrome.exe",
    "msedge": "msedge.exe",
    "firefox": "firefox.exe",
    "brave": "brave.exe",
    "opera": "opera.exe",
    "vlc": "vlc.exe",
}


def _format_duration(seconds: float) -> str:
    sec = max(0, int(seconds))
    m, s = divmod(sec, 60)
    h, m = divmod(m, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


class _MediaSignals(QObject):
    snapshot_ready = Signal(object)
    fallback_notice = Signal(str)


class MediaModule(MediaBackendMixin, IslandModule):
    id = "media"
    name = "Now Playing"
    description = "Event-driven Windows SMTC media controls, album art tint, and session switcher."
    priority = 60
    default_enabled = True

    def __init__(self) -> None:
        super().__init__()
        self._signals = _MediaSignals()
        self._signals.snapshot_ready.connect(self._apply_snapshot)
        self._signals.fallback_notice.connect(self._show_fallback_notice)

        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._stop_event: Optional[asyncio.Event] = None
        self._stop_flag = threading.Event()
        self._ps_proc: Optional[subprocess.Popen[str]] = None
        self._winrt_pkg: str = ""
        self.backend_name: str = "Initializing"
        self._backend_detail: str = ""
        self._fallback_notified: bool = False
        self._manager = None
        self._sessions_by_id: dict[str, Any] = {}
        self._session_tokens: dict[str, list[tuple[str, Any]]] = {}
        self._selected_session_id: Optional[str] = None
        self._mgr_tokens: list[tuple[str, Any]] = []

        self._snapshot = MediaSnapshot()
        self._art_cache = ArtworkMemoryCache(capacity=24)
        self._art_retry_tasks: dict[ArtworkKey, Any] = {}
        self._app_icon_cache: dict[str, QImage] = {}
        self._icon_provider = QFileIconProvider()
        self._art_source = "placeholder"
        self._art_bytes_size = 0
        self._art_pixel_size = "none"
        self._art_diag_key: tuple[Any, ...] | None = None
        self._seeking = False
        self._island_visible = False
        self._island_state = "idle"
        self._media_page_visible = False
        self._paused = False
        self._music_visualizer_seed = 1
        self._music_fade_until = 0.0
        self._spectrum_bins: list[float] = []
        self._music_levels = [0.035] * 24
        self._last_anim_tick = time.monotonic()
        self._vinyl_angle = 0.0
        self._vinyl_velocity = 0.0
        self._smtc_available = False

        self._tick_timer = QTimer()
        self._tick_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._tick_timer.setInterval(33)
        self._tick_timer.timeout.connect(self._on_progress_tick)

        # Expanded UI
        self._expanded: Optional[QWidget] = None
        self._e_session_box: Optional[QComboBox] = None
        self._e_art: Optional[QLabel] = None
        self._e_art_old: Optional[QLabel] = None
        self._e_visualizer: Optional[_MusicSpectrumWidget] = None
        self._art_fade_effect: Optional[QGraphicsOpacityEffect] = None
        self._art_fade_animation: Optional[QPropertyAnimation] = None
        self._e_title: Optional[_MarqueeLabel] = None
        self._e_artist: Optional[_MarqueeLabel] = None
        self._title_fade_effect: Optional[QGraphicsOpacityEffect] = None
        self._artist_fade_effect: Optional[QGraphicsOpacityEffect] = None
        self._title_fade_animation: Optional[QPropertyAnimation] = None
        self._artist_fade_animation: Optional[QPropertyAnimation] = None
        self._title_slide_animation: Optional[QVariantAnimation] = None
        self._artist_slide_animation: Optional[QVariantAnimation] = None
        self._progress_animation: Optional[QPropertyAnimation] = None
        self._play_fade_effect: Optional[QGraphicsOpacityEffect] = None
        self._play_fade_animation: Optional[QPropertyAnimation] = None
        self._e_app: Optional[_MarqueeLabel] = None
        self._e_app_icon: Optional[QLabel] = None
        self._e_pos_lbl: Optional[QLabel] = None
        self._e_dur_lbl: Optional[QLabel] = None
        self._e_seek: Optional[QSlider] = None
        self._e_shuffle: Optional[QPushButton] = None
        self._e_prev: Optional[QPushButton] = None
        self._e_play: Optional[QPushButton] = None
        self._e_next: Optional[QPushButton] = None
        self._e_repeat: Optional[QPushButton] = None
        self._updating_session_box = False
        self._session_choices: tuple[tuple[str, str], ...] = ()

    def status_reason(self) -> str:
        if self._backend_detail:
            return f"{self.backend_name}: {self._backend_detail}"
        return self.backend_name

    def start(self, ctx: ModuleContext) -> None:
        self.ctx = ctx
        self._stop_flag.clear()
        ctx.event_bus.subscribe("media_action", self._on_media_action)
        ctx.event_bus.subscribe("island_state_changed", self._on_island_state)
        ctx.event_bus.subscribe("island_paused", self._on_island_paused)
        ctx.event_bus.subscribe("current_page_changed", self._on_current_page_changed)
        ctx.event_bus.subscribe("visualizer_levels", self._on_visualizer_levels)
        ctx.event_bus.subscribe("theme_reloaded", self._on_theme_reloaded)

        self._thread = threading.Thread(
            target=self._run_worker,
            name="EdgeIsland-SMTC",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._tick_timer.stop()
        self._stop_flag.set()
        if self.ctx:
            self.ctx.event_bus.unsubscribe("media_action", self._on_media_action)
            self.ctx.event_bus.unsubscribe("island_state_changed", self._on_island_state)
            self.ctx.event_bus.unsubscribe("island_paused", self._on_island_paused)
            self.ctx.event_bus.unsubscribe("current_page_changed", self._on_current_page_changed)
            self.ctx.event_bus.unsubscribe("visualizer_levels", self._on_visualizer_levels)
            self.ctx.event_bus.unsubscribe("theme_reloaded", self._on_theme_reloaded)
            self.ctx.activity_manager.clear_source(self.id)

        if self._ps_proc is not None:
            try:
                if self._ps_proc.stdin:
                    self._ps_proc.stdin.write('{"cmd":"quit"}\n')
                    self._ps_proc.stdin.flush()
            except Exception:
                pass
            try:
                self._ps_proc.terminate()
            except Exception:
                pass
            self._ps_proc = None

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

    def expanded_view(self) -> Optional[QWidget]:
        if self._expanded is None:
            w = QWidget()
            root = QVBoxLayout(w)
            root.setContentsMargins(2, 0, 2, 0)
            root.setSpacing(0)

            # Top row: album art + track info + session switcher
            top = QHBoxLayout()
            top.setSpacing(13)

            self._e_art = QLabel("")
            self._e_art.setFixedSize(64, 64)
            self._e_art.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._e_art_old = QLabel(self._e_art)
            self._e_art_old.setGeometry(self._e_art.rect())
            self._e_art_old.hide()
            self._art_fade_effect = QGraphicsOpacityEffect(self._e_art_old)
            self._e_art_old.setGraphicsEffect(self._art_fade_effect)
            self._art_fade_animation = QPropertyAnimation(self._art_fade_effect, b"opacity", self._e_art_old)
            self._art_fade_animation.setDuration(200)
            self._art_fade_animation.setStartValue(1.0)
            self._art_fade_animation.setEndValue(0.0)
            self._art_fade_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._art_fade_animation.finished.connect(self._e_art_old.hide)
            info = QVBoxLayout()
            info.setSpacing(2)
            info.addStretch(1)

            meta_row = QHBoxLayout()
            self._e_app = _MarqueeLabel("Media")
            self._e_app.setProperty("muted", True)
            self._e_app.setMinimumWidth(0)
            self._e_app.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            self._e_app_icon = QLabel()
            self._e_app_icon.setFixedSize(16, 16)
            self._e_app_icon.hide()
            self._e_session_box = QComboBox()
            self._e_session_box.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            self._e_session_box.setFixedHeight(22)
            self._e_session_box.setStyleSheet("QComboBox { font-size: 11px; padding: 1px 6px; }")
            self._e_session_box.setAccessibleName("Media source")
            self._e_session_box.setToolTip("Switch active media source")
            self._e_session_box.currentIndexChanged.connect(self._on_session_selected)
            meta_row.addWidget(self._e_app_icon)
            meta_row.addWidget(self._e_app, 1)
            meta_row.addWidget(self._e_session_box, 1)

            self._e_title = _MarqueeLabel("Nothing playing")
            self._e_title.setObjectName("TrackTitle")
            # Keep the text column open even when every source control is hidden.
            self._e_title.setMinimumWidth(90)
            self._e_title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            tf = QFont()
            tf.setBold(True)
            tf.setFamilies([
                "Segoe UI Variable", "Segoe UI", "Nirmala UI", "Segoe UI Symbol", "Segoe UI Emoji"
            ])
            self._e_title.setFont(tf)
            self._title_fade_effect = QGraphicsOpacityEffect(self._e_title)
            self._title_fade_effect.setOpacity(1.0)
            self._e_title.setGraphicsEffect(self._title_fade_effect)
            self._title_fade_animation = QPropertyAnimation(self._title_fade_effect, b"opacity", self._e_title)
            self._title_fade_animation.setDuration(160)
            self._title_fade_animation.setStartValue(0.45)
            self._title_fade_animation.setEndValue(1.0)
            self._title_fade_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._title_slide_animation = QVariantAnimation(self._e_title)
            self._title_slide_animation.setDuration(160)
            self._title_slide_animation.setStartValue(4.0)
            self._title_slide_animation.setEndValue(0.0)
            self._title_slide_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._title_slide_animation.valueChanged.connect(self._e_title.set_slide_offset)

            self._e_artist = _MarqueeLabel("Play a song or video to see controls here.")
            self._e_artist.setProperty("muted", True)
            self._e_artist.setMinimumWidth(0)
            self._e_artist.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            artist_font = self._e_artist.font()
            artist_font.setFamilies([
                "Segoe UI Variable", "Segoe UI", "Nirmala UI", "Segoe UI Symbol", "Segoe UI Emoji"
            ])
            self._e_artist.setFont(artist_font)
            self._artist_fade_effect = QGraphicsOpacityEffect(self._e_artist)
            self._artist_fade_effect.setOpacity(1.0)
            self._e_artist.setGraphicsEffect(self._artist_fade_effect)
            self._artist_fade_animation = QPropertyAnimation(self._artist_fade_effect, b"opacity", self._e_artist)
            self._artist_fade_animation.setDuration(160)
            self._artist_fade_animation.setStartValue(0.45)
            self._artist_fade_animation.setEndValue(1.0)
            self._artist_fade_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._artist_slide_animation = QVariantAnimation(self._e_artist)
            self._artist_slide_animation.setDuration(160)
            self._artist_slide_animation.setStartValue(4.0)
            self._artist_slide_animation.setEndValue(0.0)
            self._artist_slide_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._artist_slide_animation.valueChanged.connect(self._e_artist.set_slide_offset)

            info.addLayout(meta_row)
            info.addWidget(self._e_title)
            info.addWidget(self._e_artist)
            info.addStretch(1)

            top.addWidget(self._e_art)
            top.addLayout(info, 1)
            self._e_visualizer = _MusicSpectrumWidget()
            self._e_visualizer.setToolTip("Animated playback spectrum")
            top.addWidget(
                self._e_visualizer,
                0,
                Qt.AlignmentFlag.AlignVCenter,
            )
            root.addLayout(top, 2)

            # Progress row
            prog = QHBoxLayout()
            prog.setSpacing(6)
            self._e_pos_lbl = QLabel("0:00")
            self._e_pos_lbl.setProperty("muted", True)
            self._e_pos_lbl.setFixedWidth(38)
            time_font = self._e_pos_lbl.font()
            time_font.setFamilies(["Consolas", "Cascadia Mono", "Segoe UI"])
            time_font.setFixedPitch(True)
            self._e_pos_lbl.setFont(time_font)

            self._e_seek = _ProgressSlider()
            self._e_seek.setRange(0, 1000)
            self._progress_animation = QPropertyAnimation(self._e_seek, b"value", self._e_seek)
            self._progress_animation.setDuration(160)
            self._progress_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._e_seek.sliderPressed.connect(self._begin_seek)
            self._e_seek.valueChanged.connect(self._preview_seek)
            self._e_seek.sliderReleased.connect(self._on_seek_released)

            self._e_dur_lbl = QLabel("0:00")
            self._e_dur_lbl.setProperty("muted", True)
            self._e_dur_lbl.setFixedWidth(38)
            self._e_dur_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self._e_dur_lbl.setFont(time_font)

            prog.addWidget(self._e_pos_lbl)
            prog.addWidget(self._e_seek, 1)
            prog.addWidget(self._e_dur_lbl)
            root.addLayout(prog, 1)

            # Transport controls
            ctrls = QHBoxLayout()
            ctrls.setSpacing(13)
            self._e_shuffle = _FeedbackButton()
            self._e_shuffle.setFixedSize(36, 32)
            self._e_shuffle.setCheckable(True)
            self._e_shuffle.setToolTip("Toggle shuffle")
            self._e_shuffle.clicked.connect(lambda: self._dispatch_control("shuffle"))

            self._e_prev = _FeedbackButton()
            self._e_prev.setFixedSize(36, 32)
            self._e_prev.setToolTip("Previous track")
            self._e_prev.clicked.connect(lambda: self._dispatch_control("prev"))

            self._e_play = _FeedbackButton()
            self._e_play.setFixedSize(54, 36)
            self._e_play.setIconSize(QSize(20, 20))
            self._e_play.setProperty("primary", True)
            self._e_play.setToolTip("Play / Pause")
            self._e_play.clicked.connect(lambda: self._dispatch_control("play_pause"))
            self._play_fade_effect = QGraphicsOpacityEffect(self._e_play)
            self._play_fade_effect.setOpacity(1.0)
            self._e_play.setGraphicsEffect(self._play_fade_effect)
            self._play_fade_animation = QPropertyAnimation(self._play_fade_effect, b"opacity", self._e_play)
            self._play_fade_animation.setDuration(140)
            self._play_fade_animation.setStartValue(0.55)
            self._play_fade_animation.setEndValue(1.0)
            self._play_fade_animation.setEasingCurve(QEasingCurve.Type.OutCubic)

            self._e_next = _FeedbackButton()
            self._e_next.setFixedSize(36, 32)
            self._e_next.setToolTip("Next track")
            self._e_next.clicked.connect(lambda: self._dispatch_control("next"))

            self._e_repeat = _FeedbackButton()
            self._e_repeat.setFixedSize(36, 32)
            self._e_repeat.setCheckable(True)
            self._e_repeat.setToolTip("Cycle repeat mode")
            self._e_repeat.clicked.connect(lambda: self._dispatch_control("repeat"))

            for control in (self._e_shuffle, self._e_prev, self._e_play, self._e_next, self._e_repeat):
                control.setAccessibleName(control.toolTip())
            ctrls.addStretch(1)
            ctrls.addWidget(self._e_shuffle)
            ctrls.addWidget(self._e_prev)
            ctrls.addWidget(self._e_play)
            ctrls.addWidget(self._e_next)
            ctrls.addWidget(self._e_repeat)
            ctrls.addStretch(1)
            root.addLayout(ctrls, 1)

            self._expanded = w
        self._sync_ui()
        return self._expanded

    def _show_fallback_notice(self, _detail: str) -> None:
        if self._fallback_notified or not self.ctx:
            return
        self._fallback_notified = True
        self.ctx.activity_manager.push(
            Activity(
                id="media_fallback_notice",
                source=self.id,
                priority=55,
                title="Media Keys Mode",
                subtitle="SMTC unavailable; using keyboard controls",
                duration_ms=4200,
            )
        )

    def _apply_snapshot(self, snap: MediaSnapshot) -> None:
        track_changed = snap.art_key != self._snapshot.art_key
        previous_progress = self._e_seek.value() if track_changed and self._e_seek else None
        play_state_changed = snap.is_playing != self._snapshot.is_playing
        if track_changed:
            self._music_visualizer_seed = sum(
                ord(char) for value in snap.art_key for char in value
            ) or 1
            self._art_source = "placeholder"
            self._art_bytes_size = 0
            self._art_pixel_size = "none"
        animate_track_change = (
            track_changed
            and bool(self._snapshot.title)
            and bool(snap.title)
            and self._animations_enabled()
            and self._island_state == "expanded"
            and self._media_page_visible
            and self._island_visible
        )
        if animate_track_change and self._e_art and self._e_art_old and self._art_fade_effect:
            previous = self._e_art.pixmap()
            if previous is not None and not previous.isNull():
                self._e_art_old.setGeometry(self._e_art.rect())
                self._e_art_old.setPixmap(QPixmap(previous))
                self._art_fade_effect.setOpacity(1.0)
                self._e_art_old.show()
                self._e_art_old.raise_()
        if self._snapshot.is_playing and not snap.is_playing:
            self._music_fade_until = time.monotonic() + 0.25
        if snap.art_bytes and snap.art_key:
            icon = self._app_icon_image(snap)
            result = validate_thumbnail(snap.art_bytes, app_icon=icon)
            raw_image = result.image if result.image is not None else QImage.fromData(snap.art_bytes)
            self._art_bytes_size = len(snap.art_bytes)
            self._art_pixel_size = (
                f"{raw_image.width()}x{raw_image.height()}" if not raw_image.isNull() else "decode-failed"
            )
            if result.image is not None:
                self._art_cache.put(snap.art_key, result.image)
                self._art_source = "smtc"
                if self._ps_proc is not None:
                    self._send_ps_cmd({
                        "cmd": "art_ok",
                        "key": "|".join((snap.app_id, snap.title, snap.artist, snap.album)),
                    })
            else:
                if result.reason == "source-app-icon":
                    # A previous retry or backend may have cached the browser
                    # icon for this exact track. Never keep that stale entry.
                    self._art_cache.discard(snap.art_key)
                    self._schedule_artwork_retry(snap, icon)
                self._art_source = "smtc" if self._art_cache.get(snap.art_key) else "placeholder"
                log.warning(
                    "Rejected SMTC thumbnail: backend=%s app_id=%s title=%r bytes=%d pixels=%s reason=%s",
                    self.backend_name,
                    snap.app_id,
                    snap.title,
                    len(snap.art_bytes),
                    self._art_pixel_size,
                    result.reason,
                )
        else:
            cached = self._art_cache.get(snap.art_key)
            self._art_source = "smtc" if cached is not None else "placeholder"

        diagnostic_key = (
            snap.app_id, snap.title, snap.artist, snap.album, self.backend_name,
            self._art_source, self._art_bytes_size, self._art_pixel_size,
        )
        if diagnostic_key != self._art_diag_key:
            self._art_diag_key = diagnostic_key
            log.info(
                "Artwork diagnostic: backend=%s app_id=%s source=%s thumbnail_bytes=%d pixel_size=%s draw_path=%s title=%r",
                self.backend_name,
                snap.app_id or "unknown",
                self._art_source,
                self._art_bytes_size,
                self._art_pixel_size,
                "session-thumbnail" if self._art_source == "smtc" else "placeholder-tile",
                snap.title,
            )

        self._snapshot = snap
        self._sync_ui()
        if animate_track_change:
            for effect, animation in (
                (self._art_fade_effect, self._art_fade_animation),
                (self._title_fade_effect, self._title_fade_animation),
                (self._artist_fade_effect, self._artist_fade_animation),
            ):
                if effect and animation:
                    animation.stop()
                    effect.setOpacity(float(animation.startValue()))
                    animation.start()
            for animation in (self._title_slide_animation, self._artist_slide_animation):
                if animation:
                    animation.stop()
                    animation.start()
        if (
            animate_track_change
            and previous_progress is not None
            and self._progress_animation is not None
            and self._e_seek is not None
            and not self._seeking
            and self._animations_enabled()
        ):
            target_progress = (
                int(max(0.0, min(1.0, snap.position_sec / snap.duration_sec)) * 1000)
                if snap.duration_sec > 0
                else 0
            )
            self._progress_animation.stop()
            self._progress_animation.setStartValue(previous_progress)
            self._progress_animation.setEndValue(target_progress)
            self._progress_animation.start()
        if play_state_changed and self._animations_enabled() and self._play_fade_animation and self._e_play.isVisible():
            self._play_fade_animation.stop()
            self._play_fade_effect.setOpacity(float(self._play_fade_animation.startValue()))
            self._play_fade_animation.start()
        self._update_tick_timer()

        if self.ctx:
            self.ctx.event_bus.emit("media_updated", snap)

    def diagnostics_summary(self) -> str:
        """Describe the current artwork source and SMTC thumbnail dimensions."""
        snap = self._snapshot
        return (
            f"backend={self.backend_name}; artwork={self._art_source}; "
            f"thumbnail={self._art_pixel_size} ({self._art_bytes_size} bytes); "
            f"app={snap.app_name or 'unknown'}; title={snap.title or 'none'}"
        )

    def _app_icon_image(self, snap: MediaSnapshot) -> QImage:
        key = (snap.app_id or snap.app_name).casefold()
        if key in self._app_icon_cache:
            return QImage(self._app_icon_cache[key])

        haystack = f"{snap.app_id} {snap.app_name}".casefold()
        executable = next(
            (exe for token, exe in _APP_EXE_MAP.items() if token in haystack), None
        )
        image = QImage()
        if executable:
            try:
                for proc in psutil.process_iter(["name", "exe"]):
                    info = proc.info
                    if str(info.get("name") or "").casefold() != executable:
                        continue
                    path = str(info.get("exe") or "")
                    if not path or not QFileInfo(path).exists():
                        continue
                    icon = self._icon_provider.icon(QFileInfo(path))
                    pixmap = icon.pixmap(32, 32)
                    if not pixmap.isNull():
                        image = pixmap.toImage()
                    break
            except Exception:
                log.debug("Could not read source application icon", exc_info=True)
        self._app_icon_cache[key] = QImage(image)
        return image

    @staticmethod
    def _cover_pixmap(
        image: QImage,
        size: int,
        dpr: float,
        radius: float,
        vinyl: bool = False,
        rotation: float = 0.0,
        accent: str = "currentColor",
        card: str = "transparent",
    ) -> QPixmap:
        pixel_size = max(1, round(size * dpr))
        scaled = image.scaled(
            pixel_size,
            pixel_size,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        left = max(0, (scaled.width() - pixel_size) // 2)
        top = max(0, (scaled.height() - pixel_size) // 2)
        result = QPixmap(pixel_size, pixel_size)
        result.fill(Qt.GlobalColor.transparent)
        painter = QPainter(result)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        clip = QPainterPath()
        if vinyl:
            clip.addEllipse(QRectF(0, 0, pixel_size, pixel_size))
        else:
            clip.addRoundedRect(QRectF(0, 0, pixel_size, pixel_size), radius * dpr, radius * dpr)
        painter.setClipPath(clip)
        painter.save()
        if vinyl:
            painter.translate(pixel_size / 2, pixel_size / 2)
            painter.rotate(rotation)
            painter.translate(-pixel_size / 2, -pixel_size / 2)
        painter.drawImage(
            QRectF(0, 0, pixel_size, pixel_size),
            scaled,
            QRectF(left, top, pixel_size, pixel_size),
        )
        painter.restore()
        if vinyl:
            groove = QColor(accent)
            groove.setAlphaF(0.18)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(groove, max(0.7, dpr)))
            for inset in (0.20, 0.32, 0.44):
                painter.drawEllipse(QRectF(
                    pixel_size * inset,
                    pixel_size * inset,
                    pixel_size * (1.0 - inset * 2),
                    pixel_size * (1.0 - inset * 2),
                ))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(qcolor_from_hex(card))
            hole = pixel_size * 0.18
            painter.drawEllipse(QRectF(
                (pixel_size - hole) / 2, (pixel_size - hole) / 2, hole, hole
            ))
        painter.end()
        result.setDevicePixelRatio(dpr)
        return result

    @staticmethod
    def _waveform_cover(size: int, radius: int, colors: tuple[str, str], dpr: float) -> QPixmap:
        """Fallback cover drawn once per scale and palette."""
        pixels = round(size * dpr)
        art = QPixmap(pixels, pixels)
        art.setDevicePixelRatio(dpr)
        art.fill(Qt.GlobalColor.transparent)
        p = QPainter(art)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        a, b = map(QColor, colors)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#222224"))
        p.drawRoundedRect(QRectF(0, 0, size, size), radius, radius)
        p.scale(size / 64, size / 64)
        for i, h in enumerate((7, 16, 34, 24, 13, 30, 40, 19, 8)):
            p.setBrush(a if i < 5 else b)
            p.drawRoundedRect(QRectF(10 + 5*i, 32 - h/2, 3.5, h), 1.75, 1.75)
        p.end()
        return art

    def _set_art_tile(
        self,
        label: QLabel,
        image: QImage | None,
        size: int,
        radius: int,
        muted: str,
        vinyl: bool = False,
    ) -> None:
        theme = self.ctx.theme.page_data(self.id) if self.ctx else {}
        card = str(theme.get("surface", "transparent"))
        neutral = str(theme.get("text_secondary", THEME_COLORS["text_secondary"]))
        colors = self.ctx.theme.page_accents(self.id) if self.ctx else (muted, muted)
        rotation = round(self._vinyl_angle / 2.0) * 2.0 if vinyl and image is not None else 0.0
        token = (self._snapshot.art_key, self._art_source, card, neutral, colors, size, vinyl, rotation, label.devicePixelRatioF())
        if label.property("artToken") == token:
            return
        label.setProperty("artToken", token)
        shape = f"{size // 2}px" if vinyl else f"{radius}px"
        style = f"background-color: {qt_css_color(card)}; border-radius: {shape};"
        if style != label.styleSheet():
            label.setStyleSheet(style)
        if image is not None and not image.isNull():
            label.setPixmap(self._cover_pixmap(
                image, size, label.devicePixelRatioF(), radius, vinyl, rotation, neutral, card
            ))
        else:
            label.setPixmap(self._waveform_cover(size, radius, colors, label.devicePixelRatioF()))

    def _animations_enabled(self) -> bool:
        media = self.settings()
        reduce_motion = str(self.ctx.config.get("animation", "reduce_motion", default="auto")) if self.ctx else "auto"
        return bool(media.get("animations", True)) and reduce_motion != "on" and not (
            reduce_motion == "auto" and system_reduced_motion()
        )

    def _equalizer_enabled(self) -> bool:
        return bool(self.settings().get("equalizer", True))

    def _visualizer_enabled(self) -> bool:
        if not self.ctx:
            return False
        enabled = self.ctx.config.get("modules", "enabled", default=[])
        return isinstance(enabled, list) and "visualizer" in enabled

    def _refresh_visibility(self) -> None:
        self._island_visible = not self._paused and self._island_state == "expanded" and self._media_page_visible
        self._update_tick_timer()

    def _on_current_page_changed(self, _event: str, page_id: Any) -> None:
        self._media_page_visible = str(page_id) == self.id
        self._refresh_visibility()

    def _on_visualizer_levels(self, _event: str, levels: Any) -> None:
        if isinstance(levels, (list, tuple)):
            values: list[float] = []
            for raw_value in levels[:32]:
                try:
                    value = float(raw_value)
                except (TypeError, ValueError, OverflowError):
                    continue
                if math.isfinite(value):
                    values.append(max(0.035, min(1.0, value)))
            self._spectrum_bins = values

    def _music_visualizer_targets(self, now: float, active: bool) -> list[float]:
        count = len(self._music_levels)
        if not active:
            return [0.035] * count

        if self._visualizer_enabled() and self._spectrum_bins:
            source = self._spectrum_bins
            if len(source) == 1:
                return [source[0]] * count
            return [
                source[round(index * (len(source) - 1) / (count - 1))]
                for index in range(count)
            ]

        phase = (self._music_visualizer_seed % 97) * 0.071
        center = (count - 1) / 2.0
        targets: list[float] = []
        for index in range(count):
            distance = abs(index - center) / max(1.0, center)
            envelope = 0.28 + 0.72 * (1.0 - distance)
            pulse = 0.5 + 0.5 * math.sin(now * 2.25 - distance * 5.4 + phase)
            detail = 0.5 + 0.5 * math.sin(now * 4.1 - distance * 11.0 + phase * 0.7)
            targets.append(0.06 + 0.82 * (0.67 * pulse + 0.33 * detail) * envelope)
        return targets

    def _update_tick_timer(self) -> None:
        now = time.monotonic()
        media_view_visible = self._island_visible
        is_playing_visible = self._snapshot.is_playing and media_view_visible
        for label in (self._e_title, self._e_artist):
            if label is not None:
                label.set_active(media_view_visible and self._animations_enabled())
        has_pause_easing = media_view_visible and self._animations_enabled() and (
            now < self._music_fade_until or self._vinyl_velocity > 1.0
        )
        should_run = is_playing_visible or (self._island_visible and has_pause_easing)
        if should_run:
            moving = self._equalizer_enabled() or self.settings().get("art_style") == "vinyl" or has_pause_easing
            interval = 20 if self._animations_enabled() and moving else 250
            if self._tick_timer.interval() != interval:
                self._tick_timer.setInterval(interval)
            if not self._tick_timer.isActive():
                self._last_anim_tick = now
                self._tick_timer.start()
        elif self._tick_timer.isActive():
            self._tick_timer.stop()

    def _on_progress_tick(self) -> None:
        now = time.monotonic()
        elapsed = min(0.1, max(0.0, now - self._last_anim_tick))
        self._last_anim_tick = now
        s = self._snapshot
        animated = self._animations_enabled()
        media_view_visible = self._island_visible
        playing = s.is_playing and media_view_visible and animated

        progress_animating = self._progress_animation and self._progress_animation.state() == QPropertyAnimation.State.Running
        if s.is_playing and media_view_visible and not self._seeking and not progress_animating:
            position = min(s.duration_sec, s.position_sec + max(0.0, now - s.updated_mono)) if s.duration_sec > 0 else s.position_sec + max(0.0, now - s.updated_mono)
            if self._e_pos_lbl and s.duration_sec > 0:
                self._e_pos_lbl.setText(_format_duration(position))
            if self._e_seek and s.duration_sec > 0:
                self._e_seek.blockSignals(True)
                self._e_seek.setValue(int((position / s.duration_sec) * 1000))
                self._e_seek.blockSignals(False)

        accent = str(self.ctx.theme.data.get("accent", "currentColor")) if self.ctx else "currentColor"
        spectrum_active = playing and self._equalizer_enabled()
        if self._e_visualizer is not None and (spectrum_active or now < self._music_fade_until):
            spectrum_targets = self._music_visualizer_targets(now, spectrum_active)
            spectrum_duration = 0.16 if spectrum_active else 0.26
            self._music_levels = [
                ease_bar_value(current, target, elapsed, spectrum_duration)
                for current, target in zip(self._music_levels, spectrum_targets)
            ]
            self._e_visualizer.set_levels(
                self._music_levels,
                accent,
                spectrum_active,
            )

        vinyl_enabled = str(self.settings().get("art_style", "square")) == "vinyl"
        target_velocity = 60.0 if vinyl_enabled and playing else 0.0
        if animated:
            self._vinyl_velocity = ease_bar_value(self._vinyl_velocity, target_velocity, elapsed, 0.25)
            self._vinyl_angle = (self._vinyl_angle + self._vinyl_velocity * elapsed) % 360.0
            if vinyl_enabled and self._e_art and self._island_visible:
                image = self._art_cache.get(self._snapshot.art_key)
                muted = str(self.ctx.theme.data.get("text_secondary", "currentColor")) if self.ctx else "currentColor"
                self._set_art_tile(self._e_art, image, 64, 32, muted, vinyl=True)
        else:
            self._vinyl_velocity = 0.0
        if not playing:
            self._update_tick_timer()

    def _on_theme_reloaded(self, _event: str, _data: Any) -> None:
        self._sync_ui()

    def on_event(self, event: str, _data: Any) -> None:
        if event == "config_reloaded":
            self._sync_ui()
            self._update_tick_timer()

    def _sync_ui(self) -> None:
        s = self._snapshot
        theme = self.ctx.theme.page_data(self.id) if self.ctx else {}
        fg = str(theme.get("text_primary", "currentColor"))
        muted = str(theme.get("text_secondary", "currentColor"))
        accent = str(theme.get("accent", "currentColor"))
        track_color = str(theme.get("border", "currentColor"))
        image = self._art_cache.get(s.art_key)

        if self._expanded is not None:
            for button in (
                self._e_shuffle,
                self._e_prev,
                self._e_play,
                self._e_next,
                self._e_repeat,
            ):
                if button:
                    button.set_animations_enabled(self._animations_enabled())
            end = self.ctx.theme.page_accents(self.id)[1] if self.ctx else accent
            self._e_seek.set_theme_colors(track_color, accent, end)
            art_style = str(self.settings().get("art_style", "square"))
            self._set_art_tile(self._e_art, image, 64, 32 if art_style == "vinyl" else 12, muted, vinyl=art_style == "vinyl")
            if self._e_visualizer is not None:
                self._e_visualizer.end_color = QColor(end)
                self._e_visualizer.setVisible(bool(s.title) and self._equalizer_enabled())
                spectrum_active = (
                    s.is_playing
                    and self._island_visible
                    and self._island_state == "expanded"
                    and self._media_page_visible
                    and self._animations_enabled()
                    and self._equalizer_enabled()
                )
                self._e_visualizer.set_levels(
                    self._music_levels,
                    accent,
                    spectrum_active,
                )
            self._e_app.set_marquee_text(s.app_name or "Media")
            self._e_app.setVisible(bool(s.app_name) and len(s.available_sessions) <= 1)
            self._e_app.setToolTip(s.app_id or s.app_name or "Media source")
            source_icon = self._app_icon_image(s)
            if source_icon.isNull():
                self._e_app_icon.hide()
            else:
                self._e_app_icon.setPixmap(QPixmap.fromImage(source_icon).scaled(
                    16,
                    16,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                ))
                self._e_app_icon.setToolTip("Source application")
                self._e_app_icon.show()

            full_title = s.title or "Nothing playing"
            exp_width = int(self.ctx.config.get("sizes", "expanded_width", default=464)) if self.ctx else 464
            self._e_title.set_marquee_text(full_title)
            self._e_title.setToolTip(full_title)
            second_width = self._e_artist.width() or max(80, exp_width - 64 - 44)
            sub = choose_artist_album_text(
                s.artist,
                s.album,
                lambda text: self._e_artist.fontMetrics().horizontalAdvance(text),
                second_width,
            )
            line = sub or ("Play a song or video to see controls here." if not s.title else "")
            self._e_artist.set_marquee_text(line)
            self._e_artist.setToolTip(sub)
            marquee_active = (
                self._island_visible
                and self._island_state == "expanded"
                and self._media_page_visible
                and self._animations_enabled()
            )
            self._e_title.set_active(marquee_active)
            self._e_artist.set_active(marquee_active)

            self._e_play.setIcon(make_icon("pause" if s.is_playing else "play", contrast_text_for(accent), 20))
            self._e_play.setAccessibleName("Pause" if s.is_playing else "Play")
            self._e_prev.setIcon(make_icon("prev", fg, 16))
            self._e_next.setIcon(make_icon("next", fg, 16))
            self._e_shuffle.setIcon(make_icon("shuffle", accent if s.shuffle else fg, 16))
            rep_name = "repeat_one" if s.repeat_mode == "TRACK" else "repeat"
            repeating = s.repeat_mode in ("TRACK", "LIST")
            self._e_repeat.setIcon(make_icon(rep_name, accent if repeating else fg, 16))

            self._e_play.setEnabled(s.can_play_pause or bool(s.session_id) or not self._smtc_available)
            self._e_next.setEnabled(s.can_next or not self._smtc_available)
            self._e_prev.setEnabled(s.can_prev or not self._smtc_available)
            self._e_shuffle.setEnabled(s.can_shuffle)
            self._e_repeat.setEnabled(s.can_repeat)
            self._e_shuffle.setChecked(bool(s.shuffle))
            self._e_repeat.setChecked(repeating)
            repeat_label = {"TRACK": "one", "LIST": "all"}.get(s.repeat_mode, "off")
            self._e_repeat.setToolTip(f"Repeat {repeat_label}")

            self._e_seek.setEnabled(s.can_seek and s.duration_sec > 0)
            self._e_dur_lbl.setText(_format_duration(s.duration_sec))
            if not self._seeking:
                self._e_pos_lbl.setText(_format_duration(s.position_sec))
            if s.duration_sec > 0 and not self._seeking:
                self._e_seek.blockSignals(True)
                self._e_seek.setValue(int((s.position_sec / s.duration_sec) * 1000))
                self._e_seek.blockSignals(False)
            elif s.duration_sec <= 0:
                self._e_seek.setValue(0)

            self._updating_session_box = True
            try:
                choices = tuple(s.available_sessions)
                if choices != self._session_choices:
                    self._e_session_box.clear()
                    for sid, label in choices:
                        self._e_session_box.addItem(label, sid)
                    self._session_choices = choices
                idx = self._e_session_box.findData(s.session_id)
                if idx >= 0 and idx != self._e_session_box.currentIndex():
                    self._e_session_box.setCurrentIndex(idx)
                self._e_session_box.setVisible(len(s.available_sessions) > 1)
            finally:
                self._updating_session_box = False

    def _on_session_selected(self, idx: int) -> None:
        if self._updating_session_box or idx < 0 or self._e_session_box is None:
            return
        sid = self._e_session_box.itemData(idx)
        if sid and sid != self._selected_session_id:
            self._selected_session_id = str(sid)
            if self._ps_proc is not None and self._ps_proc.stdin:
                self._send_ps_cmd({"cmd": "select", "sid": str(sid)})
            elif self._loop is not None:
                asyncio.run_coroutine_threadsafe(self._emit_snapshot(), self._loop)

    def _begin_seek(self) -> None:
        self._seeking = True
        self._progress_animation.stop()

    def _preview_seek(self, value: int) -> None:
        if self._seeking:
            self._e_pos_lbl.setText(_format_duration(self._snapshot.duration_sec * value / 1000.0))

    def _on_seek_released(self) -> None:
        self._seeking = False
        if not self._e_seek or self._snapshot.duration_sec <= 0:
            return
        ratio = self._e_seek.value() / 1000.0
        target_sec = ratio * self._snapshot.duration_sec
        self._snapshot.position_sec = target_sec
        self._snapshot.updated_mono = time.monotonic()
        self._dispatch_control("seek", target_sec)

    def _on_media_action(self, _event: str, payload: Any) -> None:
        if isinstance(payload, str):
            self._dispatch_control(payload)
        elif isinstance(payload, dict):
            self._dispatch_control(str(payload.get("action", "")), payload.get("arg"))

    def _on_island_state(self, _event: str, state: Any) -> None:
        self._island_state = str(state)
        self._refresh_visibility()

    def _on_island_paused(self, _event: str, paused: Any) -> None:
        self._paused = bool(paused)
        self._refresh_visibility()
        if self._ps_proc is not None:
            self._send_ps_cmd({"cmd": "pause" if paused else "resume"})
