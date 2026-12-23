"""Unit tests for Edge Island core pure logic (config migration, spring, notes, tray, lyrics)."""

from __future__ import annotations

import json
import copy
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtWidgets import QAbstractItemView, QApplication, QListWidget

from edge_island.core.animator import IslandAnimator, SPRING_PRESETS, refresh_interval_ms
from edge_island.core.config import CONFIG_VERSION, DEFAULT_CONFIG, ConfigManager, migrate_config
from edge_island.core.event_bus import EventBus
from edge_island.core.frame_stats import summarize_frame_intervals
from edge_island.core.scroll_physics import PagePositionController
from edge_island.core.theme import DEFAULT_THEME, ThemeManager, contrast_ratio, contrast_text_for, relative_luminance
from edge_island.modules.lyrics import parse_lrc
from edge_island.modules.sticky_notes import StickyNote, StickyNotesModule, normalize_search_text
from edge_island.ui.widgets.scroll import configure_list_scrolling


def test_mobile_vertical_transition_is_default_and_configured(tmp_path: Path) -> None:
    assert DEFAULT_CONFIG["animation"]["page_transition"] == "shared_axis_y"
    assert DEFAULT_CONFIG["behavior"]["scroll_smoothing"] == 0.35

    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg["animation"]["page_transition"] = "shared_axis_y"
    cfg["behavior"]["scroll_smoothing"] = None
    manager = ConfigManager(tmp_path / "config.json", EventBus())
    manager._validate(cfg)
    assert cfg["animation"]["page_transition"] == "shared_axis_y"
    assert cfg["behavior"]["scroll_smoothing"] == 0.35


def test_config_migration_drops_obsolete_and_migrates_fields() -> None:
    old_v1 = {
        "general": {"monitor": 0, "dock_side": "top", "notch_style": True, "edge_offset": 8},
        "sizes": {"edge_line_length": 150, "edge_line_thickness": 6},
        "behavior": {"scroll_volume": True, "scroll_step": 4, "edge_hide_when_idle": True},
        "animation": {"glow_enabled": True, "glow_blur": 24, "duration_ms": 260},
        "hotkeys": {"volume_up": "Ctrl+Alt+Up", "volume_down": "Ctrl+Alt+Down", "play_pause": "Ctrl+Alt+P"},
        "modules": {
            "enabled": ["media", "volume", "quick_apps", "clock", "timer"],
            "order": ["media", "volume", "quick_apps", "clock", "timer"],
        },
        "module_settings": {
            "clock": {"use_24h": True},
            "quick_apps": {"items": [{"name": "Test"}]},
            "timer": {"pomodoro_work_min": 25},
        },
    }
    migrated, changed, dropped = migrate_config(old_v1)
    assert changed is True
    assert migrated["config_version"] == CONFIG_VERSION
    assert migrated["appearance"]["shape"] == "notch"
    assert migrated["edge_line"]["length"] == 150
    assert migrated["edge_line"]["thickness"] == 6
    assert migrated["edge_line"]["hide_when_idle"] is False
    for dead in ("volume", "quick_apps", "clock"):
        assert dead not in migrated["modules"]["enabled"]
        assert dead not in migrated["modules"]["order"]
        assert dead not in migrated["module_settings"]
    assert "behavior.scroll_volume" in dropped
    assert "animation.glow_enabled" in dropped
    assert migrated["hotkeys"]["hide_show"] == DEFAULT_CONFIG["hotkeys"]["hide_show"]


def test_collapse_delay_migrates_only_the_old_default() -> None:
    old = {"config_version": 5, "edge_line": {"collapse_delay_ms": 450, "reveal_delay_ms": 46}}
    migrated, changed, _ = migrate_config(old)
    assert changed and migrated["edge_line"]["collapse_delay_ms"] == 45
    assert migrated["edge_line"]["reveal_delay_ms"] == 46
    old["edge_line"]["collapse_delay_ms"] = 320
    assert migrate_config(old)[0]["edge_line"]["collapse_delay_ms"] == 320
    old["config_version"] = 6
    old["edge_line"]["collapse_delay_ms"] = 90
    assert migrate_config(old)[0]["edge_line"]["collapse_delay_ms"] == 45
    for custom in (0, 50, 150, 450):
        old["edge_line"]["collapse_delay_ms"] = custom
        assert migrate_config(old)[0]["edge_line"]["collapse_delay_ms"] == custom
    migrated["edge_line"]["collapse_delay_ms"] = 450
    assert migrate_config(migrated) == (migrated, False, [])


