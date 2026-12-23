# build.py copies editable themes and plug-ins alongside the executable.
from pathlib import Path

EDGE_DIR = Path(SPECPATH).resolve()
PROJECT_ROOT = EDGE_DIR.parent
MODULE_IDS = [
    "media", "sticky_notes", "system_stats", "timer", "calendar", "lyrics", "visualizer",
    "clipboard", "file_tray", "notifications", "weather", "mascot",
]

a = Analysis(
    [str(EDGE_DIR / "main.py")],
    pathex=[str(PROJECT_ROOT)],
    binaries=[],
    hiddenimports=[f"edge_island.modules.{module_id}" for module_id in MODULE_IDS],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick",
        "PySide6.QtPdf", "PySide6.QtPdfWidgets",
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="EdgeIsland",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="EdgeIsland",
)
