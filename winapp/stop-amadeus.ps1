<#
.SYNOPSIS
    Cleanly stop any running Amadeus Win11 processes (Desktop shell, OLV, Core) without touching WinLock.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'SilentlyContinue'
$WinAppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $WinAppDir
$escapedRoot = [regex]::Escape($RepoRoot)

$targets = Get-CimInstance Win32_Process | Where-Object {
    $_.ProcessId -ne $PID -and
    $_.CommandLine -and
    $_.CommandLine -match $escapedRoot -and
    $_.CommandLine -match 'amadeus_desktop\.app|run_server_amadeus\.py|amadeus\.exe'
}

foreach ($p in $targets) {
    & taskkill /T /F /PID $p.ProcessId 2>$null | Out-Null
}

$deadline = (Get-Date).AddSeconds(5)
while ((Get-Date) -lt $deadline) {
    $busy = Get-NetTCPConnection -LocalPort 12393,12394 -State Listen -ErrorAction SilentlyContinue
    if (-not $busy) { break }
    Start-Sleep -Milliseconds 250
}
