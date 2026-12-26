# build.py copies editable themes and plug-ins alongside the executable.
import ast
from pathlib import Path
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
)

EDGE_DIR = Path(SPECPATH).resolve()
PROJECT_ROOT = EDGE_DIR.parent
module = ast.parse((EDGE_DIR / "__init__.py").read_text(encoding="utf-8"))
version = next(n.value.value for n in module.body if isinstance(n, ast.Assign) and n.targets[0].id == "__version__")
numbers = tuple(map(int, version.split("."))) + (0,)
info = VSVersionInfo(
    ffi=FixedFileInfo(filevers=numbers, prodvers=numbers),
    kids=[
        StringFileInfo([StringTable("040904B0", [
            StringStruct("ProductName", "Edge Island"),
            StringStruct("FileDescription", "Edge Island for Windows"),
            StringStruct("CompanyName", "Guruvishnu444"),
            StringStruct("FileVersion", version),
            StringStruct("ProductVersion", version),
            StringStruct("OriginalFilename", "EdgeIsland.exe"),
        ])]),
        VarFileInfo([VarStruct("Translation", [1033, 1200])]),
    ],
)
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
    icon=str(EDGE_DIR / "packaging" / "EdgeIsland.ico"),
    version=info,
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
