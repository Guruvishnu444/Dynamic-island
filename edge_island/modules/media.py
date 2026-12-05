"""Event-driven Windows SMTC media controller, album art tinting, and multi-session switcher."""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
import json
import subprocess
import threading
import time
from typing import Any, Optional

from PySide6.QtCore import QObject, Qt, QTimer, Signal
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
    updated_mono: float = 0.0
    available_sessions: list[tuple[str, str]] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.available_sessions is None:
            self.available_sessions = []


class _MediaSignals(QObject):
    snapshot_ready = Signal(object)
    fallback_notice = Signal(str)


_PS_SMTC_HELPER = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$mode = [string]$ExecutionContext.SessionState.LanguageMode
if ($mode -eq 'ConstrainedLanguage') {
    Write-Output ('{"ok":false,"reason":"ConstrainedLanguage"}')
    exit 2
}

Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and
    $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
$asTaskAction = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and
    $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction'
})[0]

Function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

[Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager,Windows.Media.Control,ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties,Windows.Media.Control,ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.Streams.DataReader,Windows.Storage.Streams,ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.Streams.IRandomAccessStreamWithContentType,Windows.Storage.Streams,ContentType=WindowsRuntime] | Out-Null

$mgr = Await ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
Write-Output ('{"ok":true,"event":"ready","mode":"' + $mode + '"}')

$selectedSid = ''
$lastArtKey = ''
$paused = $false
$lastSig = ''
$readTask = $null

