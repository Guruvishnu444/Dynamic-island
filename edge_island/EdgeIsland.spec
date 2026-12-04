# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ["D:/vishnu's  website files/Edge Island/edge_island/main.py"],
    pathex=["D:/vishnu's  website files/Edge Island"],
    binaries=[],
    datas=[("D:/vishnu's  website files/Edge Island/edge_island/themes", 'themes'), ("D:/vishnu's  website files/Edge Island/edge_island/modules", 'modules')],
    hiddenimports=['edge_island.modules.media', 'edge_island.modules.volume', 'edge_island.modules.quick_apps', 'edge_island.modules.system_stats', 'edge_island.modules.clock', 'edge_island.modules.timer', 'edge_island.modules.lyrics', 'edge_island.modules.visualizer', 'edge_island.modules.clipboard', 'edge_island.modules.notifications', 'edge_island.modules.weather', 'edge_island.modules.mascot'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['PySide6.QtWebEngineCore', 'PySide6.QtWebEngineWidgets', 'PySide6.QtWebEngineQuick', 'PySide6.QtPdf', 'PySide6.QtPdfWidgets'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='EdgeIsland',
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
    name='EdgeIsland',
)
