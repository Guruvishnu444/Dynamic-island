"""Timer, Stopwatch, and Pomodoro live activity module with quick presets."""

from __future__ import annotations

import time
from typing import Optional
import winsound

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from edge_island.core.activity_manager import Activity
from edge_island.core.logger import get_logger
from edge_island.core.module_base import IslandModule, ModuleContext
from edge_island.ui.widgets.gauge import RingGauge

log = get_logger("modules.timer")


def _fmt_mmss(total_sec: int) -> str:
    total_sec = max(0, int(total_sec))
    h, rem = divmod(total_sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


class TimerModule(IslandModule):
    id = "timer"
    name = "Timer & Pomodoro"
    description = "Countdown presets, stopwatch, and Pomodoro cycles as live activities."
    priority = 75
    default_enabled = True

    def __init__(self) -> None:
        super().__init__()
        self._timer = QTimer()
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._on_tick)

        self._mode: str = "timer"  # timer | stopwatch | pomodoro
        self._running: bool = False
        self._seconds: int = 300
        self._duration = self._seconds
        self._paused = False
        self._fraction = 0.0
        self._mode_buttons: dict[str, QPushButton] = {}
        self._pomo_phase: str = "Work"
        self._last_tick_mono: Optional[float] = None

        self._compact: Optional[QWidget] = None
        self._c_lbl: Optional[QLabel] = None

        self._expanded: Optional[QWidget] = None
        self._e_display: Optional[QLabel] = None
        self._e_status: Optional[QLabel] = None
        self._e_start_btn: Optional[QPushButton] = None
        self._e_custom_spin: Optional[QSpinBox] = None

    def start(self, ctx: ModuleContext) -> None:
        self.ctx = ctx

    def stop(self) -> None:
        self._timer.stop()
        self._running = False
        if self.ctx:
            self.ctx.activity_manager.clear_source(self.id)

    def compact_view(self) -> Optional[QWidget]:
        if self._compact is None:
            w = QWidget()
            lay = QHBoxLayout(w)
            lay.setContentsMargins(4, 0, 4, 0)
            self._c_lbl = QLabel("Timer · 05:00")
            self._c_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lay.addWidget(self._c_lbl)
            self._compact = w
        self._sync_labels()
        return self._compact

    def expanded_view(self) -> Optional[QWidget]:
        if self._expanded is None:
            w = QWidget()
            root = QVBoxLayout(w)
            root.setContentsMargins(2, 2, 2, 2)
            root.setSpacing(6)

            mode_row = QHBoxLayout()
            group = QButtonGroup(w)
            for m_id, label in (("timer", "Timer"), ("stopwatch", "Stopwatch"), ("pomodoro", "Pomodoro")):
                b = QPushButton(label)
                b.setFixedHeight(26)
                b.setCheckable(True)
                b.setProperty("small", True)
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                group.addButton(b)
                self._mode_buttons[m_id] = b
                b.clicked.connect(lambda _=False, md=m_id: self._set_mode(md))
                mode_row.addWidget(b)
            root.addLayout(mode_row)

            middle = QHBoxLayout()
            self._progress = RingGauge(self)
            self._progress.setMaximumWidth(68)
            middle.addWidget(self._progress)
            digits = QVBoxLayout()
            digits.setSpacing(0)
            self._e_display = QLabel("05:00")
            self._e_display.setObjectName("TimerDigits")
            self._e_status = QLabel("Ready")
            self._e_status.setObjectName("PageAccent")
            digits.addStretch()
            digits.addWidget(self._e_display)
            digits.addWidget(self._e_status)
            digits.addStretch()
            middle.addLayout(digits, 1)
            self._e_start_btn = QPushButton("Start")
            self._e_start_btn.setProperty("primary", True)
            self._e_start_btn.clicked.connect(self._toggle_run)
            reset_btn = QPushButton("Reset")
            reset_btn.clicked.connect(self._reset)
            for action in (self._e_start_btn, reset_btn):
                action.setFixedSize(78, 32)
                action.setCursor(Qt.CursorShape.PointingHandCursor)
                middle.addWidget(action)
            root.addLayout(middle, 1)

            # Presets row
            self._presets = QWidget()
            presets = QHBoxLayout(self._presets)
            presets.setContentsMargins(0, 0, 0, 0)
            for mins in self.settings().get("presets_minutes", [1, 5, 15, 25]):
                pb = QPushButton(f"{mins}m")
                pb.setProperty("small", True)
                pb.setCursor(Qt.CursorShape.PointingHandCursor)
                pb.setFixedHeight(26)
                pb.clicked.connect(lambda _=False, m=int(mins): self._start_preset(m))
                presets.addWidget(pb)

            self._e_custom_spin = QSpinBox()
            self._e_custom_spin.setRange(1, 240)
            self._e_custom_spin.setValue(10)
            self._e_custom_spin.setSuffix("m")
            self._e_custom_spin.setAccessibleName("Custom timer in minutes")
            self._e_custom_spin.setToolTip("Type a duration from 1 to 240 minutes")
            self._e_custom_spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
            self._e_custom_spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._e_custom_spin.setFixedSize(56, 26)
            for symbol, label, step in (("−", "Remove one minute", self._e_custom_spin.stepDown),
                                        ("+", "Add one minute", self._e_custom_spin.stepUp)):
                adjust = QPushButton(symbol)
                adjust.setAccessibleName(label)
                adjust.setToolTip(label)
                adjust.setAutoRepeat(True)
                adjust.setFixedSize(26, 26)
                adjust.setStyleSheet("QPushButton { padding: 0; font-size: 16px; }")
                adjust.setCursor(Qt.CursorShape.PointingHandCursor)
                adjust.clicked.connect(step)
                presets.addWidget(adjust)
                if symbol == "−":
                    presets.addWidget(self._e_custom_spin)
            set_b = QPushButton("Go")
            set_b.setProperty("small", True)
            set_b.setCursor(Qt.CursorShape.PointingHandCursor)
            set_b.setToolTip("Start a custom countdown")
            set_b.setFixedHeight(26)
            set_b.clicked.connect(lambda: self._start_preset(self._e_custom_spin.value()))
            presets.addWidget(set_b)
            root.addWidget(self._presets)

            self._expanded = w
        self._sync_labels()
        return self._expanded

    def _set_mode(self, mode: str) -> None:
        if self._mode == mode:
            return
        self._mode = mode
        self._duration = 300
        self._reset()

    def _start_preset(self, minutes: int) -> None:
        self._mode = "timer"
        self._seconds = max(1, minutes) * 60
        self._duration = self._seconds
        self._paused = False
        self._fraction = 0.0
        self._running = True
        self._last_tick_mono = time.monotonic()
        self._timer.start(1000)
        self._push_activity()
        self._sync_labels()

    def _toggle_run(self) -> None:
        if self._running:
            self._on_tick()
            if not self._running:
                return
            self._fraction = time.monotonic() - self._last_tick_mono
            self._paused = True
            self._running = False
            self._timer.stop()
            self._last_tick_mono = None
        else:
            if self._mode != "stopwatch" and self._seconds <= 0:
                self._seconds = self._duration
            self._running = True
            self._paused = False
            self._last_tick_mono = time.monotonic() - self._fraction
            self._timer.start(max(1, 1000 - int(self._fraction * 1000)))
            self._push_activity()
        self._sync_labels()

    def _reset(self) -> None:
        self._timer.stop()
        self._last_tick_mono = None
        self._running = False
        self._paused = False
        self._fraction = 0.0
        if self._mode == "stopwatch":
            self._seconds = 0
        elif self._mode == "pomodoro":
            self._pomo_phase = "Work"
            self._seconds = int(self.settings().get("pomodoro_work_min", 25)) * 60
            self._duration = self._seconds
        else:
            self._seconds = self._duration
        if self.ctx:
            self.ctx.activity_manager.remove("timer_live")
        self._sync_labels()

    def _on_tick(self) -> None:
        if self._timer.interval() != 1000:
            self._timer.setInterval(1000)
        now = time.monotonic()
        if self._last_tick_mono is None:
            self._last_tick_mono = now
            return
        elapsed = int(now - self._last_tick_mono)
        if elapsed <= 0:
            return
        self._last_tick_mono += elapsed
        if self._mode == "stopwatch":
            self._seconds += elapsed
        else:
            remaining = elapsed
            while self._running and remaining >= self._seconds:
                remaining -= max(1, self._seconds)
                self._seconds = 0
                self._handle_finished()
                if self._mode != "pomodoro" or not self._running:
                    break
            if self._running and remaining:
                self._seconds = max(0, self._seconds - remaining)
        self._sync_labels()
        if self._running:
            self._push_activity()

    def _handle_finished(self) -> None:
        try:
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
        except Exception:
            log.debug("Windows could not play the timer sound", exc_info=True)

        if self._mode == "pomodoro":
            if self._pomo_phase == "Work":
                self._pomo_phase = "Break"
                self._seconds = int(self.settings().get("pomodoro_break_min", 5)) * 60
            else:
                self._pomo_phase = "Work"
                self._seconds = int(self.settings().get("pomodoro_work_min", 25)) * 60
            self._duration = self._seconds
            return

        self._running = False
        self._fraction = 0.0
        self._timer.stop()
        if self.ctx:
            self.ctx.activity_manager.push(
                Activity(
                    id="timer_live",
                    source=self.id,
                    priority=82,
                    title="Timer Complete",
                    duration_ms=4000,
                )
            )

    def _push_activity(self) -> None:
        if not self.ctx:
            return
        self.ctx.activity_manager.push(
            Activity(
                id="timer_live",
                source=self.id,
                priority=self.priority,
                title=self._status_prefix(),
                compact_widget=self.compact_view(),
                duration_ms=0,
            )
        )

    def _status_prefix(self) -> str:
        t = _fmt_mmss(self._seconds)
        if self._mode == "stopwatch":
            return f"Stopwatch · {t}"
        if self._mode == "pomodoro":
            return f"{self._pomo_phase} · {t}"
        return f"Timer · {t}"

    def _sync_labels(self) -> None:
        txt = self._status_prefix()
        if self._c_lbl:
            self._c_lbl.setText(f"Paused · {txt}" if self._paused else txt)
        if self._e_display:
            self._mode_buttons[self._mode].setChecked(True)
            self._presets.setVisible(self._mode == "timer")
            self._progress.setVisible(self._mode != "stopwatch")
            self._progress.setRange(0, self._duration)
            self._progress.setValue(max(0, self._duration - self._seconds))
            self._e_display.setText(_fmt_mmss(self._seconds))
        if self._e_status:
            state = "Running" if self._running else "Ready"
            if self._paused:
                state = "Paused"
            elif self._mode == "timer" and self._seconds == 0:
                state = "Complete"
            self._e_status.setText(f"{self._pomo_phase} · {state}" if self._mode == "pomodoro" else state)
        if self._e_start_btn:
            self._e_start_btn.setText("Pause" if self._running else "Resume" if self._paused else "Start")
