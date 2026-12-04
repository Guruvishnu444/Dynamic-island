$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$WorkspaceDir = Split-Path -Parent $ScriptDir
$VenvPy = Join-Path $WorkspaceDir ".venv\Scripts\python.exe"

if (-not (Test-Path $VenvPy)) {
    Write-Error "Virtual environment not found at $VenvPy"
}

$PyInstallerExe = Join-Path $WorkspaceDir ".venv\Scripts\pyinstaller.exe"
if (-not (Test-Path $PyInstallerExe)) {
    Write-Host "Installing PyInstaller into .venv..."
    & uv pip install --python $VenvPy pyinstaller
}

$DistDir = Join-Path $ScriptDir "dist"
$BuildDir = Join-Path $ScriptDir "build"
$SpecDir = $ScriptDir

$ArgsList = @(
    "-m", "PyInstaller",
    "--noconfirm",
    "--clean",
    "--noconsole",
    "--onedir",
    "--name", "EdgeIsland",
    "--distpath", $DistDir,
    "--workpath", $BuildDir,
    "--specpath", $SpecDir,
    "--paths", $WorkspaceDir,
    "--exclude-module", "PySide6.QtWebEngineCore",
    "--exclude-module", "PySide6.QtWebEngineWidgets",
    "--exclude-module", "PySide6.QtWebEngineQuick",
    "--exclude-module", "PySide6.QtPdf",
    "--exclude-module", "PySide6.QtPdfWidgets",
    "--add-data", "$(Join-Path $ScriptDir 'themes');themes",
    "--add-data", "$(Join-Path $ScriptDir 'modules');modules",
    "--hidden-import", "edge_island.modules.media",
    "--hidden-import", "edge_island.modules.volume",
    "--hidden-import", "edge_island.modules.quick_apps",
    "--hidden-import", "edge_island.modules.system_stats",
    "--hidden-import", "edge_island.modules.clock",
    "--hidden-import", "edge_island.modules.timer",
    "--hidden-import", "edge_island.modules.lyrics",
    "--hidden-import", "edge_island.modules.visualizer",
    "--hidden-import", "edge_island.modules.clipboard",
    "--hidden-import", "edge_island.modules.notifications",
    "--hidden-import", "edge_island.modules.weather",
    "--hidden-import", "edge_island.modules.mascot",
    (Join-Path $ScriptDir "main.py")
)

& $VenvPy @ArgsList
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

$OutAppDir = Join-Path $DistDir "EdgeIsland"
Copy-Item -Path (Join-Path $ScriptDir "config.json") -Destination (Join-Path $OutAppDir "config.json") -Force
Copy-Item -Path (Join-Path $ScriptDir "themes") -Destination (Join-Path $OutAppDir "themes") -Recurse -Force
Copy-Item -Path (Join-Path $ScriptDir "modules") -Destination (Join-Path $OutAppDir "modules") -Recurse -Force

Write-Host "Build complete: $(Join-Path $OutAppDir 'EdgeIsland.exe')"
