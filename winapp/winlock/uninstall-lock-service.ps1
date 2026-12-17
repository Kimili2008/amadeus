<#
.SYNOPSIS
    Stops and removes the AmadeusWinLock Scheduled Task (refuses during an active lock unless -Force).
#>
[CmdletBinding()]
param(
    [switch]$Force
)

$ErrorActionPreference = 'Stop'

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Error "Please run this script in an Administrator PowerShell window."
    exit 1
}

$WinLockDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$WinAppDir = Split-Path -Parent $WinLockDir
$TaskName = "AmadeusWinLock"

if (-not $Force) {
    try {
        $st = Invoke-RestMethod -Uri "http://127.0.0.1:12397/status" -TimeoutSec 2
        if ($st.locked) {
            Write-Error "An active study/sleep lock is running until $($st.lock.end). Wait until it finishes, or pass -Force."
            exit 1
        }
    } catch {}
}

$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($task) {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Removed Scheduled Task $TaskName."
} else {
    Write-Host "Scheduled Task $TaskName is not registered."
}

$PythonExe = Join-Path $WinAppDir "desktop\.venv\Scripts\python.exe"
if (Test-Path $PythonExe) {
    Push-Location $WinAppDir
    try {
        & $PythonExe -c "from winlock.hosts_blocker import HostsBlocker; HostsBlocker().unblock()"
    } finally {
        Pop-Location
    }
}
