$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$WorkspaceDir = Split-Path -Parent $ScriptDir
$VenvPy = Join-Path $WorkspaceDir ".venv\Scripts\python.exe"

if (-not (Test-Path -LiteralPath $VenvPy)) {
    Write-Error "Virtual environment not found. Create it with Python 3.12 and install the pinned requirement files."
}

& $VenvPy (Join-Path $ScriptDir "build.py")
exit $LASTEXITCODE
