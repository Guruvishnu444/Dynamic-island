"""Page loading, wheel routing and touchpad motion."""

from __future__ import annotations

import math
import time
from typing import Optional

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QPixmap, QWheelEvent
from PySide6.QtWidgets import QAbstractScrollArea, QScrollArea, QWidget

from edge_island.core.frame_stats import summarize_frame_intervals
from edge_island.core.island_layout import IslandState
from edge_island.core.logger import get_logger
from edge_island.core.module_base import IslandModule
from edge_island.core.theme import qcolor_from_hex
from edge_island.ui.widgets.icons import make_pixmap

log = get_logger("island_window")

_PAGE_ICONS = {
    "media": "music", "sticky_notes": "pages", "timer": "timer",
    "calendar": "calendar", "system_stats": "pulse", "clipboard": "clipboard",
    "file_tray": "folder", "lyrics": "music", "weather": "globe", "notifications": "bell",
}


class IslandPagingMixin:
    def rebuild_pages(self) -> None:
        """Register lazy page hosts for modules; instantiate expanded_view() only on demand."""
        self._page_motion_timer.stop()
        self._page_stack.finish_motion(max(0, self._page_stack.currentIndex()))
        current_mod_id = None
        idx = self._page_stack.currentIndex()
        if 0 <= idx < len(self._page_modules):
            current_mod_id = self._page_modules[idx].id

        blocker = QSignalBlocker(self._page_stack)
        while self._page_stack.count() > 0:
            w = self._page_stack.widget(0)
            self._page_stack.removeWidget(w)
            if w is not self._empty_page:
                w.takeWidget()
                w.deleteLater()

        self._page_modules.clear()
        self._page_hosts.clear()
        self._page_populated.clear()

        for mod in self._modules:
            if type(mod).expanded_view is IslandModule.expanded_view:
                continue
            host = QScrollArea(self._page_stack)
            host.setFrameShape(QScrollArea.Shape.NoFrame)
            host.setWidgetResizable(True)
            self._page_modules.append(mod)
            self._page_hosts.append(host)
            self._page_stack.addWidget(host)

        self._dots_bar.set_labels([module.name for module in self._page_modules])
        self._refresh_page_colors()
        if not self._page_modules:
            self._page_stack.addWidget(self._empty_page)
            self._page_title.setText("Edge Island")
            self._page_icon.hide()
            self._dots_bar.set_pages(1, 0)
            self._page_motion.set_pages(1, 0)
        else:
            target_idx = 0
            lookup_id = current_mod_id
            if not lookup_id and bool(self._config.get("behavior", "remember_last_page", default=True)):
                lookup_id = str(self._config.get("behavior", "last_page_id", default="")) or None
            if lookup_id:
                for i, m in enumerate(self._page_modules):
                    if m.id == lookup_id:
                        target_idx = i
                        break
            self._page_stack.setCurrentIndex(target_idx)
            self._page_motion.set_pages(len(self._page_modules), target_idx)
            blocker.unblock()
            self._on_page_changed(target_idx)
        self._page_motion_pair = None

    def _ensure_page_populated(self, idx: int) -> None:
        if idx in self._page_populated or not (0 <= idx < len(self._page_modules)):
            return
        mod = self._page_modules[idx]
        host = self._page_hosts[idx]
        try:
            view = mod.expanded_view()
        except Exception:
            log.exception("Module '%s' expanded_view() failed", mod.id)
            view = None
        if view is not None:
            host.setStyleSheet(self._theme.build_widget_stylesheet(mod.id))
            host.setWidget(view)
            view.setAutoFillBackground(False)
            self._page_populated.add(idx)

    def _on_dot_clicked(self, idx: int) -> None:
        cur = self._page_stack.currentIndex()
        if idx == cur or not (0 <= idx < len(self._page_modules)):
            return
        self._cancel_page_motion()
        direction = 1 if idx > cur else -1
        self._ensure_page_populated(idx)
        self._page_stack.slide_to(idx, direction)
        self._bus.emit("island_interacted", "page_dot")

    def step_page(self, delta: int) -> None:
        count = len(self._page_modules)
        if count <= 1 or delta == 0:
            return
        self._cancel_page_motion()
        cur = self._page_stack.currentIndex()
        wrap = bool(self._config.get("behavior", "scroll_wrap", default=True))
        if wrap:
            nxt = (cur + delta) % count
        else:
            nxt = max(0, min(count - 1, cur + delta))
            if nxt == cur:
                return
        direction = 1 if delta > 0 else -1
        self._ensure_page_populated(nxt)
        self._page_stack.slide_to(nxt, direction)
        self._bus.emit("island_interacted", "page_step")

    def show_module_page(self, module_id: str) -> None:
        """Switch expanded view to a specific module ID and expand."""
        self._cancel_page_motion()
        for i, m in enumerate(self._page_modules):
            if m.id == module_id:
                self._ensure_page_populated(i)
                cur = self._page_stack.currentIndex()
                if i != cur:
                    self._page_stack.slide_to(i, 1 if i > cur else -1)
                break
        self.set_state(IslandState.EXPANDED)

    def _persist_last_page(self) -> None:
        if not bool(self._config.get("behavior", "remember_last_page", default=True)):
            return
        idx = self._page_stack.currentIndex()
        if 0 <= idx < len(self._page_modules):
            mod_id = self._page_modules[idx].id
            if mod_id != self._config.get("behavior", "last_page_id", default=""):
                self._config.set_value(mod_id, "behavior", "last_page_id", save=True, emit=False)

    def _is_header_or_dots_widget(self, w: QWidget) -> bool:
        cur: Optional[QWidget] = w
        while cur is not None:
            if cur in (self._expanded_header_widget, self._dots_bar):
                return True
            if cur is self:
                break
            cur = cur.parentWidget()
        return False

    @staticmethod
    def _find_scrollable_ancestor(w: QWidget, stop_at: QWidget) -> Optional[QAbstractScrollArea]:
        cur: Optional[QWidget] = w
        while cur is not None and cur is not stop_at:
            if isinstance(cur, QAbstractScrollArea):
                vbar = cur.verticalScrollBar()
                hbar = cur.horizontalScrollBar()
                if (vbar and vbar.maximum() > vbar.minimum()) or (hbar and hbar.maximum() > hbar.minimum()):
                    return cur
            cur = cur.parentWidget()
        return None

    def _handle_expanded_wheel(self, target_widget: QWidget, event: QWheelEvent) -> bool:
        if len(self._page_modules) <= 1:
            return False
        dx = int(event.angleDelta().x())
        dy = int(event.angleDelta().y())
        pixel = event.pixelDelta()
        px, py = int(pixel.x()), int(pixel.y())
        has_pixels = px != 0 or py != 0
        primary = (px if abs(px) > abs(py) else py) if has_pixels else (dx if abs(dx) > abs(dy) else dy)
        phase = event.phase()
        phase_names = {
            Qt.ScrollPhase.ScrollBegin: "begin",
            Qt.ScrollPhase.ScrollUpdate: "update",
            Qt.ScrollPhase.ScrollEnd: "end",
            Qt.ScrollPhase.ScrollMomentum: "momentum",
        }
        phase_name = phase_names.get(phase, "none")
        self._log_page_input(dx, dy, px, py, phase_name, "received")
        if not self._page_motion.momentum.accepts(phase_name):
            self._log_page_input(dx, dy, px, py, phase_name, "momentum-suppressed")
            return True

        if primary == 0 and phase_name not in ("begin", "end"):
            return False

        now = time.monotonic()
        if phase_name == "begin":
            self._page_motion.momentum.begin()
            if self._is_header_or_dots_widget(target_widget):
                self._page_motion.begin_touch(now)
                self._start_page_motion(now)
                self._log_page_input(dx, dy, px, py, phase_name, "begin")
                return True
            return False

        # Trackpad deltas stay continuous; mouse wheel detents are queued as page steps.
        is_touch_update = has_pixels or phase_name in ("update", "end")
        if is_touch_update and phase_name != "end":
            if not self._is_header_or_dots_widget(target_widget):
                sa = self._find_scrollable_ancestor(target_widget, self._page_stack)
                if sa is not None:
                    use_h = abs(px or dx) > abs(py or dy) and sa.horizontalScrollBar().maximum() > sa.horizontalScrollBar().minimum()
                    bar = sa.horizontalScrollBar() if use_h else sa.verticalScrollBar()
                    moving_forward = primary < 0
                    at_end = (bar.value() >= bar.maximum()) if moving_forward else (bar.value() <= bar.minimum())
                    if not at_end:
                        self._was_at_scroll_end = False
                        self._wheel_accum = 0
                        return False
                    if not self._was_at_scroll_end:
                        self._was_at_scroll_end = True
                        self._last_scroll_end_mono = now
                        self._wheel_accum = 0
                        self._log_page_input(dx, dy, px, py, phase_name, "scroll-boundary")
                        return True
                    if now - self._last_scroll_end_mono < 0.180:
                        return True
                else:
                    self._was_at_scroll_end = False
            else:
                self._was_at_scroll_end = False

            if primary == 0:
                return True
            invert = bool(self._config.get("behavior", "scroll_invert", default=False))
            scroll_delta = -float(primary)
            if invert:
                scroll_delta = -scroll_delta
            smoothing = float(self._config.get("behavior", "scroll_smoothing", default=0.35))
            page_span = max(180.0, float(self._page_stack.width()) * (0.72 + 0.22 * smoothing))
            delta_pages = scroll_delta / page_span if has_pixels else scroll_delta / 120.0
            self._page_motion.touch_delta(delta_pages, now, bool(self._config.get("behavior", "scroll_wrap", default=True)))
            self._start_page_motion(now)
            self._log_page_input(dx, dy, px, py, phase_name, "touch-update")
            return True

        if phase_name == "end":
            if not self._page_motion.gesture_active:
                return False
            self._page_motion.settle_touch(
                now,
                float(self._config.get("behavior", "snap_strength", default=0.5)),
                bool(self._config.get("behavior", "scroll_wrap", default=True)),
            )
            self._start_page_motion(now)
            self._log_page_input(dx, dy, px, py, phase_name, "touch-end")
            return True

        if primary == 0:
            return False

        # Wheel over header or bottom dots always switches pages immediately
        if not self._is_header_or_dots_widget(target_widget):
            sa = self._find_scrollable_ancestor(target_widget, self._page_stack)
            if sa is not None:
                use_h = abs(dx) > abs(dy) and sa.horizontalScrollBar().maximum() > sa.horizontalScrollBar().minimum()
                bar = sa.horizontalScrollBar() if use_h else sa.verticalScrollBar()
                moving_forward = primary < 0
                at_end = (bar.value() >= bar.maximum()) if moving_forward else (bar.value() <= bar.minimum())
                if not at_end:
                    self._was_at_scroll_end = False
                    self._wheel_accum = 0
                    return False
                if not self._was_at_scroll_end:
                    self._was_at_scroll_end = True
                    self._last_scroll_end_mono = now
                    self._wheel_accum = 0
                    self._log_page_input(dx, dy, px, py, phase_name, "scroll-boundary")
                    return True
                if (now - self._last_scroll_end_mono) < 0.180:
                    self._wheel_accum = 0
                    return True
            else:
                self._was_at_scroll_end = False
        else:
            self._was_at_scroll_end = False

        step_dir = 1 if primary < 0 else -1
        if self._wheel_accum * primary < 0:
            self._wheel_accum = 0
        self._wheel_accum += primary
        notches = abs(self._wheel_accum) // 120
        if notches:
            self._wheel_accum -= (120 * notches) * (1 if self._wheel_accum > 0 else -1)
            self._page_frame_times.clear()
            invert = bool(self._config.get("behavior", "scroll_invert", default=False))
            if invert:
                step_dir = -step_dir
            self._page_motion.queue_wheel(
                step_dir,
                int(notches),
                bool(self._config.get("behavior", "scroll_wrap", default=True)),
                now,
            )
            self._start_page_motion(now)
            self._log_page_input(dx, dy, px, py, phase_name, f"wheel-{int(notches)}")
        return True

    def _log_page_input(self, dx: int, dy: int, px: int, py: int, phase: str, action: str) -> None:
        if bool(self._config.get("debug", "page_input", default=False)):
            log.debug(
                "Page input angle=(%d,%d) pixel=(%d,%d) phase=%s action=%s",
                dx,
                dy,
                px,
                py,
                phase,
                action,
            )

    def _start_page_motion(self, now: float) -> None:
        # Do not restart a running timer. Input can arrive faster than the display.
        if not self._page_motion_timer.isActive():
            self._sync_refresh_rate(self._target_screen())
            self._page_stack.clear_motion_frame()
            self._page_motion_last_tick = now
            self._page_motion_timer.start()
        if not self._page_motion.gesture_active and self._effective_page_transition() == "none":
            self._advance_page_motion()

    def _cancel_page_motion(self) -> None:
        if not hasattr(self, "_page_motion_timer"):
            return
        self._page_motion_timer.stop()
        self._wheel_accum = 0
        self._was_at_scroll_end = False
        current = max(0, self._page_stack.currentIndex())
        self._page_motion.set_pages(max(1, len(self._page_modules)), current)
        self._page_stack.finish_motion(current)
        self._dots_bar.set_position(float(current))
        self._page_motion_pair = None
        self._page_frame_times.clear()

    def _advance_page_motion(self) -> None:
        if len(self._page_modules) <= 1:
            self._page_motion_timer.stop()
            return
        now = time.monotonic()
        dt = max(0.001, now - self._page_motion_last_tick)
        self._page_motion_last_tick = now
        wrap = bool(self._config.get("behavior", "scroll_wrap", default=True))

        if self._page_motion.gesture_active:
            if self._page_motion.settle_if_idle(
                now,
                float(self._config.get("behavior", "snap_strength", default=0.5)),
                wrap,
            ):
                self._log_page_input(0, 0, 0, 0, "idle", "touch-idle-settle")

        if not self._page_motion.gesture_active and self._effective_page_transition() == "none":
            self._page_motion.position = self._page_motion.target
            self._page_motion.velocity = 0.0

        if not self._page_motion.gesture_active and self._page_motion.is_animating:
            if bool(self._config.get("debug", "frame_stats", default=False)):
                self._page_frame_times.append(dt * 1000.0)
            smoothing = max(0.0, min(1.0, float(self._config.get("behavior", "scroll_smoothing", default=0.35))))
            # Keep the spring close to critical damping for a quick settle
            # without the overshoot that makes page scrolling feel loose.
            frequency = 42.0 - 14.0 * smoothing
            stiffness = frequency ** 2
            damping = 2.0 * frequency
            anim_cfg = self._config.get("animation", default={})
            speed = max(0.5, min(2.0, float(anim_cfg.get("speed", 1.0))))
            self._page_motion.step(dt * speed, stiffness, damping)

        if self._page_motion.gesture_active or self._page_motion.is_animating:
            if self._effective_page_transition() != "none":
                self._update_page_motion_overlay()
            return

        target_page = self._page_motion.normalize_position(wrap)
        previous = self._page_stack.currentIndex()
        self._ensure_page_populated(target_page)
        self._page_stack.finish_motion(target_page)
        self._dots_bar.set_position(float(target_page))
        self._page_motion_pair = None
        self._page_motion_timer.stop()
        if target_page != previous:
            self._was_at_scroll_end = False
            self._bus.emit("island_interacted", "page_step")
        self._log_page_frame_stats()

    def _update_page_motion_overlay(self) -> None:
        count = len(self._page_modules)
        if count <= 1:
            return
        position = self._page_motion.position
        self._dots_bar.set_position(position)
        # Reuse the same pair of images when a finger reverses mid-swipe.
        old_raw = math.floor(position)
        if not bool(self._config.get("behavior", "scroll_wrap", default=True)):
            old_raw = max(0, min(count - 2, old_raw))
        progress = position - old_raw
        old_idx, new_idx = old_raw % count, (old_raw + 1) % count

        for idx in (old_idx, new_idx):
            self._ensure_page_populated(idx)
        old_widget = self._page_stack.widget(old_idx)
        new_widget = self._page_stack.widget(new_idx)
        if old_widget is None or new_widget is None:
            return
        pair = (old_idx, new_idx)
        if pair != self._page_motion_pair:
            size = self._page_stack.size()
            old_widget.resize(size)
            new_widget.resize(size)
            old_pix = old_widget.grab()
            new_pix = new_widget.grab()
        else:
            old_pix = QPixmap()
            new_pix = QPixmap()
        mode = self._effective_page_transition()
        self._page_stack.set_motion_frame(
            old_idx,
            new_idx,
            old_pix,
            new_pix,
            max(0.0, min(1.0, progress)),
            1,
            mode,
        )
        self._page_motion_pair = (old_idx, new_idx)

    def _log_page_frame_stats(self) -> None:
        if not self._page_frame_times:
            return
        summary = summarize_frame_intervals(self._page_frame_times)
        self._page_frame_times.clear()
        if summary is None:
            return
        log.info(
            "Page animation callback interval: p50=%.2f ms p95=%.2f ms p99=%.2f ms worst=%.2f ms (%d samples)",
            summary.p50_ms,
            summary.p95_ms,
            summary.p99_ms,
            summary.worst_ms,
            summary.count,
        )

    def _collect_page_frame_sample(self, elapsed_ms: float) -> None:
        if bool(self._config.get("debug", "frame_stats", default=False)):
            self._page_frame_times.append(float(elapsed_ms))

    def _on_page_changed(self, idx: int) -> None:
        if not self._page_motion_timer.isActive():
            self._page_motion.set_pages(max(1, len(self._page_modules)), max(0, idx))
        if 0 <= idx < len(self._page_modules):
            if self._state == IslandState.EXPANDED:
                self._ensure_page_populated(idx)
            mod = self._page_modules[idx]
            self._page_title.setText(mod.name)
            self._sync_page_icon()
            self._dots_bar.set_pages(len(self._page_modules), idx)
            self._bus.emit("current_page_changed", mod.id)
            if bool(self._config.get("behavior", "remember_last_page", default=True)):
                self._last_page_save_timer.start()
        else:
            self._page_title.setText("Edge Island")
            self._dots_bar.set_pages(1, 0)
            self._bus.emit("current_page_changed", "")

    def _effective_page_transition(self) -> str:
        anim = self._config.get("animation", default={})
        mode = str(anim.get("page_transition", "shared_axis_y"))
        if self._reduce_motion():
            return "none"
        return mode if mode in ("shared_axis_y", "slide_fade", "slide", "fade", "none") else "shared_axis_y"

    def _configure_page_transitions(self) -> None:
        anim = self._config.get("animation", default={})
        speed = max(0.5, min(2.0, float(anim.get("speed", 1.0))))
        duration = max(110, min(220, round(155 / speed)))
        self._page_stack.configure_transition(self._effective_page_transition(), duration)

    def _refresh_page_colors(self) -> None:
        self._page_tints = [qcolor_from_hex(self._theme.page_accents(mod.id)[0]) for mod in self._page_modules]
        self._dots_bar.set_colors(
            self._theme.color("accent"), self._theme.color("text_secondary"), self._page_tints,
        )

    def _sync_page_icon(self) -> None:
        index = self._page_stack.currentIndex()
        if 0 <= index < len(self._page_modules):
            icon = _PAGE_ICONS.get(self._page_modules[index].id, "grid")
            color = self._page_tints[index]
            self._page_icon.setPixmap(make_pixmap(icon, color, 20))
            self._page_icon.show()
        else:
            self._page_icon.hide()
