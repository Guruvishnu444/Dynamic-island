"""Clock and date module updating the idle pill and providing a date view."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget

from edge_island.core.module_base import IslandModule, ModuleContext


class ClockModule(IslandModule):
    id = "clock"
    name = "Clock & Date"
    description = "Displays time on the idle pill and full date/time in expanded view."
    priority = 30
    default_enabled = True

    def __init__(self) -> None:
        super().__init__()
        self._timer = QTimer()
        self._timer.timeout.connect(self._tick)
        self._paused = False
        self._hidden = False

        self._expanded: Optional[QWidget] = None
        self._time_lbl: Optional[QLabel] = None
        self._date_lbl: Optional[QLabel] = None
        self._meta_lbl: Optional[QLabel] = None

    def start(self, ctx: ModuleContext) -> None:
        self.ctx = ctx
        ctx.event_bus.subscribe("island_state_changed", self._on_state)
        ctx.event_bus.subscribe("island_paused", self._on_paused)
        self._configure_timer()
        self._tick()

    def stop(self) -> None:
        self._timer.stop()
        if self.ctx:
            self.ctx.event_bus.unsubscribe("island_state_changed", self._on_state)
            self.ctx.event_bus.unsubscribe("island_paused", self._on_paused)

    def expanded_view(self) -> Optional[QWidget]:
        if self._expanded is None:
            w = QWidget()
            lay = QVBoxLayout(w)
            lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lay.setSpacing(6)

            self._time_lbl = QLabel("--:--")
            f = QFont()
            f.setPointSize(26)
            f.setBold(True)
            self._time_lbl.setFont(f)
            self._time_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

            self._date_lbl = QLabel("")
            self._date_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

            self._meta_lbl = QLabel("")
            self._meta_lbl.setProperty("muted", True)
            self._meta_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

            fmt_btn = QPushButton("Toggle 12h / 24h")
            fmt_btn.setFixedWidth(140)
            fmt_btn.clicked.connect(self._toggle_24h)

            lay.addWidget(self._time_lbl)
            lay.addWidget(self._date_lbl)
            lay.addWidget(self._meta_lbl)
            lay.addWidget(fmt_btn, 0, Qt.AlignmentFlag.AlignCenter)
            self._expanded = w
            self._tick()
        return self._expanded

    def on_event(self, event: str, _data: Any) -> None:
        if event == "config_reloaded":
            self._configure_timer()
            self._tick()

    def _configure_timer(self) -> None:
        show_sec = bool(self.settings().get("show_seconds", False))
        self._timer.setInterval(1000 if show_sec else 5000)
        if not self._paused and not self._hidden:
            self._timer.start()

    def _on_state(self, _event: str, state: Any) -> None:
        self._hidden = state == "hidden"
        if self._hidden or self._paused:
            self._timer.stop()
        else:
            self._timer.start()
            self._tick()

    def _on_paused(self, _event: str, paused: Any) -> None:
        self._paused = bool(paused)
        if self._paused:
            self._timer.stop()
        elif not self._hidden:
            self._timer.start()
            self._tick()

    def _toggle_24h(self) -> None:
        if not self.ctx:
            return
        cur = bool(self.settings().get("use_24h", False))
        self.ctx.config.set_value(not cur, "module_settings", "clock", "use_24h")

    def _tick(self) -> None:
        now = datetime.now()
        use_24 = bool(self.settings().get("use_24h", False))
        show_sec = bool(self.settings().get("show_seconds", False))

        if use_24:
            t_fmt = "%H:%M:%S" if show_sec else "%H:%M"
            time_str = now.strftime(t_fmt)
        else:
            t_fmt = "%I:%M:%S %p" if show_sec else "%I:%M %p"
            time_str = now.strftime(t_fmt).lstrip("0")

        if self.ctx and self.ctx.island_window is not None:
            self.ctx.island_window.set_idle_text(time_str)

        if self._expanded is not None:
            self._time_lbl.setText(time_str)
            self._date_lbl.setText(now.strftime("%A, %b %d, %Y"))
            week = now.isocalendar().week
            self._meta_lbl.setText(f"Week {week} · Day {now.timetuple().tm_yday}")
