"""Regression coverage for lifecycle, privacy, IPC, and persistence audit fixes."""

from __future__ import annotations

import json
import sys
from pathlib import Path
import uuid

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QCursor, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget

from edge_island.core.activity_manager import ActivityManager
from edge_island.core.app import EdgeIslandApp
from edge_island.core.config import DEFAULT_CONFIG, ConfigManager
from edge_island.core.event_bus import EventBus
from edge_island.core.island_window import IslandState, IslandWindow, PaginationDotsBar, _SlideOverlay
from edge_island.core.module_base import ModuleContext
from edge_island.core.module_loader import ModuleLoader
from edge_island.core.theme import DEFAULT_THEME, ThemeManager
from edge_island.modules.calendar import CalendarModule
from edge_island.modules.clipboard import ClipEntry, ClipboardModule
from edge_island.modules.file_tray import FileTrayModule
from edge_island.modules.lyrics import parse_lrc, validate_lyrics_payload
from edge_island.modules.media import MediaModule, MediaSnapshot
from edge_island.modules.sticky_notes import StickyNotesModule
from edge_island.modules.timer import TimerModule
from edge_island.modules.weather import validate_weather_payload
from edge_island.ui.settings_window import SettingsWindow
from edge_island.ui.widgets.scroll import RowLabel


def _qt_app() -> QApplication:
    return QApplication.instance() or QApplication([])


class _ConfigStub:
    def __init__(self, values: dict[tuple[str, ...], object] | None = None) -> None:
        self.values = values or {}
        self.data: dict = {}

    def get(self, *keys: str, default=None):
        return self.values.get(tuple(keys), default)


class _WindowStub:
    def __init__(self) -> None:
        self.indicator_states: list[tuple[bool, bool]] = []

    def set_privacy_indicators(self, camera: bool, microphone: bool) -> None:
        self.indicator_states.append((camera, microphone))


def _controller(tmp_path: Path) -> EdgeIslandApp:
    return EdgeIslandApp(_qt_app(), app_dir=tmp_path / "app", data_dir=tmp_path / "data")


def test_controller_timers_belong_to_an_initialized_qt_app(tmp_path: Path) -> None:
    qt_app = _qt_app()
    controller = _controller(tmp_path)
    assert controller.qt_app is qt_app
    assert all(
        timer.thread() == qt_app.thread()
        for timer in (
            controller._autohide_timer,
            controller._privacy_timer,
            controller._lock_keys_timer,
            controller._dnd_timer,
        )
    )
    controller._cleanup()
    controller._cleanup()  # aboutToQuit and explicit shutdown may both call this.


def test_privacy_indicators_refresh_after_disable_and_pause(tmp_path: Path, monkeypatch) -> None:
    controller = _controller(tmp_path)
    controller.config = _ConfigStub({("indicators", "privacy_dots"): True})
    controller._window = _WindowStub()
    monkeypatch.setattr("edge_island.core.app.check_privacy_sensors", lambda: (True, False))

    controller._sync_indicator_timers()
    assert controller._window.indicator_states[-1] == (True, False)

    controller.config.values[("indicators", "privacy_dots")] = False
    controller._sync_indicator_timers()
    assert controller._last_privacy is None
    controller.config.values[("indicators", "privacy_dots")] = True
    controller._sync_indicator_timers()
    assert controller._window.indicator_states[-1] == (True, False)

    controller._paused = True
    controller._sync_indicator_timers()
    assert controller._last_privacy is None
    controller._paused = False
    controller._sync_indicator_timers()
    assert controller._window.indicator_states[-1] == (True, False)
    controller._cleanup()


