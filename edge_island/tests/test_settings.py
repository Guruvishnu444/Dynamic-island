from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QLabel

from edge_island.core.config import ConfigManager
from edge_island.core.event_bus import EventBus
from edge_island.core.theme import ThemeManager
from edge_island.tests.qt_helpers import _qt_app
from edge_island.ui.settings_window import SettingsWindow


def test_settings_online_artwork_note_is_not_clipped(tmp_path: Path) -> None:
    app = _qt_app()
    bus = EventBus()
    config = ConfigManager(tmp_path / "config.json", bus)
    theme = ThemeManager(tmp_path / "themes", bus)
    window = SettingsWindow(config, theme, bus)
    window.resize(670, 700)
    window._tabs.setCurrentIndex(window._settings_tab_indexes["Media & Stats"])
    window.show()
    app.processEvents()

    note = next(
        label
        for label in window.findChildren(QLabel)
        if label.text().startswith("Online artwork is unavailable")
    )
    assert note.wordWrap()
    assert note.height() >= note.heightForWidth(note.width())

    window.close()


def test_settings_sidebar_and_preview_follow_selection(tmp_path: Path) -> None:
    app = _qt_app()
    bus = EventBus()
    window = SettingsWindow(ConfigManager(tmp_path / "config.json", bus), ThemeManager(tmp_path / "themes", bus), bus)
    try:
        window.show()
        for i in range(window._sections.count()):
            window._sections.setCurrentRow(i)
            app.processEvents()
            assert window._tabs.currentIndex() == i
            assert window._heading.text() == window._sections.item(i).text()
            assert window._preview.isVisible() == (window._heading.text() == "Appearance")
        assert window._sections.count() == 6
    finally:
        window.close()
