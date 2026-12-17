<#
.SYNOPSIS
    Launch the Amadeus Windows 11 Desktop Shell (Layer 2 + Layer 3).
#>
[CmdletBinding()]
param(
    [switch]$Console
)

$ErrorActionPreference = 'Stop'
$WinAppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $WinAppDir
$DesktopDir = Join-Path $WinAppDir "desktop"
$KeysFile = Join-Path $WinAppDir "keys.env"

if (-not (Test-Path (Join-Path $DesktopDir ".venv"))) {
    Write-Host "First launch: running setup-win11.ps1..."
    & (Join-Path $WinAppDir "setup-win11.ps1")
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

if (-not (Test-Path $KeysFile)) {
    Write-Warning "keys.env not found. Running setup-win11.ps1..."
    & (Join-Path $WinAppDir "setup-win11.ps1")
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

$env:AMADEUS_WIN_ROOT = $RepoRoot
$env:PYTHONUTF8 = "1"
powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $WinAppDir "stop-amadeus.ps1")

$pythonW = Join-Path $DesktopDir ".venv\Scripts\pythonw.exe"
$pythonExe = Join-Path $DesktopDir ".venv\Scripts\python.exe"

Push-Location $DesktopDir
try {
    if (-not $Console -and (Test-Path $pythonW)) {
        Start-Process -FilePath $pythonW -ArgumentList @("-m", "amadeus_desktop.app") -WorkingDirectory $DesktopDir | Out-Null
    } elseif (Test-Path $pythonExe) {
        & $pythonExe -m amadeus_desktop.app
    } else {
        uv run python -m amadeus_desktop.app
    }
} finally {
    Pop-Location
}
