from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPushButton

from edge_island.core.event_bus import EventBus
from edge_island.core.theme import ThemeManager
from edge_island.modules.clipboard import ClipEntry, ClipboardModule
from edge_island.modules.file_tray import FileTrayModule
from edge_island.tests.qt_helpers import _qt_app
from edge_island.ui.widgets.scroll import RowLabel


def test_long_entries_keep_all_list_actions_visible(tmp_path: Path) -> None:
    app = _qt_app()
    theme = ThemeManager(Path(__file__).resolve().parents[1] / "themes", EventBus(), initial_theme="prism")
    clipboard, tray = ClipboardModule(), FileTrayModule()
    clipboard._entries = [ClipEntry("sample", "text", "<b>Example</b> " + "sample " * 40)]
    tray._paths = [str(tmp_path / ("example" * 12 + ".txt"))]
    for module in (clipboard, tray):
        panel = module.expanded_view()
        panel.setStyleSheet(theme.build_widget_stylesheet(module.id))
        panel.resize(428, 146)
        panel.show()
        app.processEvents()
        view = module._list
        row = view.itemWidget(view.item(0))
        label = row.findChild(RowLabel)
        assert label.textFormat() == Qt.TextFormat.PlainText
        assert label.text() != label.accessibleName()
        for action in row.findChildren(QPushButton):
            assert row.rect().contains(action.geometry())
            assert not action.geometry().intersects(label.geometry())
        panel.close()


def test_clipboard_history_cannot_delete_paths_outside_its_image_folder(tmp_path: Path) -> None:
    module = ClipboardModule()
    module._img_dir = tmp_path / "clipboard_images"
    module._img_dir.mkdir()
    external = tmp_path / "keep.txt"
    external.write_text("preserve", encoding="utf-8")
    module._delete_image(str(external))
    assert external.read_text(encoding="utf-8") == "preserve"