def test_legacy_config_migrates_once_without_overwriting_user_state(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    (app_dir / "config.json").write_text('{"source": true}', encoding="utf-8")
    (app_dir / "themes").mkdir()
    (app_dir / "themes" / "default.json").write_text("{}", encoding="utf-8")
    data_dir = tmp_path / "data"
    controller = EdgeIslandApp(_qt_app(), app_dir=app_dir, data_dir=data_dir)

    controller._prepare_user_state()
    migrated = data_dir / "config.json"
    assert migrated.read_text(encoding="utf-8") == '{"source": true}'
    migrated.write_text('{"user": true}', encoding="utf-8")
    controller._prepare_user_state()
    assert migrated.read_text(encoding="utf-8") == '{"user": true}'
    assert (app_dir / "config.json").read_text(encoding="utf-8") == '{"source": true}'
    assert (data_dir / "themes" / "default.json").exists()
    controller._cleanup()


def test_dnd_polling_is_independent_of_fullscreen_timer(tmp_path: Path, monkeypatch) -> None:
    controller = _controller(tmp_path)
    controller.config = _ConfigStub({("indicators", "dnd_pill"): True})
    monkeypatch.setattr("edge_island.core.app.query_dnd_state", lambda: False)

    controller._sync_dnd_timer()
    assert controller._dnd_timer.isActive()
    assert not controller._autohide_timer.isActive()
    controller.config.values[("indicators", "dnd_pill")] = False
    controller._sync_dnd_timer()
    assert not controller._dnd_timer.isActive()
    controller._cleanup()


class _FakeSocket:
    def __init__(self, chunks: list[bytes]) -> None:
        self.chunks = chunks
        self.closed = False

    def readAll(self) -> bytes:
        return self.chunks.pop(0) if self.chunks else b""

    def disconnectFromServer(self) -> None:
        self.closed = True

    def deleteLater(self) -> None:
        pass


def test_ipc_parser_handles_partial_reads_and_exact_command(tmp_path: Path) -> None:
    controller = _controller(tmp_path)
    calls: list[bool] = []
    controller._pop_out_from_ipc = lambda: calls.append(True)

    partial = _FakeSocket([b"POP", b"_OUT\n"])
    controller._ipc_buffers[partial] = bytearray()
    controller._read_ipc_socket(partial)
    assert calls == []
    controller._read_ipc_socket(partial)
    assert calls == [True]
    assert partial.closed

    spoofed = _FakeSocket([b"XPOP_OUT\n"])
    controller._ipc_buffers[spoofed] = bytearray()
    controller._read_ipc_socket(spoofed)
    assert calls == [True]
    controller._cleanup()


def test_module_loader_imports_on_demand_and_rolls_back_failed_start(tmp_path: Path) -> None:
    modules_dir = tmp_path / "modules"
    modules_dir.mkdir()
    module_id = f"audit_{uuid.uuid4().hex}"
    module_path = modules_dir / f"{module_id}.py"
    module_path.write_text(
        "from edge_island.core.module_base import IslandModule\n"
        "stop_called = False\n"
        f"class Probe(IslandModule):\n    id = {module_id!r}\n"
        "    def start(self, ctx): raise RuntimeError('probe startup failed')\n"
        "    def stop(self):\n        global stop_called\n        stop_called = True\n",
        encoding="utf-8",
    )
    loader = ModuleLoader(modules_dir)
    loader.discover()
    import_name = f"edge_island.modules.{module_id}"
    assert module_id in loader.available_ids
    assert module_id not in loader.discovered
    assert import_name not in sys.modules

    config = _ConfigStub({
        ("modules", "enabled"): [module_id],
        ("modules", "order"): [module_id],
    })
    context = ModuleContext(
        app_dir=tmp_path,
        config=config,
        theme=None,
        event_bus=None,
        activity_manager=None,
    )
    loader.sync_with_config(context)
    assert module_id not in loader.instances
    assert sys.modules[import_name].stop_called is True
    loader.stop_all()
    sys.modules.pop(import_name, None)


def test_module_discovery_includes_bundled_pages_and_skips_artwork_helper() -> None:
    loader = ModuleLoader(Path(__file__).resolve().parents[1] / "modules")
    loader.discover()
    assert set(DEFAULT_CONFIG["modules"]["order"]) <= loader.available_ids
    assert "media_art" not in loader.available_ids
    assert not loader.discovered


def test_config_save_is_atomic_and_recovers_a_valid_backup(tmp_path: Path) -> None:
    _qt_app()
    path = tmp_path / "config.json"
    manager = ConfigManager(path, EventBus())
    manager.data["behavior"]["last_page_id"] = "media"
    manager.save()
    assert path.with_suffix(".json.bak").exists()

    path.write_text("{broken", encoding="utf-8")
    assert manager.load(initial=False) is True
    assert manager.safe_mode is False
    assert path.read_text(encoding="utf-8").startswith("{")
    assert list(tmp_path.glob("config.corrupt.*.json"))


def test_default_black_edge_and_custom_color_survive_settings_save(tmp_path: Path, monkeypatch) -> None:
    from edge_island.core import persistence

    _qt_app()
    path = tmp_path / "config.json"
    manager = ConfigManager(path, EventBus())
    assert manager.data["edge_line"]["color"] == "#000000"
    replace = persistence.os.replace
    locked = True

    def replace_after_lock(source, target):
        nonlocal locked
        if target == path and locked:
            locked = False
            error = PermissionError("Temporary file lock")
            error.winerror = 5
            raise error
        replace(source, target)

    monkeypatch.setattr(persistence.os, "replace", replace_after_lock)
    manager.data["edge_line"]["color"] = "auto"
    manager.save()
    assert not locked
    assert json.loads(path.read_text(encoding="utf-8"))["edge_line"]["color"] == "auto"


def test_theme_import_rejects_paths_and_stylesheet_injection(tmp_path: Path) -> None:
    _qt_app()
    manager = ThemeManager(tmp_path / "themes", EventBus())
    source = tmp_path / "valid.json"
    source.write_text(json.dumps(DEFAULT_THEME), encoding="utf-8")
    assert manager.import_theme(source, "clean_theme") == "clean_theme"

    try:
        manager.import_theme(source, "../outside")
    except ValueError:
        pass
    else:
        raise AssertionError("theme path traversal was accepted")

    malicious = dict(DEFAULT_THEME)
    malicious["font_family"] = "Arial; color: red;"
    source.write_text(json.dumps(malicious), encoding="utf-8")
    try:
        manager.import_theme(source, "bad_theme")
    except ValueError:
        pass
    else:
        raise AssertionError("unsafe stylesheet value was accepted")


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


def test_timer_uses_elapsed_monotonic_seconds(monkeypatch) -> None:
    _qt_app()
    module = TimerModule()
    module._running = True
    module._mode = "stopwatch"
    module._seconds = 10
    module._last_tick_mono = 100.0
    monkeypatch.setattr("edge_island.modules.timer.time.monotonic", lambda: 105.8)
    module._on_tick()
    assert module._seconds == 15

    module._mode = "timer"
    module._seconds = 10
    module._last_tick_mono = 200.0
    monkeypatch.setattr("edge_island.modules.timer.time.monotonic", lambda: 204.9)
    module._on_tick()
    assert module._seconds == 6
    module.stop()


def test_timer_resume_preserves_partial_seconds_and_reset_preserves_preset(monkeypatch) -> None:
    _qt_app()
    timer = TimerModule()
    timer.expanded_view()
    now = 100.0
    monkeypatch.setattr("edge_island.modules.timer.time.monotonic", lambda: now)
    try:
        timer._start_preset(15)
        now += 2.75
        timer._toggle_run()
        assert timer._seconds == 898
        assert timer._e_status.text() == "Paused"
        now += 10
        timer._toggle_run()
        assert timer._timer.interval() == 250
        now += 0.25
        timer._on_tick()
        assert timer._seconds == 897
        assert timer._progress.value() == 3
        timer._reset()
        assert timer._seconds == 900
        assert timer._e_start_btn.text() == "Start"
    finally:
        timer.stop()


def test_visible_edge_only_reveals_on_the_rounded_line(tmp_path: Path, monkeypatch) -> None:
    app = _qt_app()
    bus = EventBus()
    config = ConfigManager(tmp_path / "config.json", bus)
    config.data["animation"]["reduce_motion"] = "on"
    config.data["edge_line"].update(length=120, thickness=4, offset=17, reveal_delay_ms=60)
    activities = ActivityManager(bus)
    window = IslandWindow(config, ThemeManager(tmp_path / "themes", bus), bus, activities)
    try:
        window.show()
        for side in ("bottom", "left", "right", "top"):
            config.data["general"]["dock_side"] = side
            window._snap_tucked_hidden()
            app.processEvents()
            bar, _ = window._tucked_geometry(IslandState.IDLE)
            bounds = bar.toAlignedRect()
            assert window._edge_trigger_rect() == bounds
            center = bounds.center()
            assert window._on_edge_line(center)
            screen = window._target_screen().geometry()
            edge = {
                "top": QPoint(center.x(), screen.top()),
                "bottom": QPoint(center.x(), screen.bottom()),
                "left": QPoint(screen.left(), center.y()),
                "right": QPoint(screen.right(), center.y()),
            }[side]
            # A fast approach ends at the desktop boundary before the delay expires.
            window._update_edge_hover(center)
            window._update_edge_hover(edge)
            assert window._hovered and window._edge_reveal_timer.isActive()
            assert not window._on_edge_line(bounds.topLeft())
            for outside in (
                QPoint(center.x(), bounds.top() - 1), QPoint(center.x(), bounds.bottom() + 1),
                QPoint(bounds.left() - 1, center.y()), QPoint(bounds.right() + 1, center.y()),
            ):
                assert not window._on_edge_line(outside)

        center = window._edge_trigger_rect().center()
        nearby = center + QPoint(0, 6)
        window._update_edge_hover(nearby)
        assert not window._hovered and not window._edge_reveal_timer.isActive()
        window._update_edge_hover(center)
        assert window._hovered and window._edge_reveal_timer.isActive()
        window._update_edge_hover(nearby)
        assert not window._hovered and not window._edge_reveal_timer.isActive()

        window.set_privacy_indicators(True, True)
        dot = QPoint(int(bar.right()) + 8, center.y())
        assert window.geometry().contains(dot) and not window._on_edge_line(dot)
        monkeypatch.setattr(QCursor, "pos", lambda: nearby)
        window._on_edge_reveal_timeout()
        assert window._edge_tucked
        monkeypatch.setattr(QCursor, "pos", lambda: edge)
        window._on_edge_reveal_timeout()
        assert window.state == IslandState.EXPANDED
        window._check_edge_exit()
        assert window._edge_exit_timer.isActive()

        # Jump from the screen edge past the entire panel, with no Qt leave event.
        monkeypatch.setattr(QCursor, "pos", lambda: edge + QPoint(0, 350))
        window._check_edge_exit()
        assert not window._edge_exit_timer.isActive()
        assert window._collapse_timer.isActive()
        window._on_collapse_timeout()
        assert window._edge_tucked

        config.data["edge_line"]["hide_when_idle"] = True
        window._snap_tucked_hidden()
        assert window._on_edge_line(nearby)
    finally:
        window.close()
        activities.stop()


def test_island_has_flat_edges_and_no_shadow_margin(tmp_path: Path) -> None:
    app = _qt_app()
    bus = EventBus()
    config = ConfigManager(tmp_path / "config.json", bus)
    config.data["animation"]["reduce_motion"] = "on"
    activities = ActivityManager(bus)
    window = IslandWindow(config, ThemeManager(tmp_path / "themes", bus), bus, activities)
    try:
        assert window.windowFlags() & Qt.WindowType.NoDropShadowWindowHint
        for state in (IslandState.IDLE, IslandState.COMPACT, IslandState.EXPANDED):
            window.set_state(state)
            app.processEvents()
            assert window.rect() == window._pill_rect.toRect()
            image = window.grab().toImage()
            assert image.pixelColor(0, 0).alpha() == 0
            x = image.width() // 2
            edge = image.pixelColor(x, 0)
            assert edge.alpha() > 0
            assert edge == image.pixelColor(x, 3)
    finally:
        window.close()
        activities.stop()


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


def test_panel_exit_and_quick_return(tmp_path: Path, monkeypatch) -> None:
    app = _qt_app()
    bus = EventBus()
    config = ConfigManager(tmp_path / "config.json", bus)
    config.data["animation"]["reduce_motion"] = "on"
    activities = ActivityManager(bus)
    window = IslandWindow(config, ThemeManager(tmp_path / "themes", bus), bus, activities)
    try:
        window.set_state(IslandState.EXPANDED)
        app.processEvents()
        center = window._pill_rect.center().toPoint()
        outside = QPoint(center.x(), int(window._pill_rect.bottom()) + 1)
        assert not window.rect().contains(outside)
        assert not window._point_in_pill(window._pill_rect.topLeft().toPoint())
        window._update_panel_hover(center)
        window._update_panel_hover(outside)
        assert window._collapse_timer.isActive() and window._collapse_timer.interval() == 45
        window._update_panel_hover(center)
        assert not window._collapse_timer.isActive()

        # A child control holds Qt's underMouse flag and swallows the leave.
        monkeypatch.setattr(window, "underMouse", lambda: True)
        monkeypatch.setattr(QCursor, "pos", lambda: window.mapToGlobal(center))
        window._check_edge_exit()
        assert window._edge_exit_timer.isActive()
        monkeypatch.setattr(QCursor, "pos", lambda: window.mapToGlobal(outside))
        window._check_edge_exit()
        assert window._collapse_timer.isActive()
        window._on_collapse_timeout()
        assert window._edge_tucked
        assert not window._edge_exit_timer.isActive()
        window.pop_open()
        assert window.state == IslandState.EXPANDED
        window._update_panel_hover(outside)
        assert window._collapse_timer.isActive()
        window._on_collapse_timeout()
        assert window._edge_tucked
    finally:
        window.close()
        activities.stop()


def test_panel_clicks_open_without_disabling_auto_collapse(tmp_path: Path, monkeypatch) -> None:
    app = _qt_app()
    bus = EventBus()
    config = ConfigManager(tmp_path / "config.json", bus)
    config.data["animation"]["reduce_motion"] = "on"
    activities = ActivityManager(bus)
    window = IslandWindow(config, ThemeManager(tmp_path / "themes", bus), bus, activities)
    try:
        window.show()
        app.processEvents()
        assert window._expanded_header_widget.findChildren(QPushButton) == [window._settings_btn]
        assert window._edge_tucked
        QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=window.rect().center())
        assert window.state == IslandState.EXPANDED
        assert window._edge_exit_timer.isActive()
        QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=window.rect().center())
        monkeypatch.setattr(QCursor, "pos", lambda: window.mapToGlobal(QPoint(-20, -20)))
        window._check_edge_exit()
        assert window._collapse_timer.isActive()
        window._on_collapse_timeout()
        assert window._edge_tucked
    finally:
        window.close()
        activities.stop()


