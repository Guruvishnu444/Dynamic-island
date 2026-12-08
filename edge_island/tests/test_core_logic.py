"""Unit tests for Edge Island core pure logic (config migration, spring, notes, tray, lyrics)."""

from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtWidgets import QAbstractItemView, QApplication, QListWidget

from edge_island.core.animator import IslandAnimator, SPRING_PRESETS, refresh_interval_ms
from edge_island.core.config import CONFIG_VERSION, DEFAULT_CONFIG, migrate_config
from edge_island.core.frame_stats import summarize_frame_intervals
from edge_island.core.theme import contrast_text_for, relative_luminance
from edge_island.modules.lyrics import parse_lrc
from edge_island.modules.sticky_notes import StickyNote, StickyNotesModule, normalize_search_text
from edge_island.ui.widgets.scroll import configure_list_scrolling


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


def test_theme_contrast_and_lrc_parsing() -> None:
    assert relative_luminance("#000000") == 0.0
    assert relative_luminance("#FFFFFF") == 1.0
    assert contrast_text_for("#000000") == "#FFFFFF"
    assert contrast_text_for("#FFFFFF") == "#000000"

    lrc = parse_lrc("[00:10.50]First line\n[00:15.00]Second line\n[invalid]Skip")
    assert lrc == [(10.5, "First line"), (15.0, "Second line")]
