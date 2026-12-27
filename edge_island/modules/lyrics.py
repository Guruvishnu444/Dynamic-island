"""Opt-in synced lyrics module using LRCLIB with disk cache and karaoke highlight."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import threading
import time
from typing import Any, Optional
import urllib.parse
import urllib.request

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from edge_island.core.logger import get_logger
from edge_island.core.module_base import IslandModule, ModuleContext
from edge_island.core.persistence import atomic_write_text
from edge_island.ui.widgets.scroll import configure_list_scrolling

log = get_logger("modules.lyrics")

_LRC_RE = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\](.*)")


def parse_lrc(lrc_text: str) -> list[tuple[float, str]]:
    """Parse LRC timestamped lines into sorted (seconds, text) tuples."""
    lines: list[tuple[float, str]] = []
    for raw in lrc_text.splitlines()[:1500]:
        matches = _LRC_RE.findall(raw)
        if not matches:
            continue
        text = raw.split("]")[-1].strip()[:500]
        for m_str, s_str, _ in matches:
            if len(m_str) > 5 or len(s_str) > 5:
                continue
            minutes = int(m_str)
            seconds = float(s_str)
            if seconds >= 60 or minutes > 599:
                continue
            sec = minutes * 60 + seconds
            lines.append((sec, text or "♪"))
            if len(lines) >= 1500:
                break
    lines.sort(key=lambda x: x[0])
    return lines


def validate_lyrics_payload(value: Any) -> dict[str, str] | None:
    """Validate and bound the fields consumed from LRCLIB or its disk cache."""
    if not isinstance(value, dict):
        return None
    lyrics: dict[str, str] = {}
    for key in ("syncedLyrics", "plainLyrics"):
        item = value.get(key)
        if item is None:
            item = ""
        if not isinstance(item, str) or len(item) > 100_000:
            return None
        lyrics[key] = item.strip()
    track = value.get("trackName", "Track")
    if track is None:
        track = "Track"
    if not isinstance(track, str):
        return None
    lyrics["trackName"] = track.strip()[:256] or "Track"
    return lyrics


class _LyricsSignals(QObject):
    fetched = Signal(str, object)  # cache_key, dict | None

    def __init__(self, module: "LyricsModule") -> None:
        super().__init__()
        self._module = module
        self.fetched.connect(self._deliver)

    @Slot(str, object)
    def _deliver(self, cache_key: str, result: Any) -> None:
        generation, data = result if isinstance(result, tuple) and len(result) == 2 else (-1, None)
        self._module._on_fetched(cache_key, data, generation)


class LyricsModule(IslandModule):
    id = "lyrics"
    name = "Lyrics"
    description = "Opt-in synced lyrics via LRCLIB with local disk cache."
    priority = 35
    default_enabled = False

    def __init__(self) -> None:
        super().__init__()
        self._signals = _LyricsSignals(self)

        self._cache_dir: Optional[Path] = None
        self._current_key: str = ""
        self._synced: list[tuple[float, str]] = []
        self._plain: str = ""
        self._is_playing: bool = False
        self._pos_sec: float = 0.0
        self._pos_mono: float = 0.0
        self._active_idx: int = -1
        self._expanded_visible: bool = False
        self._stopped = True
        self._network_generation = 0
        self._network_enabled = False

        self._tick_timer = QTimer()
        self._tick_timer.setInterval(250)
        self._tick_timer.timeout.connect(self._update_highlight)

        self._expanded: Optional[QWidget] = None
        self._status_lbl: Optional[QLabel] = None
        self._net_btn: Optional[QPushButton] = None
        self._list: Optional[QListWidget] = None
        self._plain_view: Optional[QTextEdit] = None

    def start(self, ctx: ModuleContext) -> None:
        self.ctx = ctx
        self._stopped = False
        self._network_enabled = bool(self.settings().get("network_enabled", False))
        data_dir = ctx.data_dir or ctx.app_dir
        self._cache_dir = data_dir / "lyrics_cache"
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        ctx.event_bus.subscribe("media_updated", self._on_media_updated)
        ctx.event_bus.subscribe("island_state_changed", self._on_state_changed)

    def stop(self) -> None:
        self._tick_timer.stop()
        self._stopped = True
        self._network_generation += 1
        if self.ctx:
            self.ctx.event_bus.unsubscribe("media_updated", self._on_media_updated)
            self.ctx.event_bus.unsubscribe("island_state_changed", self._on_state_changed)

    def expanded_view(self) -> Optional[QWidget]:
        if self._expanded is None:
            w = QWidget()
            root = QVBoxLayout(w)
            root.setContentsMargins(2, 2, 2, 2)
            root.setSpacing(6)

            top = QHBoxLayout()
            self._status_lbl = QLabel("Play a track to load lyrics")
            self._status_lbl.setProperty("muted", True)
            self._off_minus_btn = QPushButton("-100ms")
            self._off_minus_btn.setFixedHeight(22)
            self._off_minus_btn.setToolTip("Shift lyrics earlier by 100 ms")
            self._off_minus_btn.clicked.connect(lambda: self._nudge_offset(-100))

            self._off_lbl = QLabel("0ms")
            self._off_lbl.setProperty("muted", True)

            self._off_plus_btn = QPushButton("+100ms")
            self._off_plus_btn.setFixedHeight(22)
            self._off_plus_btn.setToolTip("Shift lyrics later by 100 ms")
            self._off_plus_btn.clicked.connect(lambda: self._nudge_offset(100))

            self._net_btn = QPushButton("Enable Online Lookup")
            self._net_btn.setFixedHeight(22)
            self._net_btn.clicked.connect(self._toggle_network)
            top.addWidget(self._status_lbl, 1)
            top.addWidget(self._off_minus_btn)
            top.addWidget(self._off_lbl)
            top.addWidget(self._off_plus_btn)
            top.addWidget(self._net_btn)
            root.addLayout(top)

            self._list = QListWidget()
            configure_list_scrolling(self._list)
            self._list.setWordWrap(True)
            self._list.setFrameShape(QListWidget.Shape.NoFrame)

            self._plain_view = QTextEdit()
            self._plain_view.setReadOnly(True)
            self._plain_view.setFrameShape(QTextEdit.Shape.NoFrame)
            self._plain_view.hide()

            root.addWidget(self._list, 1)
            root.addWidget(self._plain_view, 1)
            self._expanded = w

        self._sync_net_btn()
        self._render_lyrics()
        return self._expanded

    def on_event(self, event: str, _data: Any) -> None:
        if event == "config_reloaded":
            enabled = bool(self.settings().get("network_enabled", False))
            if enabled != self._network_enabled:
                self._network_enabled = enabled
                self._network_generation += 1
            self._sync_net_btn()

    def _sync_net_btn(self) -> None:
        if hasattr(self, "_off_lbl") and self._off_lbl is not None:
            off = max(-2000, min(2000, int(self.settings().get("sync_offset_ms", 0))))
            self._off_lbl.setText(f"{off:+d}ms" if off else "0ms")
        if self._net_btn is None:
            return
        net = bool(self.settings().get("network_enabled", False))
        self._net_btn.setText("Online: ON" if net else "Online: OFF (Opt-in)")

    def _nudge_offset(self, delta_ms: int) -> None:
        if not self.ctx:
            return
        cur = int(self.settings().get("sync_offset_ms", 0))
        nxt = max(-2000, min(2000, cur + delta_ms))
        self.ctx.config.set_value(nxt, "module_settings", "lyrics", "sync_offset_ms")
        self._sync_net_btn()
        self._update_highlight()

    def _toggle_network(self) -> None:
        if not self.ctx:
            return
        cur = bool(self.settings().get("network_enabled", False))
        self.ctx.config.set_value(not cur, "module_settings", "lyrics", "network_enabled")
        self._sync_net_btn()
        if not cur and self._current_key:
            self._current_key = ""  # Re-trigger lookup if media is active

    def _on_state_changed(self, _event: str, state: Any) -> None:
        self._expanded_visible = state == "expanded"
        self._sync_timer()

    def _sync_timer(self) -> None:
        if self._is_playing and self._synced and self._expanded_visible:
            if not self._tick_timer.isActive():
                self._tick_timer.start()
        else:
            self._tick_timer.stop()

    def _on_media_updated(self, _event: str, snap: Any) -> None:
        title = getattr(snap, "title", "") or ""
        artist = getattr(snap, "artist", "") or ""
        album = getattr(snap, "album", "") or ""
        duration = float(getattr(snap, "duration_sec", 0.0) or 0.0)
        self._is_playing = bool(getattr(snap, "is_playing", False))
        self._pos_sec = float(getattr(snap, "position_sec", 0.0) or 0.0)
        self._pos_mono = float(getattr(snap, "updated_mono", time.monotonic()) or time.monotonic())

        if not title:
            self._current_key = ""
            self._synced = []
            self._plain = ""
            self._render_lyrics()
            self._sync_timer()
            return

        key_raw = f"{artist.lower()}|{title.lower()}"
        cache_key = hashlib.sha256(key_raw.encode("utf-8")).hexdigest()[:20]
        if cache_key != self._current_key:
            self._current_key = cache_key
            self._synced = []
            self._plain = ""
            self._active_idx = -1
            self._load_or_fetch(cache_key, title, artist, album, duration)
        self._sync_timer()

    def _load_or_fetch(
        self, cache_key: str, title: str, artist: str, album: str, duration: float
    ) -> None:
        if self._cache_dir is not None:
            cache_file = self._cache_dir / f"{cache_key}.json"
            if cache_file.exists():
                try:
                    if cache_file.stat().st_size <= 1_000_000:
                        data = validate_lyrics_payload(
                            json.loads(cache_file.read_text(encoding="utf-8"))
                        )
                        if data is not None:
                            self._apply_lyrics_payload(data, source="Cached")
                            return
                except Exception:
                    log.debug("Could not read or display cached lyrics", exc_info=True)

        if not self.settings().get("network_enabled", False):
            if self._status_lbl:
                self._status_lbl.setText(f"{title} — Offline (enable online lookup for LRCLIB)")
            self._render_lyrics()
            return

        if self._status_lbl:
            self._status_lbl.setText(f"Searching LRCLIB for {title}...")

        generation = self._network_generation
        threading.Thread(
            target=self._fetch_worker,
            args=(cache_key, title, artist, album, duration, generation),
            daemon=True,
            name="EdgeIslandLyrics",
        ).start()

    def _fetch_worker(
        self, cache_key: str, title: str, artist: str, album: str, duration: float,
        generation: int,
    ) -> None:
        params = {"track_name": title}
        if artist:
            params["artist_name"] = artist
        if album:
            params["album_name"] = album
        if duration > 1:
            params["duration"] = str(int(round(duration)))

        url = "https://lrclib.net/api/get?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "EdgeIsland/0.1 (Windows Desktop)"},
        )
        try:
            with urllib.request.urlopen(req, timeout=6.0) as resp:
                raw = resp.read(1_000_001)
            if len(raw) > 1_000_000:
                raise ValueError("lyrics response exceeds the 1 MB limit")
            data = validate_lyrics_payload(json.loads(raw.decode("utf-8")))
        except Exception as exc:
            log.debug("LRCLIB lookup failed (%s)", type(exc).__name__)
            data = None

        if data and self._cache_dir is not None and generation == self._network_generation and not self._stopped:
            try:
                atomic_write_text(
                    self._cache_dir / f"{cache_key}.json",
                    json.dumps(data, ensure_ascii=False),
                )
            except (OSError, TypeError, ValueError, RecursionError):
                log.debug("Could not save the lyrics cache", exc_info=True)
        self._signals.fetched.emit(cache_key, (generation, data))

    def _on_fetched(self, cache_key: str, data: Any, generation: int = 0) -> None:
        if self._stopped or generation != self._network_generation or cache_key != self._current_key:
            return
        if not data:
            if self._status_lbl:
                self._status_lbl.setText("No lyrics found on LRCLIB")
            self._render_lyrics()
            return
        self._apply_lyrics_payload(data, source="LRCLIB")

    def _apply_lyrics_payload(self, data: dict[str, Any], source: str) -> None:
        data = validate_lyrics_payload(data) or {
            "syncedLyrics": "", "plainLyrics": "", "trackName": "Track"
        }
        synced_raw = data["syncedLyrics"]
        plain_raw = data["plainLyrics"]
        self._synced = parse_lrc(synced_raw) if synced_raw else []
        self._plain = plain_raw
        self._active_idx = -1
        if self._status_lbl:
            kind = "Synced" if self._synced else ("Plain" if self._plain else "Empty")
            self._status_lbl.setText(f"{data['trackName']} · {kind} ({source})")
        self._render_lyrics()
        self._sync_timer()

    def _render_lyrics(self) -> None:
        if self._list is None or self._plain_view is None:
            return
        self._list.clear()
        if self._synced:
            self._plain_view.hide()
            self._list.show()
            for _, line in self._synced:
                item = QListWidgetItem(line)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self._list.addItem(item)
            self._update_highlight()
        elif self._plain:
            self._list.hide()
            self._plain_view.show()
            self._plain_view.setPlainText(self._plain)
        else:
            self._plain_view.hide()
            self._list.show()
            item = QListWidgetItem("No lyrics loaded.")
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self._list.addItem(item)

    def _update_highlight(self) -> None:
        if not self._synced or self._list is None:
            return
        elapsed = (time.monotonic() - self._pos_mono) if self._is_playing else 0.0
        offset_ms = max(-2000, min(2000, int(self.settings().get("sync_offset_ms", 0))))
        cur_sec = self._pos_sec + elapsed + (offset_ms / 1000.0)
        idx = 0
        for i, (ts, _) in enumerate(self._synced):
            if ts <= cur_sec + 0.15:
                idx = i
            else:
                break
        if idx != self._active_idx and 0 <= idx < self._list.count():
            self._active_idx = idx
            primary = self.ctx.theme.color("text_primary") if self.ctx else None
            muted = self.ctx.theme.color("text_secondary") if self.ctx else None
            for i in range(self._list.count()):
                it = self._list.item(i)
                f = it.font()
                f.setBold(i == idx)
                it.setFont(f)
                if i == idx and primary:
                    it.setForeground(primary)
                elif muted:
                    it.setForeground(muted)
            self._list.scrollToItem(self._list.item(idx), QListWidget.ScrollHint.PositionAtCenter)
