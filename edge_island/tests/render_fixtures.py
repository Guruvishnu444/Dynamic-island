r"""Render synthetic pages to %LOCALAPPDATA%\EdgeIsland\shots for visual QA."""

from __future__ import annotations

import os
import argparse
from datetime import datetime
from pathlib import Path
import sys
import time
from typing import Any

from PySide6.QtCore import QBuffer, QByteArray, QEventLoop, QIODevice, QTimer
from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QPainter
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QLayout, QPushButton, QVBoxLayout, QWidget

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from edge_island.core.config import DEFAULT_CONFIG
from edge_island.core.island_window import PaginationDotsBar
from edge_island.core.module_base import ModuleContext
from edge_island.core.module_loader import ModuleLoader
from edge_island.core.theme import ThemeManager
from edge_island.modules.media import MediaModule, MediaSnapshot
from edge_island.modules.media_art import artwork_key
from edge_island.modules.system_stats import SystemStatsModule
from edge_island.ui.widgets.icons import make_icon, make_pixmap

_THEME_STYLE = ""


class _Config:
    def __init__(self) -> None:
        import copy

        self.data = copy.deepcopy(DEFAULT_CONFIG)

    def get(self, *path: str, default: Any = None) -> Any:
        value: Any = self.data
        for part in path:
            if not isinstance(value, dict) or part not in value:
                return default
            value = value[part]
        return value


class _Bus:
    def subscribe(self, *_args: Any) -> None:
        return None

    def unsubscribe(self, *_args: Any) -> None:
        return None

    def emit(self, *_args: Any) -> None:
        return None


