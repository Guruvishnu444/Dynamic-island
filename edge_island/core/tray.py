"""System tray icon and menu for Edge Island."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from edge_island.core.logger import get_logger
from edge_island.core.theme import THEME_COLORS, qcolor_from_hex

log = get_logger("tray")


def _create_tray_icon() -> QIcon:
    """Render a crisp 32x32 Dynamic Island pill icon procedurally."""
    pix = QPixmap(32, 32)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setBrush(qcolor_from_hex(THEME_COLORS["background"]))
    p.setPen(qcolor_from_hex(THEME_COLORS["divider"]))
    p.drawRoundedRect(2, 9, 28, 14, 7, 7)
    p.setBrush(qcolor_from_hex(THEME_COLORS["text_secondary"]))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(7, 13, 6, 6)
    p.setBrush(qcolor_from_hex(THEME_COLORS["text_primary"]))
    p.drawRoundedRect(16, 14, 9, 4, 2, 2)
    p.end()
    return QIcon(pix)


class TrayManager(QObject):
    """Manages QSystemTrayIcon and its context menu."""

    def __init__(
        self,
        on_toggle_show: Callable[[], None],
        on_settings: Callable[[], None],
        on_toggle_pause: Callable[[], None],
        on_quit: Callable[[], None],
        app_dir: Path,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._tray = QSystemTrayIcon(_create_tray_icon(), self)
        self._tray.setToolTip("Edge Island")

        menu = QMenu()
        self._show_act = menu.addAction("Show / Hide Island")
        self._show_act.triggered.connect(on_toggle_show)

        self._settings_act = menu.addAction("Settings...")
        self._settings_act.triggered.connect(on_settings)

        self._pause_act = menu.addAction("Pause")
        self._pause_act.setCheckable(True)
        self._pause_act.triggered.connect(on_toggle_pause)

        menu.addSeparator()
        open_cfg = menu.addAction("Open Config Folder")
        open_cfg.triggered.connect(lambda: self._open_folder(app_dir))

        menu.addSeparator()
        quit_act = menu.addAction("Quit")
        quit_act.triggered.connect(on_quit)

        self._tray.setContextMenu(menu)
        self._tray.activated.connect(
            lambda reason: on_toggle_show()
            if reason == QSystemTrayIcon.ActivationReason.Trigger
            else None
        )
        self._tray.show()

    def set_paused(self, paused: bool) -> None:
        self._pause_act.setChecked(paused)

    def notify(self, title: str, message: str) -> None:
        if QSystemTrayIcon.supportsMessages():
            self._tray.showMessage(title, message, QSystemTrayIcon.MessageIcon.Information, 4000)

    def hide(self) -> None:
        self._tray.hide()

    @staticmethod
    def _open_folder(path: Path) -> None:
        import os

        try:
            os.startfile(str(path))
        except Exception:
            log.warning("Could not open configured data folder")
