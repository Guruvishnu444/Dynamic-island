from __future__ import annotations

import json
from pathlib import Path

from edge_island.core.config import ConfigManager
from edge_island.core.event_bus import EventBus
from edge_island.core.theme import DEFAULT_THEME, ThemeManager
from edge_island.tests.qt_helpers import _qt_app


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


def test_unreadable_theme_label_falls_back_to_filename(tmp_path: Path) -> None:
    _qt_app()
    themes = ThemeManager(tmp_path, EventBus())
    (tmp_path / "work_desk.json").write_bytes(b"\xff")
    assert themes.theme_label("work_desk") == "Work Desk"
