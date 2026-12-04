"""Master volume, event-driven HUD activity, and per-app audio mixer via pycaw."""

from __future__ import annotations

from typing import Any, Optional

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)
from pycaw.callbacks import AudioEndpointVolumeCallback
from pycaw.pycaw import AudioUtilities

from edge_island.core.activity_manager import Activity
from edge_island.core.logger import get_logger
from edge_island.core.module_base import IslandModule, ModuleContext
from edge_island.ui.widgets.icons import make_icon, make_pixmap

log = get_logger("modules.volume")


class _VolumeSignals(QObject):
    changed = Signal(float, bool)


class _EndpointCallback(AudioEndpointVolumeCallback):
    def __init__(self, signals: _VolumeSignals) -> None:
        super().__init__()
        self._signals = signals

    def on_notify(
        self,
        new_volume: float,
        new_mute: int,
        _event_context: Any,
        _channels: int,
        _channel_volumes: list[float],
    ) -> None:
        self._signals.changed.emit(float(new_volume), bool(new_mute))


class VolumeModule(IslandModule):
    id = "volume"
    name = "Volume & Mixer"
    description = "Master volume HUD on any change plus per-app audio mixer."
    priority = 85
    default_enabled = True

    def __init__(self) -> None:
        super().__init__()
        self._endpoint = None
        self._callback: Optional[_EndpointCallback] = None
        self._signals = _VolumeSignals()
        self._signals.changed.connect(self._on_volume_notify)

        self._level: float = 0.5
        self._muted: bool = False
        self._updating_ui: bool = False

        self._compact: Optional[QWidget] = None
        self._compact_icon: Optional[QLabel] = None
        self._compact_bar: Optional[QProgressBar] = None
        self._compact_pct: Optional[QLabel] = None

        self._expanded: Optional[QWidget] = None
        self._master_mute_btn: Optional[QPushButton] = None
        self._master_slider: Optional[QSlider] = None
        self._master_pct: Optional[QLabel] = None
        self._refresh_btn: Optional[QPushButton] = None
        self._apps_container: Optional[QWidget] = None
        self._apps_layout: Optional[QVBoxLayout] = None

    def start(self, ctx: ModuleContext) -> None:
        self.ctx = ctx
        try:
            speakers = AudioUtilities.GetSpeakers()
            self._endpoint = speakers.EndpointVolume
            self._level = float(self._endpoint.GetMasterVolumeLevelScalar())
            self._muted = bool(self._endpoint.GetMute())
            self._callback = _EndpointCallback(self._signals)
            self._endpoint.RegisterControlChangeNotify(self._callback)
            log.info("Volume monitor active (level=%.0f%%, muted=%s)", self._level * 100, self._muted)
        except Exception:
            log.exception("Failed to initialize pycaw endpoint volume")
            self._endpoint = None

        ctx.event_bus.subscribe("volume_delta", self._on_volume_delta)
        ctx.event_bus.subscribe("volume_set", self._on_volume_set)
        ctx.event_bus.subscribe("volume_toggle_mute", self._on_toggle_mute)
        ctx.event_bus.subscribe("island_state_changed", self._on_island_state_changed)
        ctx.event_bus.subscribe("theme_reloaded", self._on_theme_reloaded)

    def stop(self) -> None:
        if self.ctx:
            self.ctx.event_bus.unsubscribe("volume_delta", self._on_volume_delta)
            self.ctx.event_bus.unsubscribe("volume_set", self._on_volume_set)
            self.ctx.event_bus.unsubscribe("volume_toggle_mute", self._on_toggle_mute)
            self.ctx.event_bus.unsubscribe("island_state_changed", self._on_island_state_changed)
            self.ctx.event_bus.unsubscribe("theme_reloaded", self._on_theme_reloaded)
            self.ctx.activity_manager.clear_source(self.id)

        if self._endpoint is not None and self._callback is not None:
            try:
                self._endpoint.UnregisterControlChangeNotify(self._callback)
            except Exception:
                log.debug("Error unregistering volume callback", exc_info=True)
        self._callback = None
        self._endpoint = None

    def is_active(self) -> bool:
        return False  # Transient HUD only; expanded page always available

    def compact_view(self) -> Optional[QWidget]:
        if self._compact is None:
            w = QWidget()
            lay = QHBoxLayout(w)
            lay.setContentsMargins(4, 0, 4, 0)
            lay.setSpacing(8)

            self._compact_icon = QLabel("")
            self._compact_icon.setFixedSize(18, 18)
            self._compact_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._compact_bar = QProgressBar()
            self._compact_bar.setRange(0, 100)
            self._compact_bar.setTextVisible(False)
            self._compact_bar.setFixedHeight(6)
            self._compact_pct = QLabel("50%")
            self._compact_pct.setFixedWidth(36)
            self._compact_pct.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

            lay.addWidget(self._compact_icon)
            lay.addWidget(self._compact_bar, 1)
            lay.addWidget(self._compact_pct)
            self._compact = w
        self._sync_compact_widgets()
        return self._compact

    def expanded_view(self) -> Optional[QWidget]:
        if self._expanded is None:
            w = QWidget()
            root = QVBoxLayout(w)
            root.setContentsMargins(2, 2, 2, 2)
            root.setSpacing(8)

            # Master row
            master_row = QHBoxLayout()
            master_row.setSpacing(8)
            self._master_mute_btn = QPushButton("")
            self._master_mute_btn.setFixedSize(32, 28)
            self._master_mute_btn.setToolTip("Mute / Unmute master volume")
            self._master_mute_btn.clicked.connect(lambda: self.toggle_mute())

            self._master_slider = QSlider(Qt.Orientation.Horizontal)
            self._master_slider.setRange(0, 100)
            self._master_slider.setToolTip("Adjust master volume")
            self._master_slider.valueChanged.connect(self._on_master_slider_changed)

            self._master_pct = QLabel("50%")
            self._master_pct.setFixedWidth(38)
            self._master_pct.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

            self._refresh_btn = QPushButton("")
            self._refresh_btn.setFixedSize(26, 26)
            self._refresh_btn.setToolTip("Refresh app mixer")
            self._refresh_btn.clicked.connect(self._refresh_app_mixer)

            master_row.addWidget(self._master_mute_btn)
            master_row.addWidget(self._master_slider, 1)
            master_row.addWidget(self._master_pct)
            master_row.addWidget(self._refresh_btn)
            root.addLayout(master_row)

            # Per-app mixer scroll area
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            self._apps_container = QWidget()
            self._apps_layout = QVBoxLayout(self._apps_container)
            self._apps_layout.setContentsMargins(0, 0, 4, 0)
            self._apps_layout.setSpacing(6)
            scroll.setWidget(self._apps_container)
            root.addWidget(scroll, 1)

            self._expanded = w

        self._sync_expanded_widgets()
        self._refresh_app_mixer()
        return self._expanded

    def adjust_volume(self, delta_pct: int) -> None:
        if self._endpoint is None:
            return
        try:
            cur = float(self._endpoint.GetMasterVolumeLevelScalar())
            new_val = max(0.0, min(1.0, cur + (delta_pct / 100.0)))
            if new_val > 0 and self._muted:
                self._endpoint.SetMute(False, None)
            self._endpoint.SetMasterVolumeLevelScalar(new_val, None)
        except Exception:
            log.exception("Failed to adjust master volume")

    def set_volume_pct(self, pct: int) -> None:
        if self._endpoint is None:
            return
        try:
            val = max(0.0, min(1.0, pct / 100.0))
            self._endpoint.SetMasterVolumeLevelScalar(val, None)
        except Exception:
            log.exception("Failed to set master volume")

    def toggle_mute(self) -> None:
        if self._endpoint is None:
            return
        try:
            cur = bool(self._endpoint.GetMute())
            self._endpoint.SetMute(not cur, None)
        except Exception:
            log.exception("Failed to toggle mute")

    def _on_volume_notify(self, new_volume: float, new_mute: bool) -> None:
        self._level = new_volume
        self._muted = new_mute
        self._sync_compact_widgets()
        self._sync_expanded_widgets()
        self._push_hud_activity()
        if self.ctx:
            self.ctx.event_bus.emit(
                "volume_changed",
                {"level": int(round(new_volume * 100)), "muted": new_mute},
            )

    def _push_hud_activity(self) -> None:
        if not self.ctx:
            return
        dur = int(self.ctx.config.get("activities", "volume_duration_ms", default=1800))
        pct = int(round(self._level * 100))
        title = "Muted" if self._muted else f"Volume {pct}%"
        self.ctx.activity_manager.push(
            Activity(
                id="volume_hud",
                source=self.id,
                priority=85,
                title=title,
                compact_widget=self.compact_view(),
                duration_ms=dur,
            )
        )

    def _fg_hex(self) -> str:
        return str(self.ctx.theme.data.get("text_primary", "#F4F6FB")) if self.ctx else "#F4F6FB"

    def _on_theme_reloaded(self, _event: str, _data: Any) -> None:
        self._sync_compact_widgets()
        self._sync_expanded_widgets()
        if self._expanded is not None:
            self._refresh_app_mixer()

    def _sync_compact_widgets(self) -> None:
        pct = int(round(self._level * 100))
        icon_name = "volume_mute" if self._muted or pct == 0 else ("volume_low" if pct < 50 else "volume_high")
        if self._compact_icon:
            self._compact_icon.setPixmap(make_pixmap(icon_name, self._fg_hex(), 16))
        if self._compact_bar:
            self._compact_bar.setValue(0 if self._muted else pct)
        if self._compact_pct:
            self._compact_pct.setText("Mute" if self._muted else f"{pct}%")

    def _sync_expanded_widgets(self) -> None:
        pct = int(round(self._level * 100))
        fg = self._fg_hex()
        icon_name = "volume_mute" if self._muted or pct == 0 else ("volume_low" if pct < 50 else "volume_high")
        self._updating_ui = True
        try:
            if self._master_mute_btn:
                self._master_mute_btn.setIcon(make_icon(icon_name, fg, 15))
            if self._refresh_btn:
                self._refresh_btn.setIcon(make_icon("refresh", fg, 14))
            if self._master_slider:
                self._master_slider.setValue(pct)
            if self._master_pct:
                self._master_pct.setText(f"{pct}%")
        finally:
            self._updating_ui = False

    def _on_master_slider_changed(self, value: int) -> None:
        if self._updating_ui:
            return
        self.set_volume_pct(value)

    def _refresh_app_mixer(self) -> None:
        if self._apps_layout is None:
            return
        while self._apps_layout.count() > 0:
            item = self._apps_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        try:
            sessions = AudioUtilities.GetAllSessions()
        except Exception as exc:
            lbl = QLabel(f"Per-app mixer unavailable: {exc}")
            lbl.setProperty("muted", True)
            lbl.setWordWrap(True)
            self._apps_layout.addWidget(lbl)
            self._apps_layout.addStretch(1)
            return

        shown = 0
        for session in sessions:
            proc = getattr(session, "Process", None)
            if proc is None:
                continue
            try:
                name = proc.name().removesuffix(".exe").capitalize()
                vol_iface = session.SimpleAudioVolume
                cur_vol = float(vol_iface.GetMasterVolume())
                is_muted = bool(vol_iface.GetMute())
            except Exception:
                continue

            row = QWidget()
            rlay = QHBoxLayout(row)
            rlay.setContentsMargins(0, 0, 0, 0)
            rlay.setSpacing(6)

            app_lbl = QLabel(name)
            app_lbl.setFixedWidth(96)
            app_lbl.setToolTip(proc.name())

            fg = self._fg_hex()
            mute_btn = QPushButton("")
            mute_btn.setFixedSize(26, 22)
            mute_btn.setIcon(make_icon("volume_mute" if is_muted else "volume_low", fg, 13))
            mute_btn.setToolTip("Mute / Unmute app")

            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setRange(0, 100)
            slider.setValue(int(round(cur_vol * 100)))

            pct_lbl = QLabel(f"{int(round(cur_vol * 100))}%")
            pct_lbl.setFixedWidth(34)
            pct_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

            def _on_slide(val: int, v=vol_iface, pl=pct_lbl) -> None:
                try:
                    v.SetMasterVolume(max(0.0, min(1.0, val / 100.0)), None)
                    pl.setText(f"{val}%")
                except Exception:
                    pass

            def _on_mute(_checked: bool = False, v=vol_iface, b=mute_btn) -> None:
                try:
                    m = not bool(v.GetMute())
                    v.SetMute(m, None)
                    b.setIcon(make_icon("volume_mute" if m else "volume_low", self._fg_hex(), 13))
                except Exception:
                    pass

            slider.valueChanged.connect(_on_slide)
            mute_btn.clicked.connect(_on_mute)

            rlay.addWidget(app_lbl)
            rlay.addWidget(mute_btn)
            rlay.addWidget(slider, 1)
            rlay.addWidget(pct_lbl)
            self._apps_layout.addWidget(row)
            shown += 1

        if shown == 0:
            empty = QLabel("No active app audio streams.")
            empty.setProperty("muted", True)
            self._apps_layout.addWidget(empty)
        self._apps_layout.addStretch(1)

    def _on_volume_delta(self, _event: str, delta: Any) -> None:
        try:
            self.adjust_volume(int(delta))
        except (TypeError, ValueError):
            pass

    def _on_volume_set(self, _event: str, pct: Any) -> None:
        try:
            self.set_volume_pct(int(pct))
        except (TypeError, ValueError):
            pass

    def _on_toggle_mute(self, _event: str, _data: Any) -> None:
        self.toggle_mute()

    def _on_island_state_changed(self, _event: str, state: Any) -> None:
        if state == "expanded" and self._expanded is not None:
            self._refresh_app_mixer()