def test_spring_animator_converges_to_target() -> None:
    app = QApplication.instance() or QApplication([])
    assert app is not None
    anim = IslandAnimator()
    anim.configure_spring("Snappy", speed=2.0, stiffness=SPRING_PRESETS["Snappy"][0], damping=SPRING_PRESETS["Snappy"][1])
    anim.snap(QRectF(100, 1, 120, 4), radius=2.0, opacity=1.0)
    anim.animate_to(QRectF(50, 8, 440, 230), radius=18.0, opacity=1.0)
    assert anim.is_running is True
    anim._last_mono -= 0.016
    for _ in range(180):
        if not anim.is_running:
            break
        anim._last_mono -= 0.016
        anim._step()
    assert anim.is_running is False
    assert abs(anim._cur[2] - 440.0) < 0.5
    assert abs(anim._cur[3] - 230.0) < 0.5


def test_timed_exit_finishes_after_a_delayed_frame_and_can_reverse(monkeypatch) -> None:
    app = QApplication.instance() or QApplication([])
    assert app is not None
    clock = 100.0
    monkeypatch.setattr("edge_island.core.animator.time.monotonic", lambda: clock)
    anim = IslandAnimator()
    closed, opened = QRectF(172, 0, 120, 4), QRectF(0, 8, 464, 220)
    finished = []
    anim.finished.connect(lambda: finished.append(True))
    anim.snap(opened, 24)
    anim.animate_to(closed, 2, duration_ms=90)
    clock += 0.045
    anim._step()
    assert abs(anim._cur[3] - 58) < 0.01
    anim.animate_to(opened, 24)
    clock += 0.017
    anim._step()
    assert anim._cur[3] > 58 and not finished
    anim.animate_to(closed, 2, duration_ms=90)
    clock += 0.120
    anim._step()
    assert finished == [True] and not anim.is_running
    assert QRectF(*anim._cur[:4]) == closed


def test_rapid_wheel_input_keeps_velocity_and_snaps_to_whole_pages() -> None:
    pages = PagePositionController(7)
    pages.queue_wheel(1, 1, False, now=0.0)
    pages.step(0.016)
    speed = pages.velocity
    assert speed > 0
    pages.queue_wheel(1, 5, False, now=0.016)
    assert pages.velocity == speed
    assert pages.target == 3
    for _ in range(100):
        if not pages.step(0.016):
            break
    assert pages.position == 3
    assert not pages.is_animating


def test_touch_drag_tracks_finger_and_ignores_tiny_or_reversed_swipes() -> None:
    pages = PagePositionController(5, 2)
    pages.touch_delta(0.04, now=0.0, wrap=True)
    assert pages.settle_touch(0.001, snap_strength=1.0) == 2
    pages.set_pages(5, 2)
    pages.touch_delta(0.25, now=1.0, wrap=True)
    pages.touch_delta(0.25, now=1.02, wrap=True)
    pages.step(0.016)
    assert pages.position == 2.5
    pages.touch_delta(-0.5, now=1.08, wrap=True)
    assert pages.settle_touch(1.08, snap_strength=1.0) == 2
    pages.touch_delta(-0.45, now=2.0, wrap=True)
    assert pages.settle_touch(2.01) == 1
    assert not pages.momentum.accepts("momentum")


def test_animation_interval_follows_display_refresh_and_handles_invalid_rates() -> None:
    assert refresh_interval_ms(60.0) == 17
    assert refresh_interval_ms(120.0) == 8
    assert refresh_interval_ms(144.0) == 7
    assert refresh_interval_ms(float("nan")) == 17
    assert refresh_interval_ms(0.0) == 17


def test_frame_interval_summary_reports_tail_and_worst_values() -> None:
    summary = summarize_frame_intervals(range(1, 101))
    assert summary is not None
    assert summary.count == 100
    assert summary.p50_ms == 50
    assert summary.p95_ms == 95
    assert summary.p99_ms == 99
    assert summary.worst_ms == 100
    assert summarize_frame_intervals([float("nan"), -1.0]) is None