def test_quick_note_stays_open_only_while_editing_outside(tmp_path: Path, monkeypatch) -> None:
    app = _qt_app()
    bus = EventBus()
    config = ConfigManager(tmp_path / "config.json", bus)
    config.data["animation"]["reduce_motion"] = "on"
    theme = ThemeManager(tmp_path / "themes", bus)
    activities = ActivityManager(bus)
    window = IslandWindow(config, theme, bus, activities)
    notes = StickyNotesModule()
    notes.start(ModuleContext(tmp_path, config, theme, bus, activities, window, tmp_path))
    try:
        window.set_modules([notes])
        window.show()
        monkeypatch.setattr(QCursor, "pos", lambda: window.mapToGlobal(QPoint(-20, -20)))
        bus.emit("quick_note_requested", None)
        app.processEvents()
        assert notes._text_edit.hasFocus()
        window._on_collapse_timeout()
        assert window.state == IslandState.EXPANDED
        QTest.keyClicks(notes._text_edit, "Keep typing")
        assert notes._text_edit.toPlainText() == "Keep typing"
        window._settings_btn.setFocus()
        assert window._edge_exit_timer.isActive()
        window._check_edge_exit()
        window._on_collapse_timeout()
        assert window._edge_tucked
    finally:
        notes.stop()
        window.close()
        activities.stop()


