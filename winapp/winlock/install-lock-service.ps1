<#
.SYNOPSIS
    Installs and starts the AmadeusWinLock elevated Scheduled Task (requires Administrator).
#>
[CmdletBinding()]
param(
    [switch]$KillApps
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
$PythonW = Join-Path $WinAppDir "desktop\.venv\Scripts\pythonw.exe"
$PythonExe = Join-Path $WinAppDir "desktop\.venv\Scripts\python.exe"
if (-not (Test-Path $PythonW)) {
    if (Test-Path $PythonExe) {
        $PythonW = $PythonExe
    } else {
        Write-Error "Desktop virtualenv not found at $WinAppDir\desktop\.venv. Run ..\setup-win11.ps1 first."
        exit 1
    }
}

$TaskName = "AmadeusWinLock"
$ArgsList = "-m winlock.daemon"
if ($KillApps) { $ArgsList += " --kill-apps" }

$Action = New-ScheduledTaskAction -Execute $PythonW -Argument $ArgsList -WorkingDirectory $WinAppDir
$Trigger = New-ScheduledTaskTrigger -AtLogOn
$Principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Highest
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Days 0) -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Principal $Principal -Settings $Settings -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName
Start-Sleep -Seconds 2

try {
    $st = Invoke-RestMethod -Uri "http://127.0.0.1:12397/status" -TimeoutSec 3
    Write-Host "AmadeusWinLock installed and running (admin=$($st.admin), pid=$($st.pid))." -ForegroundColor Green
} catch {
    Write-Warning "Task registered and started, but http://127.0.0.1:12397/status did not respond yet."
}