class _Activities:
    def push(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    def remove(self, *_args: Any) -> None:
        return None

    def clear_source(self, *_args: Any) -> None:
        return None


def _image_bytes(image: QImage) -> bytes:
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    buffer.close()
    return bytes(data)


def _wait_with_events(milliseconds: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(milliseconds, loop.quit)
    loop.exec()


def _activate_layout_tree(layout: QLayout | None) -> None:
    if layout is None:
        return
    layout.activate()
    for index in range(layout.count()):
        item = layout.itemAt(index)
        if item is None:
            continue
        nested = item.layout()
        if nested is not None:
            _activate_layout_tree(nested)
        child = item.widget()
        if child is not None:
            _activate_layout_tree(child.layout())


def _fixture_art(width: int = 600, height: int = 600) -> QImage:
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor("#C61D42"))
    painter = QPainter(image)
    painter.fillRect(0, 0, width // 2, height, QColor("#FF9F0A"))
    painter.fillRect(width // 2, height // 2, width // 2, height // 2, QColor("#171717"))
    painter.end()
    return image


def _capture(
    widget: QWidget,
    path: Path,
    *,
    page_title: str = "Edge Island",
    page_count: int = 1,
    page_index: int = 0,
    width: int = 440,
    height: int = 230,
    include_shell: bool = True,
) -> None:
    host = QWidget()
    host.setStyleSheet(_THEME_STYLE)
    outer = QVBoxLayout(host)
    outer.setContentsMargins(12, 6, 12, 6)
    outer.setSpacing(4)

    if include_shell:
        expanded = QWidget(host)
        layout = QVBoxLayout(expanded)
        layout.setContentsMargins(2, 0, 2, 2)
        layout.setSpacing(8)

        header = QWidget(expanded)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(2, 0, 2, 0)
        header_layout.setSpacing(6)
        title = QLabel(page_title, header)
        title_font = QFont()
        title_font.setWeight(QFont.Weight.DemiBold)
        title.setFont(title_font)
        pin = QPushButton("", header)
        pin.setProperty("flatHeader", True)
        pin.setFixedSize(26, 26)
        pin.setIcon(make_icon("pin", str(_THEME_DATA["text_primary"]), 14))
        settings = QPushButton("", header)
        settings.setProperty("flatHeader", True)
        settings.setFixedSize(26, 26)
        settings.setIcon(make_icon("settings", str(_THEME_DATA["text_primary"]), 14))
        header_layout.addWidget(title, 1)
        header_layout.addWidget(pin)
        header_layout.addWidget(settings)
        layout.addWidget(header)
        layout.addWidget(widget, 1)

        footer = QWidget(expanded)
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(2, 0, 2, 0)
        footer_layout.setSpacing(6)
        toast = QLabel("", footer)
        toast.setProperty("muted", True)
        toast.hide()
        dots = PaginationDotsBar(footer)
        dots.set_pages(page_count, page_index)
        dots.set_colors(
            QColor(str(_THEME_DATA["accent"])),
            QColor(str(_THEME_DATA["text_secondary"])),
        )
        footer_layout.addWidget(toast, 0)
        footer_layout.addWidget(dots, 1)
        dots.setVisible(page_count > 1)
        layout.addWidget(footer)
        outer.addWidget(expanded, 1)
    else:
        outer.addWidget(widget, 1)

    host.resize(width, height)
    host.show()
    host.ensurePolished()
    widget.ensurePolished()
    _activate_layout_tree(host.layout())
    _activate_layout_tree(widget.layout())
    widget.updateGeometry()
    widget.repaint()
    host.repaint()
    QApplication.processEvents()
    _wait_with_events(25)
    _activate_layout_tree(host.layout())
    _activate_layout_tree(widget.layout())
    QApplication.processEvents()

    host.grab().save(str(path), "PNG")
    host.close()
    widget.setParent(None)


def _media_fixtures(
    ctx: ModuleContext, shots: Path, page_count: int, page_index: int
) -> list[Path]:
    config = ctx.config
    media = MediaModule()
    media.ctx = ctx
    media.backend_name = "fixture-smtc"
    media._backend_detail = "Synthetic fixture"
    media._smtc_available = True
    media._on_island_state("island_state_changed", "expanded")
    media._on_current_page_changed("current_page_changed", "media")
    view = media.expanded_view()
    assert view is not None

    normal_art = _fixture_art()
    video_art = _fixture_art(320, 180)
    tiny_art = _fixture_art(64, 64)
    icon_art = _fixture_art(128, 128)
    media._app_icon_cache["fixture-player"] = icon_art

    fixtures = [
        ("normal", "Midnight City", "M83", "Hurry Up, We're Dreaming", "PLAYING", 225.0, _image_bytes(normal_art), []),
        ("long_title", "A long title that is deliberately made ninety characters wide to check truncation behavior", "Artist", "Album", "PLAYING", 240.0, _image_bytes(normal_art), []),
        ("long_artist_album", "Short Track", "An Artist Name That Is Long Enough To Challenge The Entire Available Header Column", "A very long album name that should be dropped before the artist", "PLAYING", 240.0, _image_bytes(normal_art), []),
        ("empty_artist", "Instrumental Track", "", "Quiet Album", "PLAYING", 180.0, _image_bytes(normal_art), []),
        ("devanagari", "रात में संगीत चल रहा है", "कलाकार", "एल्बम", "PLAYING", 200.0, _image_bytes(normal_art), []),
        ("tamil", "இசை இப்போது ஒலிக்கிறது", "கலைஞர்", "ஆல்பம்", "PLAYING", 210.0, _image_bytes(normal_art), []),
        ("emoji", "🌙✨ Night Drive 🎧", "The Signals", "After Dark", "PLAYING", 210.0, _image_bytes(normal_art), []),
        ("live_stream", "Live Radio", "City FM", "", "PLAYING", 0.0, _image_bytes(normal_art), []),
        ("no_thumbnail", "No Cover Session", "Local Player", "", "PLAYING", 160.0, None, []),
        ("no_session", "", "", "", "CLOSED", 0.0, None, []),
        ("video_16_9", "YouTube Video", "Channel Name", "", "PLAYING", 920.0, _image_bytes(video_art), []),
        ("tiny_thumbnail", "Tiny Art Rejected", "Fixture Player", "", "PLAYING", 160.0, _image_bytes(tiny_art), []),
        ("app_icon_only", "Icon Must Not Be Cover", "Fixture Player", "", "PLAYING", 160.0, _image_bytes(icon_art), []),
        ("paused", "Paused Track", "M83", "Hurry Up, We're Dreaming", "PAUSED", 45.0, _image_bytes(normal_art), []),
        ("two_sessions", "Choose a Session", "M83", "", "PLAYING", 90.0, _image_bytes(normal_art), [("chrome", "Chrome"), ("spotify", "Spotify")]),
    ]
    paths: list[Path] = []
    for name, title, artist, album, status, duration, art, sessions in fixtures:
        app_id = "fixture-player" if name == "app_icon_only" else "chrome"
        snapshot = MediaSnapshot(
            session_id="fixture-session",
            app_id=app_id,
            app_name="Chrome",
            title=title,
            artist=artist,
            album=album,
            status=status,
            is_playing=status == "PLAYING",
            position_sec=min(duration, 42.0),
            duration_sec=duration,
            can_play_pause=True,
            can_next=True,
            can_prev=True,
            can_seek=duration > 0,
            can_shuffle=True,
            can_repeat=True,
            art_key=artwork_key(app_id, title, artist, album),
            art_bytes=art,
            updated_mono=time.monotonic(),
            available_sessions=sessions,
        )
        media._apply_snapshot(snapshot)
        _wait_with_events(240)
        output = shots / f"media_{name}.png"
        _capture(view, output, page_title=media.name, page_count=page_count, page_index=page_index)
        paths.append(output)

    config.data["module_settings"]["media"]["art_style"] = "vinyl"
    vinyl_title = "Vinyl Fixture"
    media._apply_snapshot(MediaSnapshot(
        session_id="fixture-session",
        app_id="chrome",
        app_name="Chrome",
        title=vinyl_title,
        artist="Synthetic Artist",
        status="PLAYING",
        is_playing=True,
        position_sec=20.0,
        duration_sec=180.0,
        can_play_pause=True,
        can_seek=True,
        art_key=artwork_key("chrome", vinyl_title, "Synthetic Artist", ""),
        art_bytes=_image_bytes(normal_art),
        updated_mono=time.monotonic(),
    ))
    _wait_with_events(260)
    vinyl_path = shots / "media_vinyl_playing.png"
    _capture(view, vinyl_path, page_title=media.name, page_count=page_count, page_index=page_index)
    paths.append(vinyl_path)
    config.data["module_settings"]["media"]["art_style"] = "square"
    media.on_event("config_reloaded", config.data)

    media._on_island_state("island_state_changed", "compact")
    media._on_current_page_changed("current_page_changed", "")
    compact = media.compact_view()
    assert compact is not None
    compact_path = shots / "media_compact.png"
    _capture(compact, compact_path, width=44, height=44, include_shell=False)
    paths.append(compact_path)
    media._on_island_state("island_state_changed", "expanded")
    media._on_current_page_changed("current_page_changed", "media")

    marquee_title = "A long title that demonstrates the delayed marquee behavior after a short pause"
    media._apply_snapshot(MediaSnapshot(
        session_id="fixture-session",
        app_id="chrome",
        app_name="Chrome",
        title=marquee_title,
        artist="Synthetic Artist",
        status="PLAYING",
        is_playing=True,
        position_sec=0.0,
        duration_sec=180.0,
        can_play_pause=True,
        can_next=True,
        can_prev=True,
        can_shuffle=True,
        can_repeat=True,
        can_seek=True,
        art_key=artwork_key("chrome", marquee_title, "Synthetic Artist", ""),
        art_bytes=_image_bytes(normal_art),
        updated_mono=time.monotonic(),
    ))
    _wait_with_events(1450)
    output = shots / "media_marquee_after_delay.png"
    _capture(view, output, page_title=media.name, page_count=page_count, page_index=page_index)
    paths.append(output)

    for index in range(10):
        title = f"Rapid track change {index + 1:02d}"
        media._apply_snapshot(MediaSnapshot(
            session_id="fixture-session",
            app_id="chrome",
            app_name="Chrome",
            title=title,
            artist="Synthetic Artist",
            status="PLAYING",
            is_playing=True,
            position_sec=0.0,
            duration_sec=180.0,
            can_play_pause=True,
            can_next=True,
            can_prev=True,
            can_shuffle=True,
            can_repeat=True,
            can_seek=True,
            art_key=artwork_key("chrome", title, "Synthetic Artist", ""),
            art_bytes=_image_bytes(_fixture_art()),
            updated_mono=time.monotonic(),
        ))
        _wait_with_events(300)
        output = shots / f"media_track_change_{index + 1:02d}.png"
        _capture(view, output, page_title=media.name, page_count=page_count, page_index=page_index)
        paths.append(output)
    media._tick_timer.stop()
    return paths


def _system_fixtures(
    ctx: ModuleContext, shots: Path, page_count: int, page_index: int
) -> list[Path]:
    module = SystemStatsModule()
    module.ctx = ctx
    view = module.expanded_view()
    assert view is not None
    paths: list[Path] = []
    states = (
        ("0", 0.0),
        ("50", 50.0),
        ("100", 100.0),
    )
    bars = (
        ("cpu", module._cpu_bar, module._cpu_val),
        ("ram", module._ram_bar, module._ram_val),
        ("disk", module._disk_bar, module._disk_val),
    )
    for state, pct in states:
        for name, bar, label in bars:
            if bar and label:
                bar.setValue(int(pct))
                module._apply_bar_threshold(name, bar, label, pct)
                label.setText(f"{pct:.0f}%")
        module._bat_lbl.setText("Battery · 50%")
        output = shots / f"system_{state}.png"
        _capture(view, output, page_title=module.name, page_count=page_count, page_index=page_index)
        paths.append(output)
    module._bat_lbl.setText("Charging · 96%")
    module._bat_icon.setPixmap(make_pixmap("bolt", str(ctx.theme.data["accent"]), 14))
    output = shots / "system_charging.png"
    _capture(view, output, page_title=module.name, page_count=page_count, page_index=page_index)
    paths.append(output)
    module._bat_lbl.setText("Battery · 96%")
    module._bat_icon.clear()
    output = shots / "system_discharging.png"
    _capture(view, output, page_title=module.name, page_count=page_count, page_index=page_index)
    paths.append(output)
    module._bat_lbl.setText("Battery · 14%")
    module._bat_lbl.setStyleSheet(f"color: {ctx.theme.data['accent']};")
    output = shots / "system_low_battery.png"
    _capture(view, output, page_title=module.name, page_count=page_count, page_index=page_index)
    paths.append(output)
    ctx.config.data["module_settings"]["system_stats"]["sparklines"] = True
    module._apply_sparkline_visibility()
    for name, spark in (
        ("cpu", module._cpu_spark),
        ("ram", module._ram_spark),
        ("disk", module._disk_spark),
    ):
        if spark:
            spark.set_samples([10.0 + (index % 8) * 10.0 for index in range(60)], str(ctx.theme.data["accent"]))
    output = shots / "system_sparklines.png"
    _capture(view, output, page_title=module.name, page_count=page_count, page_index=page_index)
    paths.append(output)
    module._anim_timer.stop()
    module._battery_timer.stop()
    return paths


def _all_module_pages(ctx: ModuleContext, shots: Path, classes: dict[str, Any]) -> tuple[list[Path], list[str]]:
    paths: list[Path] = []
    failures: list[str] = []
    page_count = len(classes)
    for page_index, (module_id, module_class) in enumerate(classes.items()):
        if module_id in {"media", "system_stats"}:
            continue
        module = module_class()
        module.ctx = ctx
        try:
            view = module.expanded_view()
        except Exception as exc:
            failures.append(f"{module_id}: {exc}")
            continue
        if view is None:
            continue
        output = shots / f"page_{module_id}.png"
        _capture(
            view,
            output,
            page_title=module.name,
            page_count=page_count,
            page_index=page_index,
            height=230,
        )
        paths.append(output)
    return paths, failures


def main() -> int:
    if "--render-fixtures" not in sys.argv and os.environ.get("EDGE_ISLAND_RENDER_FIXTURES") != "1":
        print("Set EDGE_ISLAND_RENDER_FIXTURES=1 or pass --render-fixtures.")
        return 2
    parser = argparse.ArgumentParser(description="Render synthetic Edge Island page fixtures.")
    parser.add_argument("--render-fixtures", action="store_true")
    parser.add_argument("--qt-scale", type=float, choices=(0.8, 1.0, 1.25, 1.3, 1.5, 1.75), default=1.0)
    args = parser.parse_args()
    os.environ["QT_SCALE_FACTOR"] = str(args.qt_scale)
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    font_dir = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    for font_name in ("segoeui.ttf", "Nirmala.ttc", "seguisym.ttf", "seguiemj.ttf"):
        font_path = font_dir / font_name
        if font_path.exists():
            QFontDatabase.addApplicationFont(str(font_path))
    local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    shots_root = local / "EdgeIsland" / "shots"
    shots = shots_root / f"run_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}_dpi_{args.qt_scale:g}"
    shots.mkdir(parents=True, exist_ok=True)

    config = _Config()
    theme = ThemeManager(Path(__file__).resolve().parents[1] / "themes", _Bus(), "default")
    global _THEME_STYLE
    _THEME_STYLE = theme.build_widget_stylesheet()
    global _THEME_DATA
    _THEME_DATA = theme.data
    ctx = ModuleContext(
        app_dir=Path(__file__).resolve().parents[1],
        config=config,
        theme=theme,
        event_bus=_Bus(),
        activity_manager=_Activities(),
    )
    loader = ModuleLoader(Path(__file__).resolve().parents[1] / "modules")
    loader.discover()
    for module_id in sorted(loader.available_ids):
        loader._ensure_module_loaded(module_id)
    classes = loader.discovered
    captures, failures = _all_module_pages(ctx, shots, classes)
    module_ids = list(classes)
    module_count = len(module_ids)
    captures.extend(_media_fixtures(ctx, shots, module_count, module_ids.index("media")))
    captures.extend(_system_fixtures(ctx, shots, module_count, module_ids.index("system_stats")))
    app.processEvents()
    print(f"Rendered {len(captures)} fixtures to {shots}")
    for failure in failures:
        print(f"PAGE FAIL: {failure}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