def test_fast_entry_and_exit_use_different_animation_targets(tmp_path: Path, monkeypatch) -> None:
    _qt_app()
    bus = EventBus()
    config = ConfigManager(tmp_path / "config.json", bus)
    config.data["animation"]["reduce_motion"] = "off"
    activities = ActivityManager(bus)
    window = IslandWindow(config, ThemeManager(tmp_path / "themes", bus), bus, activities)
    try:
        cursor = QPoint()
        monkeypatch.setattr(QCursor, "pos", lambda: cursor)
        for side, direction in (
            ("top", QPoint(0, 1)), ("bottom", QPoint(0, -1)),
            ("left", QPoint(1, 0)), ("right", QPoint(-1, 0)),
        ):
            config.data["general"]["dock_side"] = side
            window._snap_tucked_hidden()
            cursor = window._edge_trigger_rect().center()
            window._on_edge_reveal_timeout()
            assert window._animator.is_running
            assert window._animator._active_spring == (340, 28)
            cursor += direction * 5
            assert not window._on_edge_line(cursor)
            assert window._is_cursor_interacting()
            target, radius = window._target_geometry(IslandState.EXPANDED)
            cursor = target.center().toPoint()
            assert window._is_cursor_interacting()
            window._animator.snap(target, radius)
            cursor += direction * 260
            window._on_collapse_timeout()
            assert window._edge_tucked
            # Step the exit at 60 Hz without depending on wall-clock scheduling.
            for _ in range(6):
                if not window._animator.is_running:
                    break
                window._animator._last_mono -= 1 / 60
                window._animator._step()
            assert not window._animator.is_running
    finally:
        window.close()
        activities.stop()


