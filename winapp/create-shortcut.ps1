<#
.SYNOPSIS
    Create Amadeus.lnk shortcuts (with Amadeus icon, no console window) in Amadeus-win11 and Start Menu.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$WinAppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $WinAppDir
$ScriptPath = Join-Path $WinAppDir "start-amadeus.ps1"
$IconPath = Join-Path $RepoRoot "macapp\Resources\ui\amadeus.ico"
$StartMenuDir = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs"
$Targets = @(
    (Join-Path $WinAppDir "Amadeus.lnk"),
    (Join-Path $StartMenuDir "Amadeus.lnk")
)

$wsh = New-Object -ComObject WScript.Shell
foreach ($lnkPath in $Targets) {
    $parent = Split-Path -Parent $lnkPath
    if (-not (Test-Path $parent)) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }
    $sc = $wsh.CreateShortcut($lnkPath)
    $sc.TargetPath = "powershell.exe"
    $sc.Arguments = "-WindowStyle Hidden -NoProfile -ExecutionPolicy Bypass -File `"$ScriptPath`""
    $sc.WorkingDirectory = $WinAppDir
    if (Test-Path $IconPath) {
        $sc.IconLocation = "$IconPath,0"
    }
    $sc.Description = "Amadeus Desktop Companion"
    $sc.Save()
    Write-Host "Created shortcut: $lnkPath"
}
