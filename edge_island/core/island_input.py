"""Mouse, keyboard, drop and hover handling for the island."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QCursor, QDragEnterEvent, QDropEvent, QKeyEvent, QMouseEvent, QWheelEvent
from PySide6.QtWidgets import QApplication, QLineEdit, QMenu, QPlainTextEdit, QTextEdit, QWidget

from edge_island.core.config import DEFAULT_CONFIG
from edge_island.core.island_layout import IslandState
from edge_island.core.winutil import apply_tool_window_style


class IslandInputMixin:
    def _update_edge_hover(self, global_pos: QPoint) -> None:
        on_line = self._on_edge_line(global_pos)
        self._set_hovered(on_line)
        if on_line:
            self._schedule_edge_reveal()
        else:
            self._edge_reveal_timer.stop()

    def _is_cursor_interacting(self) -> bool:
        if self._menu_open or self._drag_start_x is not None:
            return True
        return self.isVisible() and not self._edge_tucked and self._over_panel(self.mapFromGlobal(QCursor.pos()))

    def _over_panel(self, pos: QPoint) -> bool:
        if self._point_in_pill(pos):
            return True
        global_pos = self.mapToGlobal(pos)
        point = QPointF(global_pos) + QPointF(0.5, 0.5)
        # A fast pointer can reach a tab before the opening animation gets there.
        if self._animator.is_running and self._panel_target.contains(point):
            return True
        # Cover the gap from the trigger to the open panel only along the line.
        if self._config.get("edge_line", "hide_when_idle", default=False):
            return self._edge_trigger_rect().contains(global_pos)
        bar, _ = self._tucked_geometry(IslandState.IDLE, include_gap=True)
        return bar.contains(point)

    def _schedule_edge_reveal(self) -> None:
        if not self._edge_tucked or self._paused or self._auto_hidden or self._manually_hidden:
            return
        if self._edge_reveal_timer.isActive():
            return
        delay = int(self._config.get("edge_line", "reveal_delay_ms", default=60))
        if delay <= 0:
            self._on_edge_reveal_timeout()
        else:
            self._edge_reveal_timer.start(delay)

    def _on_edge_reveal_timeout(self) -> None:
        if not self._edge_tucked or self._paused or self._auto_hidden or self._manually_hidden:
            return
        if not self._on_edge_line(QCursor.pos()):
            self._set_hovered(False)
            return
        if self._activities.current:
            target = IslandState.COMPACT
        elif self._config.get("behavior", "hover_expand", default=True):
            target = IslandState.EXPANDED
        else:
            target = IslandState.IDLE
        self._reveal_from_edge(target)
        self._watch_for_exit()

    def _watch_for_exit(self) -> None:
        if (
            not self._edge_tucked and not self._menu_open
            and self._state in (IslandState.EXPANDED, IslandState.IDLE)
            and not self._edge_exit_timer.isActive()
        ):
            self._edge_exit_timer.start()

    def _check_edge_exit(self) -> None:
        # A child widget can miss the final leave event even after the opening
        # animation has settled. Only watch while the panel can auto-collapse.
        if (
            self._menu_open or self._edge_tucked or not self.isVisible()
            or self._state == IslandState.COMPACT
        ):
            self._edge_exit_timer.stop()
            return
        if not self._is_cursor_interacting():
            self._hover_timer.stop()
            self._set_hovered(False)
            self._collapse_after_leave()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self._edge_tucked and not self._point_in_pill(event.position().toPoint()):
            return
        if event.mimeData().hasUrls() and any(m.id == "file_tray" for m in self._modules):
            event.acceptProposedAction()
            self.show_module_page("file_tray")

    def dropEvent(self, event: QDropEvent) -> None:
        if event.mimeData().hasUrls() and any(m.id == "file_tray" for m in self._modules):
            paths = [u.toLocalFile() for u in event.mimeData().urls() if u.toLocalFile()]
            if paths:
                self._bus.emit("file_tray_dropped", paths)
                self.show_module_page("file_tray")
            event.acceptProposedAction()

    def _set_hovered(self, hovered: bool) -> None:
        if hovered != self._hovered:
            self._hovered = hovered
            self._bus.emit("island_hover_changed", hovered)
            self.update()

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        if self._edge_tucked:
            self._update_edge_hover(event.globalPosition().toPoint())
            return
        self._update_panel_hover(event.position().toPoint())

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        super().mouseMoveEvent(event)
        if self._edge_tucked:
            self._update_edge_hover(event.globalPosition().toPoint())
            return
        if self._drag_start_x is not None and self._state == IslandState.EXPANDED:
            dx = int(event.position().x()) - self._drag_start_x
            if abs(dx) > 48:
                self.step_page(-1 if dx > 0 else 1)
                self._drag_start_x = int(event.position().x())
            return

        self._update_panel_hover(event.position().toPoint())

    def _update_panel_hover(self, pos: QPoint) -> None:
        inside = self._over_panel(pos)
        self._set_hovered(inside)
        if inside:
            self._collapse_timer.stop()
            self._watch_for_exit()
            self._schedule_hover_expand()
        else:
            self._hover_timer.stop()
            if self._state in (IslandState.EXPANDED, IslandState.IDLE):
                self._collapse_after_leave()

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self._hover_timer.stop()
        self._edge_reveal_timer.stop()
        self._set_hovered(False)
        if self._pressed:
            self._pressed = False
            self.update()
        if self._state in (IslandState.EXPANDED, IslandState.IDLE):
            self._collapse_after_leave()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        pos = event.position().toPoint()
        if not self._point_in_pill(pos):
            super().mousePressEvent(event)
            return

        if event.button() == Qt.MouseButton.MiddleButton:
            if self._config.get("behavior", "middle_click_play_pause", default=True):
                self._bus.emit("media_action", "play_pause")
                self._bus.emit("island_interacted", "middle_click")
            event.accept()
            return

        if event.button() == Qt.MouseButton.LeftButton:
            self._bus.emit("island_interacted", "click")
            if self._state == IslandState.EXPANDED:
                self._pressed = True
                self._drag_start_x = int(event.position().x())
                self.update()
            else:
                self._expand_current_activity()
                self._watch_for_exit()
            event.accept()
            return

        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._pressed:
            self._pressed = False
            self.update()
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._drag_start_x is not None
        ):
            self._drag_start_x = None
            if not self._over_panel(event.position().toPoint()):
                self._collapse_after_leave()
        super().mouseReleaseEvent(event)

    def activate_for_input(self) -> None:
        """Allow keyboard input until the panel closes."""
        if not self._accepts_input:
            apply_tool_window_style(int(self.winId()), no_activate=False)
            self._accepts_input = True
        self.activateWindow()

    def eventFilter(self, watched, event) -> bool:
        if (
            event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut)
            and isinstance(watched, (QLineEdit, QPlainTextEdit, QTextEdit))
            and self.isAncestorOf(watched)
        ):
            if event.type() == QEvent.Type.FocusIn:
                self.activate_for_input()
            else:
                self._watch_for_exit()
        elif (
            event.type() == QEvent.Type.Wheel
            and self._state == IslandState.EXPANDED
            and not self._edge_tucked
            and isinstance(watched, QWidget)
            and (watched is self or self.isAncestorOf(watched))
        ):
            if self._handle_expanded_wheel(watched, event):
                event.accept()
                return True
        return super().eventFilter(watched, event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if self._state == IslandState.EXPANDED and not self._edge_tucked and self._point_in_pill(event.position().toPoint()):
            if self._handle_expanded_wheel(self, event):
                event.accept()
                return
        super().wheelEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self._state == IslandState.EXPANDED and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
                backward = event.key() == Qt.Key.Key_Backtab or event.modifiers() & Qt.KeyboardModifier.ShiftModifier
                self.step_page(-1 if backward else 1)
                event.accept()
                return
            if Qt.Key.Key_1 <= event.key() <= Qt.Key.Key_9:
                index = event.key() - Qt.Key.Key_1
                if index < len(self._page_modules):
                    self._on_dot_clicked(index)
                    event.accept()
                    return
        if event.key() == Qt.Key.Key_Escape and self._state == IslandState.EXPANDED:
            self._collapse_panel()
            event.accept()
            return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event) -> None:
        if not self._point_in_pill(event.pos()):
            return
        self._menu_open = True
        self._collapse_timer.stop()
        menu = QMenu(self)

        dock_menu = menu.addMenu("Dock Side")
        current_side = self._config.get("general", "dock_side", default="top")
        for side in ("top", "bottom", "left", "right"):
            act = dock_menu.addAction(side.capitalize())
            act.setCheckable(True)
            act.setChecked(side == current_side)
            act.triggered.connect(lambda _=False, s=side: self._set_dock_side(s))

        shape_menu = menu.addMenu("Shape")
        cur_shape = str(self._config.get("appearance", "shape", default="pill"))
        for sh in ("pill", "notch", "rounded-rect"):
            act = shape_menu.addAction(sh.replace("-", " ").title())
            act.setCheckable(True)
            act.setChecked(sh == cur_shape)
            act.triggered.connect(lambda _=False, s=sh: self._config.set_value(s, "appearance", "shape"))

        edge_hide_act = menu.addAction("Hide Line Completely When Idle")
        edge_hide_act.setCheckable(True)
        edge_hide_act.setChecked(bool(self._config.get("edge_line", "hide_when_idle", default=False)))
        edge_hide_act.triggered.connect(
            lambda checked: self._config.set_value(checked, "edge_line", "hide_when_idle")
        )

        mascot_act = menu.addAction("Show Buddy Character")
        mascot_act.setCheckable(True)
        mascot_act.setChecked(
            bool(self._config.get("module_settings", "mascot", "enabled", default=False))
        )
        mascot_act.triggered.connect(
            lambda checked: self._config.set_value(checked, "module_settings", "mascot", "enabled")
        )

        theme_menu = menu.addMenu("Theme")
        active_theme = self._config.get("general", "theme", default="default")
        for tname in self._theme.available_themes():
            act = theme_menu.addAction(tname)
            act.setCheckable(True)
            act.setChecked(tname == active_theme)
            act.triggered.connect(lambda _=False, tn=tname: self._set_theme(tn))

        menu.addSeparator()
        pause_act = menu.addAction("Show Island" if self._paused else "Hide Island")
        pause_act.triggered.connect(lambda: self.set_paused(not self._paused))

        settings_act = menu.addAction("Settings...")
        settings_act.triggered.connect(self.settings_requested.emit)

        menu.addSeparator()
        quit_act = menu.addAction("Quit Edge Island")
        quit_act.triggered.connect(self.quit_requested.emit)

        menu.exec(event.globalPos())
        self._menu_open = False
        if self._is_cursor_interacting():
            self._watch_for_exit()
        elif not self._edge_tucked:
            self._collapse_after_leave()

    def changeEvent(self, event: QEvent) -> None:
        if (
            event.type() == QEvent.Type.ActivationChange
            and not self.isActiveWindow()
            and self._state == IslandState.EXPANDED
        ):
            self._collapse_after_leave()
        super().changeEvent(event)

    def _schedule_hover_expand(self) -> None:
        if not self._config.get("behavior", "hover_expand", default=True):
            return
        if self._state == IslandState.EXPANDED or self._hover_timer.isActive():
            return
        delay = int(self._config.get("behavior", "hover_delay_ms", default=160))
        self._hover_timer.start(delay)

    def _on_hover_timeout(self) -> None:
        if self._auto_hidden or self._paused or self._manually_hidden or self._edge_tucked:
            return
        gpos = self.cursor().pos()
        local = self.mapFromGlobal(gpos)
        if self._over_panel(local):
            self._expand_current_activity()

    def _collapse_after_leave(self) -> None:
        if self._menu_open or self._edge_tucked or self._collapse_timer.isActive():
            return
        self._edge_exit_timer.stop()
        delay = int(self._config.get(
            "edge_line", "collapse_delay_ms", default=DEFAULT_CONFIG["edge_line"]["collapse_delay_ms"]
        ))
        self._collapse_timer.start(delay)

    def _on_collapse_timeout(self) -> None:
        if self._menu_open or self._edge_tucked or self._state == IslandState.HIDDEN:
            return
        if self._is_cursor_interacting():
            self._watch_for_exit()
            return
        # A quick note can be typed with the pointer outside the panel. FocusOut
        # resumes exit detection, so there's no need to poll while typing.
        editor = QApplication.focusWidget()
        if (
            isinstance(editor, (QLineEdit, QPlainTextEdit, QTextEdit))
            and self.isAncestorOf(editor)
            and not editor.isReadOnly()
        ):
            return
        self._collapse_panel()

    def _collapse_panel(self) -> None:
        self._collapse_timer.stop()
        self._drag_start_x = None
        if self._accepts_input:
            self._accepts_input = False
            apply_tool_window_style(int(self.winId()), no_activate=True)
        if self._activities.current:
            self.set_state(IslandState.COMPACT)
        else:
            self._tuck_to_edge()