def test_restore_covered_line_does_not_steal_focus(monkeypatch) -> None:
    import ctypes
    import os
    from ctypes import wintypes
    from unittest.mock import Mock

    from edge_island.core import winutil

    def foreground_process(_hwnd, output):
        ctypes.cast(output, ctypes.POINTER(wintypes.DWORD))[0] = os.getpid() + 1

    api = Mock()
    monkeypatch.setattr(winutil, "user32", api)
    api.GetForegroundWindow.return_value = 200
    api.GetWindowRect.return_value = True
    api.GetWindowThreadProcessId.side_effect = foreground_process
    api.WindowFromPoint.return_value = 100
    assert not winutil.restore_covered_edge(100)
    api.WindowFromPoint.return_value = 201
    api.GetAncestor.return_value = 300  # A popup unrelated to the foreground app.
    assert not winutil.restore_covered_edge(100)
    api.SetWindowPos.assert_not_called()
    api.GetAncestor.return_value = 200
    assert winutil.restore_covered_edge(100)
    api.SetWindowPos.assert_called_once()
    args = api.SetWindowPos.call_args.args
    assert args[0].value == 100
    assert args[-1] == winutil.SWP_NOACTIVATE | winutil.SWP_NOMOVE | winutil.SWP_NOSIZE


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


