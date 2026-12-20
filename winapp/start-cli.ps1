<#
.SYNOPSIS
    Lightweight CLI + Edge --app launcher for Amadeus on Windows 11 (Layer 1 fallback).
#>
[CmdletBinding()]
param(
    [switch]$NoBrowser,
    [switch]$ConsoleOnly
)

$ErrorActionPreference = 'Stop'
$WinAppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $WinAppDir
$KeysFile = Join-Path $WinAppDir "keys.env"
$LogsDir = Join-Path $WinAppDir "logs"
New-Item -ItemType Directory -Path $LogsDir -Force | Out-Null

if (Test-Path $KeysFile) {
    Get-Content $KeysFile | ForEach-Object {
        $line = $_.Trim()
        if ($line -and -not $line.StartsWith("#") -and $line.Contains("=")) {
            $parts = $line -split "=", 2
            [System.Environment]::SetEnvironmentVariable($parts[0].Trim(), $parts[1].Trim(), "Process")
        }
    }
}

if (-not $env:GEMINI_API_KEY -and -not $env:OPENROUTER_API_KEY) {
    Write-Warning "No LLM API key found in environment. Run .\setup-win11.ps1 or create winapp\keys.env first."
}
$env:AMADEUS_FILLER_DIR = if ($env:AMADEUS_FILLER_DIR) { $env:AMADEUS_FILLER_DIR } else { (Join-Path $RepoRoot "fillers") }
$env:PYTHONUTF8 = "1"

$olvDir = if ($env:AMADEUS_OLV_DIR) { $env:AMADEUS_OLV_DIR } elseif (Test-Path (Join-Path $RepoRoot "olv")) { Join-Path $RepoRoot "olv" } else { Join-Path (Split-Path -Parent $RepoRoot) "Open-LLM-VTuber" }
$coreDir = $RepoRoot
$runServer = Join-Path $coreDir "integrations\olv\run_server_amadeus.py"

Write-Host "Starting OLV voice/Live2D server..."
$olvProc = Start-Process -FilePath "uv" -ArgumentList @("run", "python", "`"$runServer`"") `
    -WorkingDirectory $olvDir -PassThru -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $LogsDir "olv.stdout.log") `
    -RedirectStandardError (Join-Path $LogsDir "olv.stderr.log")

Write-Host "Waiting for OLV on http://127.0.0.1:12393/amadeus/status ..."
$ready = $false
for ($i = 0; $i -lt 60; $i++) {
    Start-Sleep -Milliseconds 500
    try {
        $r = Invoke-WebRequest -Uri "http://127.0.0.1:12393/amadeus/status" -TimeoutSec 2 -UseBasicParsing
        if ($r.StatusCode -eq 200) { $ready = $true; break }
    } catch {}
}
if (-not $ready) {
    Write-Warning "OLV did not respond within 30s; check $LogsDir\olv.stderr.log"
}

if (-not $NoBrowser) {
    $edge = Get-Command msedge -ErrorAction SilentlyContinue
    if (-not $edge) {
        $edgePaths = @(
            "$env:ProgramFiles(x86)\Microsoft\Edge\Application\msedge.exe",
            "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe"
        )
        $edgeExe = $edgePaths | Where-Object { Test-Path $_ } | Select-Object -First 1
    } else {
        $edgeExe = $edge.Source
    }
    if ($edgeExe) {
        Start-Process -FilePath $edgeExe -ArgumentList @("--app=http://127.0.0.1:12393") | Out-Null
    } else {
        Start-Process "http://127.0.0.1:12393" | Out-Null
    }
}

Write-Host "Starting Amadeus Core (Ctrl+C to stop)..."
Push-Location $coreDir
try {
    if ($ConsoleOnly) {
        uv run amadeus run --console
    } else {
        uv run amadeus run
    }
} finally {
    Pop-Location
    if ($olvProc -and -not $olvProc.HasExited) {
        Write-Host "Stopping OLV server..."
        & taskkill /T /F /PID $olvProc.Id 2>$null | Out-Null
    }
}
