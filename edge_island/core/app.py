"""Application coordinator assembling core services, modules, shell, and tray."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
from typing import Any, Optional

from PySide6.QtCore import QObject, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication

from edge_island.core.activity_manager import ActivityManager
from edge_island.core.config import ConfigManager
from edge_island.core.event_bus import EventBus
from edge_island.core.hotkeys import HotkeyManager
from edge_island.core.island_window import IslandWindow
from edge_island.core.logger import get_logger, setup_logging
from edge_island.core.module_base import ModuleContext
from edge_island.core.module_loader import ModuleLoader
from edge_island.core.persistence import atomic_write_text
from edge_island.core.theme import ThemeManager
from edge_island.core.tray import TrayManager
from edge_island.core.updates import UpdateService, installed, launch_pending
from edge_island.core.winutil import (
    QUNS_BUSY,
    QUNS_PRESENTATION_MODE,
    QUNS_RUNNING_D3D_FULL_SCREEN,
    SingleInstanceLock,
    VK_CAPITAL,
    VK_NUMLOCK,
    check_privacy_sensors,
    get_app_dir,
    get_data_dir,
    get_foreground_process_name,
    is_toggle_key_on,
    query_dnd_state,
    query_user_notification_state,
    send_ipc_pop_out,
)

log = get_logger("app")


LEGACY_PRISM = {
    "name": "Prism",
    "background": "#090A11",
    "background_alt": "#131520",
    "surface": "#202332",
    "border": "#36394D",
    "text_primary": "#F8F9FF",
    "text_secondary": "#B5B9CE",
    "accent": "#BEA5FF",
    "danger": "#FF8291",
    "opacity": 0.97,
    "font_size_sm": 12
}


class EdgeIslandApp(QObject):
    """Top-level lifecycle controller for Edge Island."""

    def __init__(
        self,
        qt_app: QApplication,
        app_dir: Path | None = None,
        data_dir: Path | None = None,
    ) -> None:
        if QApplication.instance() is None:
            raise RuntimeError("Create QApplication before EdgeIslandApp")
        super().__init__(qt_app)
        self.qt_app = qt_app
        self.app_dir = app_dir if app_dir is not None else get_app_dir()
        self.data_dir = data_dir if data_dir is not None else get_data_dir()
        self.config_path = self.data_dir / "config.json"
        self.themes_dir = self.data_dir / "themes"

        self._lock = SingleInstanceLock()
        self._ipc_name = "EdgeIsland_IPC_v1"
        self._ipc_server: Optional[QLocalServer] = None
        self._ipc_buffers: dict[QLocalSocket, bytearray] = {}
        self._tray: Optional[TrayManager] = None
        self._updates: UpdateService | None = None
        self._window: Optional[IslandWindow] = None
        self._loader: Optional[ModuleLoader] = None
        self._hotkeys: Optional[HotkeyManager] = None
        self._paused: bool = False
        self._settings_window: Any = None
        self._last_dnd: Optional[bool] = None
        self._dnd_supported = True
        self._last_privacy: Optional[tuple[bool, bool]] = None
        self._last_caps: Optional[bool] = None
        self._last_num: Optional[bool] = None

        self._autohide_timer = QTimer(self)
        self._autohide_timer.setInterval(1500)
        self._autohide_timer.timeout.connect(self._check_window_visibility)

        self._privacy_timer = QTimer(self)
        self._privacy_timer.setInterval(3000)
        self._privacy_timer.timeout.connect(self._poll_privacy_dots)

        self._lock_keys_timer = QTimer(self)
        self._lock_keys_timer.setInterval(200)
        self._lock_keys_timer.timeout.connect(self._poll_lock_keys)

        self._dnd_timer = QTimer(self)
        self._dnd_timer.setInterval(3000)
        self._dnd_timer.timeout.connect(self._poll_dnd_state)
        self._cleanup_done = False
        qt_app.aboutToQuit.connect(self._cleanup)

    def run(self) -> int:
        qt_app = self.qt_app

        if not self._lock.acquire():
            send_ipc_pop_out(self._ipc_name)
            log.info("Another Edge Island instance is already running; signaled pop-out and exiting.")
            return 0

        setup_logging(self.data_dir / "logs")
        self._prepare_user_state()

        qt_app.setQuitOnLastWindowClosed(False)
        qt_app.setApplicationName("Edge Island")
        icon = self.app_dir / "EdgeIsland.ico"
        if not icon.is_file():
            icon = self.app_dir / "packaging" / "EdgeIsland.ico"
        if icon.is_file():
            qt_app.setWindowIcon(QIcon(str(icon)))
        self._start_ipc_server()

        self.bus = EventBus(self)
        self.config = ConfigManager(self.config_path, self.bus, self)
        update_folder = self.data_dir / "updates"
        auto_update = self.config.get("general", "automatic_updates", default=True) and not self.config.safe_mode
        if installed() and auto_update and launch_pending(update_folder):
            return 0
        self.theme = ThemeManager(
            self.themes_dir,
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
            app_dir=self.data_dir,
            parent=self,
        )
        if installed():
            self._updates = UpdateService(update_folder, self._tray, self.quit, self)
            self._updates.configure(auto_update)

        self._loader = ModuleLoader(self.app_dir / "modules")
        self._loader.discover()
        self._ctx = ModuleContext(
            app_dir=self.app_dir,
            config=self.config,
            theme=self.theme,
            event_bus=self.bus,
            activity_manager=self.activity_manager,
            island_window=self._window,
            data_dir=self.data_dir,
        )
        ordered = self._loader.sync_with_config(self._ctx)
        self._window.set_modules(ordered)
        self._hotkeys = HotkeyManager(self.config, self.bus, self)

        self.bus.subscribe("config_reloaded", self._on_config_reloaded)
        self.bus.subscribe("config_safe_mode", self._on_safe_mode)
        self.bus.subscribe("island_toggle_visible", lambda _e, _d: self._window.toggle_visible() if self._window else None)
        self.bus.subscribe("island_hide_show_hotkey", lambda _e, _d: self._toggle_pause())
        self.bus.subscribe("tray_notify", self._on_tray_notify)

        if self.config.safe_mode and self.config.get("general", "safe_mode_notify", default=True):
            self._on_safe_mode("config_safe_mode", self.config.safe_mode_reason)

        self._window.show()
        self._sync_autohide_timer()
        self._sync_indicator_timers()
        self._sync_dnd_timer()
        log.info("Edge Island started (modules=%d)", len(ordered))

        return qt_app.exec()

    def _prepare_user_state(self) -> None:
        """Migrate legacy settings once and seed mutable user themes after locking."""
        legacy_config = self.app_dir / "config.json"
        if not self.config_path.exists() and legacy_config.exists():
            try:
                if legacy_config.stat().st_size > 1_000_000:
                    raise ValueError("legacy config exceeds the size limit")
                atomic_write_text(self.config_path, legacy_config.read_text(encoding="utf-8"))
            except OSError:
                log.warning("Could not migrate the existing config file")
            except ValueError:
                log.warning("Skipped oversized legacy config file")
        user_default_theme = self.themes_dir / "default.json"
        bundled_default_theme = self.app_dir / "themes" / "default.json"
        prism = self.app_dir / "themes" / "prism.json"
        if user_default_theme.exists() and prism.is_file() and not (self.themes_dir / prism.name).exists():
            try:
                shutil.copy2(prism, self.themes_dir / prism.name)
            except OSError:
                log.warning("Could not install the Prism theme")
        user_prism = self.themes_dir / prism.name
        if user_prism.is_file() and prism.is_file():
            # Only replace the exact palette shipped in 1.0.1. Keep user edits.
            try:
                saved = json.loads(user_prism.read_text(encoding="utf-8"))
                if saved == LEGACY_PRISM:
                    atomic_write_text(user_prism, prism.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                log.warning("Could not refresh the built-in Prism palette")
        if not user_default_theme.exists():
            try:
                shutil.copytree(self.app_dir / "themes", self.themes_dir, dirs_exist_ok=True)
            except OSError:
                log.warning("Could not seed user themes; bundled defaults will be used")
        elif bundled_default_theme.exists():
            try:
                if user_default_theme.stat().st_size <= 256_000:
                    current_theme = json.loads(user_default_theme.read_text(encoding="utf-8"))
                    if current_theme == {"name": "Obsidian & Liquid Mercury"} or current_theme.get("name") in {
                        "Velvet Noir & Champagne Gold",
                        "Edge Aurora",
                    }:
                        atomic_write_text(
                            user_default_theme,
                            bundled_default_theme.read_text(encoding="utf-8"),
                        )
                        log.info("Updated the unchanged built-in default theme")
            except (OSError, ValueError, UnicodeError):
                log.warning("Could not check the saved default theme for an update")

    def _start_ipc_server(self) -> None:
        try:
            QLocalServer.removeServer(self._ipc_name)
            srv = QLocalServer(self)
            srv.newConnection.connect(self._on_ipc_connection)
            if srv.listen(self._ipc_name):
                self._ipc_server = srv
            else:
                log.debug("QLocalServer failed to listen on %s", self._ipc_name)
        except Exception:
            log.debug("Failed starting IPC server", exc_info=True)

    def _on_ipc_connection(self) -> None:
        if self._ipc_server is None:
            return
        while self._ipc_server.hasPendingConnections():
            sock = self._ipc_server.nextPendingConnection()
            if sock is None:
                continue

            self._ipc_buffers[sock] = bytearray()
            sock.readyRead.connect(lambda s=sock: self._read_ipc_socket(s))
            sock.disconnected.connect(lambda s=sock: self._drop_ipc_socket(s))
            sock.errorOccurred.connect(lambda _err, s=sock: self._drop_ipc_socket(s))

    def _read_ipc_socket(self, sock: QLocalSocket) -> None:
        buffer = self._ipc_buffers.get(sock)
        if buffer is None:
            return
        buffer.extend(bytes(sock.readAll()))
        if len(buffer) > 64:
            self._drop_ipc_socket(sock)
            return
        if b"\n" not in buffer:
            return
        command = bytes(buffer).split(b"\n", 1)[0]
        if command == b"POP_OUT":
            self._pop_out_from_ipc()
        self._drop_ipc_socket(sock)

    def _drop_ipc_socket(self, sock: QLocalSocket) -> None:
        if self._ipc_buffers.pop(sock, None) is not None:
            sock.disconnectFromServer()
            sock.deleteLater()

    def _pop_out_from_ipc(self) -> None:
        if not self._window:
            return
        self._window.pop_open(pin=True)
        log.info("Popped open island via second-instance IPC")

    def open_settings(self) -> None:
        """Open the Settings window."""
        try:
            from edge_island.ui.settings_window import SettingsWindow
        except Exception:
            log.exception("Failed to import SettingsWindow")
            if self._tray:
                self._tray.notify(
                    "Edge Island",
                    "Could not open Settings window. Check logs for details.",
                )
            return

        if self._settings_window is None:
            self._settings_window = SettingsWindow(
                self.config,
                self.theme,
                self.bus,
                self._loader,
                hotkeys=self._hotkeys,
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
        self._sync_indicator_timers()
        self._sync_dnd_timer()

    def _on_config_reloaded(self, _event: str, _data: Any) -> None:
        if self._updates:
            self._updates.configure(self.config.get("general", "automatic_updates", default=True) and not self.config.safe_mode)
        if self._loader and self._window:
            ordered = self._loader.sync_with_config(self._ctx)
            self._window.set_modules(ordered)
            if not self.config.safe_mode:
                self._window.set_safe_mode_notice("")
        self._sync_autohide_timer()
        self._sync_indicator_timers()
        self._sync_dnd_timer()

    def _sync_indicator_timers(self) -> None:
        if self._paused:
            self._privacy_timer.stop()
            self._lock_keys_timer.stop()
            self._dnd_timer.stop()
            if self._window:
                self._window.set_privacy_indicators(False, False)
            self._last_privacy = None
            return

        if bool(self.config.get("indicators", "privacy_dots", default=True)):
            if not self._privacy_timer.isActive():
                self._poll_privacy_dots()
                self._privacy_timer.start()
        else:
            self._privacy_timer.stop()
            if self._window:
                self._window.set_privacy_indicators(False, False)
            self._last_privacy = None

        if bool(self.config.get("indicators", "lock_keys_pill", default=False)):
            if not self._lock_keys_timer.isActive():
                self._last_caps = is_toggle_key_on(VK_CAPITAL)
                self._last_num = is_toggle_key_on(VK_NUMLOCK)
                self._lock_keys_timer.start()
        else:
            self._lock_keys_timer.stop()
            self._last_caps = None
            self._last_num = None

    def _sync_dnd_timer(self) -> None:
        enabled = bool(self.config.get("indicators", "dnd_pill", default=True))
        if enabled and not self._paused and self._dnd_supported:
            if not self._dnd_timer.isActive():
                self._poll_dnd_state()
                if self._dnd_supported:
                    self._dnd_timer.start()
        else:
            self._dnd_timer.stop()

    def _poll_dnd_state(self) -> None:
        if self._paused or not self.config.get("indicators", "dnd_pill", default=True):
            return
        state = query_dnd_state()
        if state is None:
            # Do not mislabel an unsupported/blocked query as DND being off.
            self._dnd_supported = False
            self._dnd_timer.stop()
            log.info("Windows Do Not Disturb status is unavailable in this app context")
            return
        if state == self._last_dnd:
            return
        previous = self._last_dnd
        self._last_dnd = state
        if previous is not None and self._window:
            from edge_island.core.activity_manager import Activity

            self.activity_manager.push(
                Activity(
                    id="dnd_state",
                    source="indicators",
                    priority=80,
                    title="Do Not Disturb ON" if state else "Do Not Disturb OFF",
                    duration_ms=2400,
                )
            )

    def _poll_privacy_dots(self) -> None:
        if self._paused or not self._window:
            return
        cam, mic = check_privacy_sensors()
        if (cam, mic) != self._last_privacy:
            self._last_privacy = (cam, mic)
            self._window.set_privacy_indicators(cam, mic)

    def _poll_lock_keys(self) -> None:
        if self._paused:
            return
        from edge_island.core.activity_manager import Activity

        caps = is_toggle_key_on(VK_CAPITAL)
        num = is_toggle_key_on(VK_NUMLOCK)
        if self._last_caps is not None and caps != self._last_caps:
            self.activity_manager.push(
                Activity(
                    id="lock_key_caps",
                    source="indicators",
                    priority=82,
                    title=f"Caps Lock {'ON' if caps else 'OFF'}",
                    duration_ms=1600,
                )
            )
        if self._last_num is not None and num != self._last_num:
            self.activity_manager.push(
                Activity(
                    id="lock_key_num",
                    source="indicators",
                    priority=82,
                    title=f"Num Lock {'ON' if num else 'OFF'}",
                    duration_ms=1600,
                )
            )
        self._last_caps = caps
        self._last_num = num

    def _sync_autohide_timer(self) -> None:
        enabled = bool(self.config.get("behavior", "auto_hide_fullscreen", default=True))
        visible_line = not self.config.get("edge_line", "hide_when_idle", default=False)
        if not self._paused and (enabled or visible_line):
            if not self._autohide_timer.isActive():
                self._autohide_timer.start()
        else:
            self._autohide_timer.stop()
        if self._window and (self._paused or not enabled):
            self._window.set_auto_hidden(False)

    def _check_window_visibility(self) -> None:
        if self._paused or not self._window:
            return
        if self.config.get("behavior", "auto_hide_fullscreen", default=True):
            self._check_fullscreen_autohide()
        self._window.ensure_edge_visible()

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
                self._window.set_auto_hidden(
                    rule in ("hide", "minimal"),
                    mode=rule if rule in ("hide", "minimal") else "hide",
                )
                return

        if not proc:
            self._window.set_auto_hidden(False)
            return

        quns = query_user_notification_state()
        # QUNS_BUSY means full-screen or Presentation Settings. The distinct
        # QUNS_QUIET_TIME value is a first-sign-in grace period, not Windows 11 DND.
        is_full = quns in (QUNS_BUSY, QUNS_RUNNING_D3D_FULL_SCREEN, QUNS_PRESENTATION_MODE)
        mode = str(self.config.get("behavior", "auto_hide_mode", default="hide"))
        self._window.set_auto_hidden(is_full, mode=mode)

    def _on_tray_notify(self, _event: str, payload: Any) -> None:
        if self._tray and isinstance(payload, (tuple, list)) and len(payload) >= 2:
            self._tray.notify(str(payload[0]), str(payload[1]))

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
        if self._cleanup_done:
            return
        self._cleanup_done = True
        if self._updates:
            self._updates.configure(False)
        self._autohide_timer.stop()
        self._privacy_timer.stop()
        self._lock_keys_timer.stop()
        self._dnd_timer.stop()
        for sock in list(self._ipc_buffers):
            self._drop_ipc_socket(sock)
        if self._ipc_server:
            try:
                self._ipc_server.close()
            except Exception:
                log.debug("IPC server cleanup failed", exc_info=True)
            self._ipc_server = None
        actions = (
            ("settings window", lambda: self._settings_window.close() if self._settings_window else None),
            ("hotkeys", lambda: self._hotkeys.stop() if self._hotkeys else None),
            ("modules", lambda: self._loader.stop_all() if self._loader else None),
            ("activity manager", lambda: self.activity_manager.stop() if hasattr(self, "activity_manager") else None),
            ("island window", lambda: self._window.close() if self._window else None),
            ("tray", lambda: self._tray.hide() if self._tray else None),
            ("instance lock", self._lock.release),
        )
        for label, action in actions:
            try:
                action()
            except Exception:
                log.exception("Failed cleaning up %s", label)
