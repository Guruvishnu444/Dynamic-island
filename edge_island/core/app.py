"""Application coordinator assembling core services, modules, shell, and tray."""

from __future__ import annotations

import sys
from typing import Any, Optional

from PySide6.QtCore import QObject, QTimer
from PySide6.QtWidgets import QApplication

from edge_island.core.activity_manager import ActivityManager
from edge_island.core.config import ConfigManager
from edge_island.core.event_bus import EventBus
from edge_island.core.hotkeys import HotkeyManager
from edge_island.core.island_window import IslandWindow
from edge_island.core.logger import get_logger, setup_logging
from edge_island.core.module_base import ModuleContext
from edge_island.core.module_loader import ModuleLoader
from edge_island.core.theme import ThemeManager
from edge_island.core.tray import TrayManager
from edge_island.core.winutil import (
    QUNS_BUSY,
    QUNS_PRESENTATION_MODE,
    QUNS_RUNNING_D3D_FULL_SCREEN,
    SingleInstanceLock,
    enable_per_monitor_dpi,
    get_app_dir,
    get_foreground_process_name,
    query_user_notification_state,
)

log = get_logger("app")


class EdgeIslandApp(QObject):
    """Top-level lifecycle controller for Edge Island."""

    def __init__(self) -> None:
        super().__init__()
        self.app_dir = get_app_dir()
        setup_logging(self.app_dir / "logs")

        self._lock = SingleInstanceLock()
        self._tray: Optional[TrayManager] = None
        self._window: Optional[IslandWindow] = None
        self._loader: Optional[ModuleLoader] = None
        self._hotkeys: Optional[HotkeyManager] = None
        self._paused: bool = False
        self._settings_window: Any = None
        self._autohide_timer = QTimer(self)
        self._autohide_timer.setInterval(1500)
        self._autohide_timer.timeout.connect(self._check_fullscreen_autohide)

    def run(self) -> int:
        if not self._lock.acquire():
            log.info("Another Edge Island instance is already running; exiting.")
            return 0

        enable_per_monitor_dpi()
        qt_app = QApplication.instance() or QApplication(sys.argv)
        qt_app.setQuitOnLastWindowClosed(False)
        qt_app.setApplicationName("Edge Island")

        self.bus = EventBus(self)
        self.config = ConfigManager(self.app_dir / "config.json", self.bus, self)
        self.theme = ThemeManager(
            self.app_dir / "themes",
            self.bus,
            initial_theme=str(self.config.get("general", "theme", default="default")),
            parent=self,
        )
        self.activity_manager = ActivityManager(self.bus, self)

        self._window = IslandWindow(
            self.config,
            self.theme,
            self.bus,
            self.activity_manager,
        )
        self._window.settings_requested.connect(self.open_settings)
        self._window.quit_requested.connect(self.quit)
        self._window.pause_toggled.connect(self._on_pause_toggled)

        self._tray = TrayManager(
            on_toggle_show=self._window.toggle_visible,
            on_settings=self.open_settings,
            on_toggle_pause=self._toggle_pause,
            on_quit=self.quit,
            app_dir=self.app_dir,
            parent=self,
        )

        self._loader = ModuleLoader(self.app_dir / "modules")
        self._loader.discover()
        self._ctx = ModuleContext(
            app_dir=self.app_dir,
            config=self.config,
            theme=self.theme,
            event_bus=self.bus,
            activity_manager=self.activity_manager,
            island_window=self._window,
        )
        ordered = self._loader.sync_with_config(self._ctx)
        self._window.set_modules(ordered)
        self._hotkeys = HotkeyManager(self.config, self.bus, self)

        self.bus.subscribe("config_reloaded", self._on_config_reloaded)
        self.bus.subscribe("config_safe_mode", self._on_safe_mode)
        self.bus.subscribe("island_toggle_visible", lambda _e, _d: self._window.toggle_visible() if self._window else None)

        if self.config.safe_mode and self.config.get("general", "safe_mode_notify", default=True):
            self._on_safe_mode("config_safe_mode", self.config.safe_mode_reason)

        self._window.show()
        self._sync_autohide_timer()
        log.info("Edge Island started (modules=%d)", len(ordered))

        qt_app.aboutToQuit.connect(self._cleanup)
        return qt_app.exec()

    def open_settings(self) -> None:
        """Open Settings UI (implemented in Phase 5; shows notice until then)."""
        try:
            from edge_island.ui.settings_window import SettingsWindow
        except ImportError:
            if self._tray:
                self._tray.notify(
                    "Edge Island",
                    "Settings UI coming in Phase 5. Edit config.json directly for live reload!",
                )
            return

        if self._settings_window is None:
            self._settings_window = SettingsWindow(
                self.config,
                self.theme,
                self.bus,
                self._loader,
            )
        self._settings_window.show()
        self._settings_window.raise_()
        self._settings_window.activateWindow()

    def _toggle_pause(self) -> None:
        if self._window:
            self._window.set_paused(not self._paused)

    def _on_pause_toggled(self, paused: bool) -> None:
        self._paused = paused
        if self._tray:
            self._tray.set_paused(paused)
        self._sync_autohide_timer()

    def _on_config_reloaded(self, _event: str, _data: Any) -> None:
        if self._loader and self._window:
            ordered = self._loader.sync_with_config(self._ctx)
            self._window.set_modules(ordered)
            if not self.config.safe_mode:
                self._window.set_safe_mode_notice("")
        self._sync_autohide_timer()

    def _sync_autohide_timer(self) -> None:
        enabled = bool(self.config.get("behavior", "auto_hide_fullscreen", default=True))
        if enabled and not self._paused:
            if not self._autohide_timer.isActive():
                self._autohide_timer.start()
        else:
            self._autohide_timer.stop()
            if self._window:
                self._window.set_auto_hidden(False)

    def _check_fullscreen_autohide(self) -> None:
        if not self._window or self._paused:
            return
        if self._window.isActiveWindow():
            self._window.set_auto_hidden(False)
            return

        proc = get_foreground_process_name()
        rules = self.config.get("behavior", "auto_hide_rules", default={})
        if isinstance(rules, dict) and rules and proc:
            lowered = {str(k).lower(): str(v).lower() for k, v in rules.items()}
            if proc in lowered:
                rule = lowered[proc]
                self._window.set_auto_hidden(rule in ("hide", "minimal"))
                return

        if not proc:
            self._window.set_auto_hidden(False)
            return

        quns = query_user_notification_state()
        is_full = quns in (QUNS_BUSY, QUNS_RUNNING_D3D_FULL_SCREEN, QUNS_PRESENTATION_MODE)
        self._window.set_auto_hidden(is_full)

    def _on_safe_mode(self, _event: str, reason: Any) -> None:
        msg = str(reason or "Invalid config.json")
        if self._window:
            self._window.set_safe_mode_notice(msg)
        if self._tray:
            self._tray.notify("Edge Island Safe Mode", f"config.json invalid; using defaults.\n{msg}")

    def quit(self) -> None:
        self._cleanup()
        qt_app = QApplication.instance()
        if qt_app:
            qt_app.quit()

    def _cleanup(self) -> None:
        self._autohide_timer.stop()
        if self._hotkeys:
            self._hotkeys.stop()
        if self._loader:
            self._loader.stop_all()
        if self._tray:
            self._tray.hide()
        self._lock.release()
