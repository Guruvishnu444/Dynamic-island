param(
    [switch]$Console
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$WorkspaceDir = Split-Path -Parent $ScriptDir
$VenvScripts = Join-Path $WorkspaceDir ".venv\Scripts"

$PyExe = Join-Path $VenvScripts "python.exe"
$PywExe = Join-Path $VenvScripts "pythonw.exe"
if (-not (Test-Path $PyExe)) {
    Write-Error "Virtual environment not found at $VenvScripts. Create it with Python 3.12 and install requirements.txt."
}

$MainPy = Join-Path $ScriptDir "main.py"
if ($Console) {
    & $PyExe $MainPy
    exit $LASTEXITCODE
}

# Prefer pythonw.exe; fall back to python.exe -WindowStyle Hidden if Windows Application Control blocks pythonw.
$Launched = $false
if (Test-Path $PywExe) {
    try {
        Start-Process -FilePath $PywExe -ArgumentList "`"$MainPy`"" -WorkingDirectory $WorkspaceDir -WindowStyle Hidden -ErrorAction Stop
        $Launched = $true
    } catch {
        Write-Warning "pythonw.exe launch blocked ($($_.Exception.Message)); falling back to hidden python.exe."
    }
}

if (-not $Launched) {
    Start-Process -FilePath $PyExe -ArgumentList "`"$MainPy`"" -WorkingDirectory $WorkspaceDir -WindowStyle Hidden
}