def test_lists_use_native_pixel_scrolling_without_horizontal_overflow() -> None:
    app = QApplication.instance() or QApplication([])
    assert app is not None
    view = QListWidget()
    configure_list_scrolling(view)
    assert view.verticalScrollMode() == QAbstractItemView.ScrollMode.ScrollPerPixel
    assert view.horizontalScrollMode() == QAbstractItemView.ScrollMode.ScrollPerPixel
    assert view.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff


def test_sticky_notes_nfkd_and_persistence(tmp_path: Path) -> None:
    assert normalize_search_text("Café Crème Résumé") == "cafe creme resume"
    mod = StickyNotesModule()
    mod._notes_file = tmp_path / "notes.json"
    mod._notes = [
        StickyNote(id="a", title="Project Café", body="Check items", mode="checklist", items=[{"text": "Task 1", "done": True}])
    ]
    mod._flush_save()
    mod._notes.append(StickyNote(id="b", title="Second", body="Hello"))
    mod._flush_save()
    assert (tmp_path / "notes.json").exists()
    assert (tmp_path / "notes.json.bak").exists()

    # Corrupt file renames to .corrupt.<ts>.json and recovers from .bak
    (tmp_path / "notes.json").write_text("{corrupt", encoding="utf-8")
    mod._load_notes()
    assert len(list(tmp_path.glob("notes.corrupt.*.json"))) == 1
    assert len(mod._notes) == 1 and mod._notes[0].id == "a"

    # Markdown export
    md = tmp_path / "out.md"
    mod.export_markdown(md)
    content = md.read_text(encoding="utf-8")
    assert "# Project Café" in content
    assert "- [x] Task 1" in content

    # JSON backup/restore
    bak_out = tmp_path / "backup.json"
    mod.backup_json(bak_out)
    parsed = json.loads(bak_out.read_text(encoding="utf-8"))
    assert len(parsed) == 1


def test_bundled_palette_matches_fallback_and_keeps_controls_legible() -> None:
    path = Path(__file__).resolve().parents[1] / "themes" / "default.json"
    palette = ThemeManager._validated_theme(json.loads(path.read_text(encoding="utf-8")))
    assert palette == DEFAULT_THEME
    assert ThemeManager._validated_theme({"name": "Older theme"})["danger"] == palette["danger"]
    for key in ("text_primary", "text_secondary", "accent", "danger"):
        assert contrast_ratio(palette[key], palette["background"]) >= 4.5
    for key in ("accent", "danger"):
        assert contrast_ratio(palette[key], contrast_text_for(palette[key])) >= 4.5


def test_prism_pages_have_distinct_readable_palettes() -> None:
    app = QApplication.instance() or QApplication([])
    assert app is not None
    theme = ThemeManager(Path(__file__).resolve().parents[1] / "themes", EventBus(),
                         initial_theme=DEFAULT_CONFIG["general"]["theme"])
    assert theme.current_name == "prism"
    base = theme.data.copy()
    pages = DEFAULT_CONFIG["modules"]["enabled"]
    assert len({theme.page_accents(key)[0] for key in pages}) == len(pages)
    for key in pages:
        d = theme.page_data(key)
        first, second = theme.page_accents(key)
        assert d["accent"] == first and first != second
        for ink in (first, second, d["text_primary"], d["text_secondary"]):
            assert contrast_ratio(ink, d["surface"]) >= 4.5
        assert contrast_ratio(second, contrast_text_for(first)) >= 4.5
    assert theme.data == base
    assert theme.load_theme("default", emit=False)
    assert all(theme.page_accents(key) == (theme.data["accent"],) * 2 for key in pages)


def test_theme_contrast_and_lrc_parsing() -> None:
    assert relative_luminance("#000000") == 0.0
    assert relative_luminance("#FFFFFF") == 1.0
    assert contrast_text_for("#000000") == "#FFFFFF"
    assert contrast_text_for("#FFFFFF") == "#000000"

    lrc = parse_lrc("[00:10.50]First line\n[00:15.00]Second line\n[invalid]Skip")
    assert lrc == [(10.5, "First line"), (15.0, "Second line")]