def test_event_bus_deduplicates_subscribers_and_unsubscribes() -> None:
    _qt_app()
    bus = EventBus()
    seen: list[tuple[str, object]] = []
    callback = lambda event, data: seen.append((event, data))
    bus.subscribe("sample", callback)
    bus.subscribe("sample", callback)
    bus.emit("sample", 7)
    assert seen == [("sample", 7)]
    bus.unsubscribe("sample", callback)
    bus.emit("sample", 8)
    assert seen == [("sample", 7)]


def test_activity_manager_stop_cancels_expiration_timer() -> None:
    _qt_app()
    manager = ActivityManager(EventBus())
    assert not manager._expiry_timer.isActive()
    manager.stop()
    assert not manager._expiry_timer.isActive()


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


def test_media_layout_and_seeking_with_multiple_sources(tmp_path: Path, monkeypatch) -> None:
    app = _qt_app()
    bus = EventBus()
    config = ConfigManager(tmp_path / "config.json", bus)
    config.data["animation"]["reduce_motion"] = "on"
    theme = ThemeManager(tmp_path / "themes", bus)
    media = MediaModule()
    media.ctx = ModuleContext(tmp_path, config, theme, bus, ActivityManager(bus))
    actions = []
    monkeypatch.setattr(media, "_dispatch_control", lambda action, arg: actions.append((action, arg)))
    view = media.expanded_view()
    view.setStyleSheet(theme.build_widget_stylesheet())
    view.resize(408, 166)
    view.show()
    try:
        app.processEvents()
        assert media._e_title.width() > 200
        source = "An unusually long application name for a media player"
        media._apply_snapshot(MediaSnapshot(
            session_id="music", app_name=source, available_sessions=[("music", source), ("video", "Video")],
            title="A long track title " * 10, can_seek=True, duration_sec=200, position_sec=100,
        ))
        app.processEvents()
        assert media._e_session_box.isVisible()
        assert not media._e_app.isVisible()
        assert view.minimumSizeHint().width() <= 320
        assert view.width() == 408
        QTest.keyClick(media._e_seek, Qt.Key.Key_Right)
        assert len(actions) == 1
        assert actions[0][0] == "seek"
        assert actions[0][1] == media._snapshot.position_sec > 100
    finally:
        view.close()
        media.ctx.activity_manager.stop()