Function Emit-Snapshot([bool]$force) {
    $sessions = @($mgr.GetSessions())
    $sids = @()
    $map = @{}
    $idx = 0
    foreach ($s in $sessions) {
        $aumid = $s.SourceAppUserModelId
        if (-not $aumid) { $aumid = "session_$idx" }
        $sid = if ($map.ContainsKey($aumid)) { "$aumid#$idx" } else { $aumid }
        $map[$sid] = $s
        $sids += $sid
        $idx++
    }
    if ($sids.Count -eq 0) {
        if ($force -or $script:lastSig -ne 'EMPTY') {
            $script:lastSig = 'EMPTY'
            $obj = @{ ok = $true; event = 'snap'; empty = $true }
            Write-Output ($obj | ConvertTo-Json -Compress)
        }
        return
    }
    if (-not $script:selectedSid -or -not $map.ContainsKey($script:selectedSid)) {
        $cur = $mgr.GetCurrentSession()
        if ($cur) {
            $ca = $cur.SourceAppUserModelId
            $match = $sids | Where-Object { $_.StartsWith($ca) } | Select-Object -First 1
            $script:selectedSid = if ($match) { $match } else { $sids[0] }
        } else {
            $script:selectedSid = $sids[0]
        }
    }
    $sess = $map[$script:selectedSid]
    $aumid = $sess.SourceAppUserModelId
    if (-not $aumid) { $aumid = $script:selectedSid }
    $info = $sess.GetPlaybackInfo()
    $tl = $sess.GetTimelineProperties()
    $props = $null
    try {
        $props = Await ($sess.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
    } catch { $props = $null }

    $title = if ($props -and $props.Title) { $props.Title.Trim() } else { '' }
    $artist = if ($props -and $props.Artist) { $props.Artist.Trim() } else { '' }
    $album = if ($props -and $props.AlbumTitle) { $props.AlbumTitle.Trim() } else { '' }
    $status = if ($info -and $info.PlaybackStatus) { $info.PlaybackStatus.ToString().ToUpper() } else { 'CLOSED' }
    $pos = if ($tl -and $tl.Position) { [Math]::Max(0.0, $tl.Position.TotalSeconds) } else { 0.0 }
    $dur = if ($tl -and $tl.EndTime) { [Math]::Max(0.0, $tl.EndTime.TotalSeconds) } else { 0.0 }
    $controls = if ($info) { $info.Controls } else { $null }
    $rep = if ($info -and $info.AutoRepeatMode) { $info.AutoRepeatMode.ToString().ToUpper() } else { 'NONE' }
    $shuf = if ($info -and $info.IsShuffleActive) { [bool]$info.IsShuffleActive } else { $false }
    $artKey = if ($title -or $artist) { "$title|$artist|$album" } else { '' }

    $sig = "$($script:selectedSid)|$status|$title|$artist|$album|$([int]$pos)|$([int]$dur)|$shuf|$rep|$($sids.Count)"
    if (-not $force -and $sig -eq $script:lastSig) {
        return
    }
    $script:lastSig = $sig

    $artB64 = ''
    if ($props -and $props.Thumbnail -and $artKey -and $artKey -ne $script:lastArtKey) {
        try {
            $stream = Await ($props.Thumbnail.OpenReadAsync()) ([Windows.Storage.Streams.IRandomAccessStreamWithContentType])
            $sz = [int]$stream.Size
            if ($sz -gt 0 -and $sz -le 5242880) {
                $reader = [Windows.Storage.Streams.DataReader]::new($stream.GetInputStreamAt(0))
                $loaded = Await ($reader.LoadAsync([uint32]$sz)) ([uint32])
                $bytes = New-Object byte[] $loaded
                $reader.ReadBytes($bytes)
                $artB64 = [Convert]::ToBase64String($bytes)
                $reader.Dispose()
                $script:lastArtKey = $artKey
            }
            $stream.Dispose()
        } catch {}
    }

    $obj = @{
        ok = $true
        event = 'snap'
        sid = $script:selectedSid
        aumid = $aumid
        title = $title
        artist = $artist
        album = $album
        status = $status
        pos = $pos
        dur = $dur
        can_pp = [bool]($controls -and ($controls.IsPlayPauseToggleEnabled -or $controls.IsPlayEnabled -or $controls.IsPauseEnabled))
        can_next = [bool]($controls -and $controls.IsNextEnabled)
        can_prev = [bool]($controls -and $controls.IsPreviousEnabled)
        can_seek = [bool]($controls -and $controls.IsPlaybackPositionEnabled -and $dur -gt 0)
        can_shuf = [bool]($controls -and $controls.IsShuffleEnabled)
        can_rep = [bool]($controls -and $controls.IsRepeatEnabled)
        shuf = $shuf
        rep = $rep
        art_key = $artKey
        art_b64 = $artB64
        sessions = $sids
    }
    Write-Output ($obj | ConvertTo-Json -Compress)
}

Emit-Snapshot $true
while ($true) {
    if ($null -eq $readTask) {
        $readTask = [Console]::In.ReadLineAsync()
    }
    $waitMs = if ($paused) { 2500 } elseif ($script:lastSig -eq 'EMPTY') { 2000 } else { 900 }
    if ($readTask.Wait($waitMs)) {
        $line = $readTask.Result
        $readTask = $null
        if ($null -eq $line) { break }
        $line = $line.Trim()
        if (-not $line) { continue }
        try {
            $cmd = $line | ConvertFrom-Json
            if ($cmd.cmd -eq 'quit') { break }
            if ($cmd.cmd -eq 'pause') { $paused = $true; continue }
            if ($cmd.cmd -eq 'resume') { $paused = $false; Emit-Snapshot $true; continue }
            if ($cmd.cmd -eq 'select' -and $cmd.sid) {
                $script:selectedSid = [string]$cmd.sid
                Emit-Snapshot $true
                continue
            }
            $sessions = @($mgr.GetSessions())
            $target = $sessions | Where-Object { $_.SourceAppUserModelId -eq $script:selectedSid } | Select-Object -First 1
            if (-not $target) { $target = $mgr.GetCurrentSession() }
            if ($target) {
                if ($cmd.cmd -eq 'play_pause') { Await ($target.TryTogglePlayPauseAsync()) ([bool]) | Out-Null }
                elseif ($cmd.cmd -eq 'next') { Await ($target.TrySkipNextAsync()) ([bool]) | Out-Null }
                elseif ($cmd.cmd -eq 'prev') { Await ($target.TrySkipPreviousAsync()) ([bool]) | Out-Null }
                elseif ($cmd.cmd -eq 'seek') {
                    $ticks = [long]([double]$cmd.arg * 10000000.0)
                    Await ($target.TryChangePlaybackPositionAsync($ticks)) ([bool]) | Out-Null
                }
                elseif ($cmd.cmd -eq 'shuffle') {
                    $curS = [bool]$target.GetPlaybackInfo().IsShuffleActive
                    Await ($target.TryChangeShuffleActiveAsync(-not $curS)) ([bool]) | Out-Null
                }
            }
            Emit-Snapshot $true
        } catch {}
    } else {
        if (-not $paused) { Emit-Snapshot $false }
    }
}
"""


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
        self._art_cache: dict[str, QPixmap] = {}
        self._app_icon_cache: dict[str, QPixmap] = {}
        self._icon_provider = QFileIconProvider()
        self._seeking = False
        self._island_visible = True
        self._smtc_available = False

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
        # 1) Try native Python WinRT packages (`winrt-*` then `winsdk`)
        errors: list[str] = []
        for pkg in ("winrt", "winsdk"):
            if self._stop_flag.is_set():
                return
            ok, reason = self._run_winrt_loop(pkg)
            if ok:
                return
            if reason:
                errors.append(f"{pkg}: {reason}")

        # 2) Try long-lived hidden signed powershell.exe helper via WindowsRuntime AsTask
        if not self._stop_flag.is_set():
            ok, reason = self._run_powershell_helper()
            if ok:
                return
            if reason:
                errors.append(f"powershell: {reason}")

        # 3) Fall back cleanly to Win32 media keys + single one-time notice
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
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._stop_event = asyncio.Event()
        try:
            return loop.run_until_complete(self._async_main(pkg))
        except Exception as exc:
            return False, str(exc)
        finally:
            loop.close()
            self._loop = None

    async def _async_main(self, pkg: str) -> tuple[bool, str]:
        try:
            import importlib

            ctrl_mod = importlib.import_module(f"{pkg}.windows.media.control")
            SM = ctrl_mod.GlobalSystemMediaTransportControlsSessionManager
            self._manager = await SM.request_async()
        except Exception as exc:
            return False, str(exc)

        self._winrt_pkg = pkg
        self.backend_name = pkg
        self._backend_detail = "Native WinRT SMTC"
        self._smtc_available = True
        log.info("Media module connected via '%s' SMTC backend", pkg)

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
        return True, ""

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
        except Exception as exc:
            return False, str(exc)

        self._ps_proc = proc
        first_line = proc.stdout.readline() if proc.stdout else ""
        try:
            hello = json.loads(first_line) if first_line.strip() else {}
        except Exception:
            hello = {}
        if not hello.get("ok"):
            reason = str(hello.get("reason") or (proc.stderr.read() if proc.stderr else "") or "helper exited").strip()
            try:
                proc.terminate()
            except Exception:
                pass
            self._ps_proc = None
            return False, reason[:140]

        self.backend_name = "powershell-winrt"
        self._backend_detail = f"Signed PowerShell ({hello.get('mode', 'FullLanguage')})"
        self._smtc_available = True
        log.info("Media module connected via signed powershell.exe WindowsRuntime helper")

        assert proc.stdout is not None
        for raw_line in proc.stdout:
            if self._stop_flag.is_set():
                break
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                continue
            if msg.get("event") != "snap":
                continue
            if msg.get("empty"):
                self._signals.snapshot_ready.emit(MediaSnapshot())
                continue
            art_bytes: Optional[bytes] = None
            if msg.get("art_b64"):
                try:
                    art_bytes = base64.b64decode(str(msg["art_b64"]))
                except Exception:
                    art_bytes = None
            sessions_list = [(str(s), _friendly_app_name(str(s))) for s in msg.get("sessions", [])]
            status_name = str(msg.get("status", "CLOSED"))
            snap = MediaSnapshot(
                session_id=str(msg.get("sid", "")),
                app_name=_friendly_app_name(str(msg.get("aumid", ""))),
                title=str(msg.get("title", "")),
                artist=str(msg.get("artist", "")),
                album=str(msg.get("album", "")),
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
                art_key=str(msg.get("art_key", "")),
                art_bytes=art_bytes,
                updated_mono=time.monotonic(),
                available_sessions=sessions_list,
            )
            self._signals.snapshot_ready.emit(snap)

        rc = proc.wait()
        self._ps_proc = None
        if not self._stop_flag.is_set():
            return False, f"PowerShell helper terminated (rc={rc})"
        return True, ""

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
        if props and props.thumbnail and art_key and art_key not in self._art_cache:
            art_bytes = await self._read_thumbnail(props.thumbnail)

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
            updated_mono=time.monotonic(),
            available_sessions=available,
        )
        self._signals.snapshot_ready.emit(snap)

    async def _read_thumbnail(self, thumb_ref: Any) -> Optional[bytes]:
        import importlib

        streams_mod = importlib.import_module(f"{self._winrt_pkg or 'winrt'}.windows.storage.streams")
        DataReader = streams_mod.DataReader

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
                self._art_cache[snap.art_key] = pix

        self._snapshot = snap
        self._sync_ui()
        self._update_tick_timer()

        if self.ctx:
            self.ctx.event_bus.emit("media_updated", snap)

            if snap.title and snap.status in ("PLAYING", "PAUSED"):
                self.ctx.activity_manager.push(
                    Activity(
                        id="media_now_playing",
                        source=self.id,
                        priority=self.priority,
                        title=snap.title,
                        subtitle=snap.artist or snap.app_name,
                        compact_widget=self.compact_view(),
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
        pix = self._art_cache.get(s.art_key)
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
        if sid and sid != self._selected_session_id:
            self._selected_session_id = str(sid)
            if self._ps_proc is not None and self._ps_proc.stdin:
                self._send_ps_cmd({"cmd": "select", "sid": str(sid)})
            elif self._loop is not None:
                asyncio.run_coroutine_threadsafe(self._emit_snapshot(), self._loop)

    def _on_seek_released(self) -> None:
        self._seeking = False
        if not self._e_seek or self._snapshot.duration_sec <= 0:
            return
        ratio = self._e_seek.value() / 1000.0
        target_sec = ratio * self._snapshot.duration_sec
        self._dispatch_control("seek", target_sec)

    def _send_ps_cmd(self, payload: dict[str, Any]) -> None:
        if self._ps_proc is not None and self._ps_proc.stdin:
            try:
                self._ps_proc.stdin.write(json.dumps(payload) + "\n")
                self._ps_proc.stdin.flush()
            except Exception:
                pass

    def _dispatch_control(self, action: str, arg: Any = None) -> None:
        if self._ps_proc is not None and self._smtc_available:
            self._send_ps_cmd({"cmd": action, "arg": arg})
            return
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
        if self._ps_proc is not None:
            self._send_ps_cmd({"cmd": "pause" if paused else "resume"})
