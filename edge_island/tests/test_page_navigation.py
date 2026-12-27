from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget

from edge_island.core.activity_manager import ActivityManager
from edge_island.core.config import ConfigManager
from edge_island.core.event_bus import EventBus
from edge_island.core.island_window import IslandState, IslandWindow
from edge_island.core.module_base import ModuleContext
from edge_island.core.page_widgets import PaginationDotsBar, _SlideOverlay
from edge_island.core.theme import ThemeManager
from edge_island.modules.calendar import CalendarModule
from edge_island.modules.timer import TimerModule
from edge_island.tests.qt_helpers import _qt_app


def test_page_dots_are_centered_round_and_clickable() -> None:
    app = _qt_app()
    host = QWidget()
    bar = PaginationDotsBar(host)
    bar.resize(424, 24)
    labels = [f"Page {i + 1}" for i in range(7)]
    colors = [QColor("#ff915c"), QColor("#ffcf67")] * 4
    bar.set_labels(labels)
    bar.set_colors(QColor("white"), QColor("gray"), colors[:7])
    bar.set_pages(7, 3)
    clicks = []
    bar.page_clicked.connect(clicks.append)
    try:
        host.show()
        app.processEvents()
        cells = bar._dot_rects()
        assert cells[3].center().x() == bar.width() / 2
        assert all(c.width() == c.height() == 24 for c in cells)
        # Even the largest mark must stay well inside its invisible hit area.
        image = bar.grab().toImage()
        # Qt reports widget positions in logical pixels, QImage samples device pixels.
        scale = image.devicePixelRatio()
        center = cells[3].center()
        assert image.pixelColor((center * scale).toPoint()) == colors[3]
        for offset in (QPoint(8, 0), QPoint(0, 8)):
            pixel = ((center + offset) * scale).toPoint()
            assert image.pixelColor(pixel) == image.pixelColor(1, 1)
        for index, cell in enumerate(cells):
            QTest.mouseClick(bar, Qt.MouseButton.LeftButton, pos=cell.center().toPoint() + QPoint(9, 0))
            assert clicks[-1] == index
        bar.set_position(6.5)
        assert bar._dot_rects() == cells
        bar.resize(120, 18)
        assert bar._dot_rects()[0].left() >= 0
        assert bar._dot_rects()[-1].right() <= bar.width()
        bar.set_pages(1, 0)
        assert bar.isHidden()
    finally:
        host.close()


def test_island_navigation_and_compact_timer_with_reduced_motion(tmp_path: Path) -> None:
    app = _qt_app()
    bus = EventBus()
    config = ConfigManager(tmp_path / "config.json", bus)
    config.data["animation"]["reduce_motion"] = "on"
    config.data["behavior"]["remember_last_page"] = False
    theme = ThemeManager(tmp_path / "themes", bus)
    activities = ActivityManager(bus)
    window = IslandWindow(config, theme, bus, activities)
    context = ModuleContext(tmp_path, config, theme, bus, activities, window, tmp_path)
    timer, calendar = TimerModule(), CalendarModule()
    timer.start(context)
    calendar.ctx = context
    try:
        window.set_modules([timer, calendar])
        window.show()
        app.processEvents()
        blade = window.size()
        assert blade == window._edge_trigger_rect().size()
        window.pop_open()
        app.processEvents()
        expanded = window.size()
        assert window._pill_rect.height() == 220
        assert window._page_hosts[0].verticalScrollBar().maximum() == 0
        QTest.keyClick(window, Qt.Key.Key_Tab, Qt.KeyboardModifier.ControlModifier)
        app.processEvents()
        assert window._page_stack.currentIndex() == 1
        assert window._page_hosts[1].verticalScrollBar().maximum() == 0
        assert window.size() == expanded
        assert not window._page_stack._overlay.isVisible()
        bar = window._dots_bar
        assert len(bar._dot_rects()) == 2 and bar.height() == 24
        QTest.mouseClick(bar, Qt.MouseButton.LeftButton, pos=bar._dot_rects()[0].center().toPoint())
        app.processEvents()
        assert window._page_stack.currentIndex() == 0
        assert bar._position == 0
        QTest.keyClick(bar, Qt.Key.Key_Right)
        assert window._page_stack.currentIndex() == 1
        QTest.keyClick(bar, Qt.Key.Key_Home)
        assert window._page_stack.currentIndex() == 0
        QTest.keyClick(window, Qt.Key.Key_Escape)
        assert window.size() == blade
        assert not window._animator.is_running
        timer._start_preset(1)
        assert window.state == IslandState.COMPACT
        QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=window.rect().center())
        assert window.state == IslandState.EXPANDED
        assert window._page_stack.currentIndex() == 0
        assert window._page_stack.currentWidget().isVisible()
    finally:
        timer.stop()
        window.close()
        activities.stop()


def test_page_slide_enters_from_top_or_bottom_not_sides() -> None:
    app = _qt_app()
    host = QWidget()
    host.resize(120, 80)
    overlay = _SlideOverlay(host)
    old_page = QPixmap(120, 80)
    old_page.fill(QColor("#FF0000"))
    new_page = QPixmap(120, 80)
    new_page.fill(QColor("#0000FF"))

    overlay.start(old_page, new_page, direction=1)
    overlay.set_mode("slide")
    overlay.set_progress(0.5)
    host.show()
    app.processEvents()
    forward = overlay.grab().toImage()
    assert forward.pixelColor(60, 10).red() > 200
    assert forward.pixelColor(60, 70).blue() > 200

    overlay.start(old_page, new_page, direction=-1)
    overlay.set_mode("slide")
    overlay.set_progress(0.5)
    app.processEvents()
    reverse = overlay.grab().toImage()
    assert reverse.pixelColor(60, 10).blue() > 200
    assert reverse.pixelColor(60, 70).red() > 200
    host.close()