def test_playback_leaves_the_edge_clear_and_controls_available(tmp_path: Path) -> None:
    _qt_app()
    bus = EventBus()
    config = ConfigManager(tmp_path / "config.json", bus)
    activities = ActivityManager(bus)
    media = MediaModule()
    media.ctx = ModuleContext(tmp_path, config, ThemeManager(tmp_path / "themes", bus), bus, activities)
    try:
        media._on_current_page_changed("", "media")
        for status in ("PLAYING", "PAUSED", "PLAYING", "STOPPED"):
            media._apply_snapshot(MediaSnapshot(
                session_id="music", title="Test track", status=status, is_playing=status == "PLAYING"
            ))
            assert activities.current is None
            assert media.compact_view() is None
            assert not media._tick_timer.isActive()
            if status == "PLAYING":
                assert media.is_active()
                media._on_island_state("", "expanded")
                assert media._tick_timer.isActive()
                media._on_island_state("", "compact")
                assert not media._tick_timer.isActive()
    finally:
        media._tick_timer.stop()
        activities.stop()


def test_config_boolean_strings_do_not_enable_privacy_sensitive_features(tmp_path: Path) -> None:
    _qt_app()
    manager = ConfigManager(tmp_path / "config.json", EventBus())
    manager.data["behavior"]["scroll_wrap"] = "false"
    manager.data["edge_line"]["hide_when_idle"] = "false"
    manager.data["module_settings"]["clipboard"]["persist_history"] = "false"
    manager.data["module_settings"]["weather"]["network_enabled"] = "false"
    manager._validate(manager.data)
    assert manager.data["behavior"]["scroll_wrap"] is True
    assert manager.data["edge_line"]["hide_when_idle"] is False
    assert manager.data["module_settings"]["clipboard"]["persist_history"] is False
    assert manager.data["module_settings"]["weather"]["network_enabled"] is False


def test_weather_payload_is_shape_checked_and_bounded() -> None:
    payload = {
        "current": {
            "temperature_2m": 22.5,
            "apparent_temperature": 23,
            "relative_humidity_2m": 61,
            "wind_speed_10m": 8,
            "weather_code": 2,
        },
        "daily": {
            "time": ["2026-12-08"],
            "temperature_2m_max": [25],
            "temperature_2m_min": [18],
            "weather_code": [2],
        },
    }
    normalized = validate_weather_payload(payload)
    assert normalized is not None
    assert len(normalized["daily"]["time"]) == 1
    payload["current"]["temperature_2m"] = "unexpected text"
    assert validate_weather_payload(payload) is None


def test_lyrics_payload_and_lrc_parser_reject_malformed_data() -> None:
    valid = validate_lyrics_payload({
        "trackName": "Example", "syncedLyrics": "[00:01.20]Line", "plainLyrics": None
    })
    assert valid is not None and valid["trackName"] == "Example"
    assert validate_lyrics_payload({"syncedLyrics": ["wrong type"]}) is None
    assert parse_lrc("[00:01.20]Line\n[999999999:99.99]Bad timestamp") == [(1.2, "Line")]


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


def test_prism_upgrade_preserves_an_edited_theme(tmp_path: Path) -> None:
    import json
    from edge_island.core.app import LEGACY_PRISM

    controller = EdgeIslandApp(_qt_app(), app_dir=Path(__file__).resolve().parents[1], data_dir=tmp_path)
    target = tmp_path / "themes" / "prism.json"
    target.parent.mkdir()
    try:
        target.write_text(json.dumps(LEGACY_PRISM), encoding="utf-8")
        controller._prepare_user_state()
        updated = json.loads(target.read_text(encoding="utf-8"))
        assert updated["accent"] == "#FF915C"
        custom = {**LEGACY_PRISM, "accent": "#6CDDEF"}
        target.write_text(json.dumps(custom), encoding="utf-8")
        controller._prepare_user_state()
        assert json.loads(target.read_text(encoding="utf-8")) == custom
    finally:
        controller._cleanup()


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
