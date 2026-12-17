<#
.SYNOPSIS
    First-time setup and dependency sync for Amadeus on Windows 11.
#>
[CmdletBinding()]
param(
    [switch]$SkipKeyTest,
    [switch]$KeysFromEnv,
    [switch]$SkipSync
)

$ErrorActionPreference = 'Stop'
$WinAppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $WinAppDir
$KeysFile = Join-Path $WinAppDir "keys.env"

function Write-Section([string]$Text) {
    Write-Host ""
    Write-Host "=== $Text ===" -ForegroundColor Cyan
}

function Test-GeminiKey([string]$Key) {
    try {
        $resp = Invoke-WebRequest -Uri "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1" -Headers @{ "x-goog-api-key" = $Key } -TimeoutSec 15 -UseBasicParsing
        return ($resp.StatusCode -eq 200)
    } catch {
        return $false
    }
}

function Test-FishKey([string]$Key) {
    try {
        $resp = Invoke-WebRequest -Uri "https://api.fish.audio/model?page_size=1" -Headers @{ Authorization = "Bearer $Key" } -TimeoutSec 15 -UseBasicParsing
        return ($resp.StatusCode -eq 200)
    } catch {
        return $false
    }
}

function Read-SecretPlain([string]$PromptText) {
    $sec = Read-Host -Prompt $PromptText -AsSecureString
    $ptr = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
    try {
        return [System.Runtime.InteropServices.Marshal]::PtrToStringAuto($ptr)
    } finally {
        [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr)
    }
}

Write-Section "Checking toolchain"
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Installing uv..."
    irm https://astral.sh/uv/install.ps1 | iex
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}
Write-Host ("uv: " + (uv --version))

if (-not $SkipSync) {
    Write-Section "Syncing Python environments"
    $syncTargets = @(
        @{ Name = "core"; Dir = $RepoRoot; Args = @("sync", "--group", "dev") },
        @{ Name = "desktop"; Dir = (Join-Path $WinAppDir "desktop"); Args = @("sync", "--group", "dev") }
    )
    $olvCandidate = if ($env:AMADEUS_OLV_DIR) { $env:AMADEUS_OLV_DIR } elseif (Test-Path (Join-Path $RepoRoot "olv")) { Join-Path $RepoRoot "olv" } else { Join-Path (Split-Path -Parent $RepoRoot) "Open-LLM-VTuber" }
    if ($olvCandidate -and (Test-Path (Join-Path $olvCandidate "pyproject.toml"))) {
        $syncTargets += @{ Name = "olv"; Dir = $olvCandidate; Args = @("sync") }
    }
    foreach ($t in $syncTargets) {
        $dir = $t.Dir
        if (Test-Path (Join-Path $dir "pyproject.toml")) {
            Write-Host "-- Syncing $($t.Name)..."
            Push-Location $dir
            try {
                & uv @($t.Args)
                if ($LASTEXITCODE -ne 0) { throw "uv sync failed in $dir" }
            } finally {
                Pop-Location
            }
        }
    }
}

Write-Section "API Keys (stored locally in keys.env)"
$haveKeys = $false
if (Test-Path $KeysFile) {
    $raw = Get-Content $KeysFile -Raw
    if ($raw -match '(?m)^GEMINI_API_KEY=.+' -and $raw -match '(?m)^FISH_API_KEY=.+') {
        $haveKeys = $true
    }
}

$needNewKeys = $true
if ($haveKeys -and -not $KeysFromEnv) {
    $keep = Read-Host "Keep existing API keys in keys.env? [Y/n]"
    if ($keep -notmatch '^[Nn]') {
        $needNewKeys = $false
    }
}

if ($needNewKeys) {
    if ($KeysFromEnv) {
        $geminiKey = $env:GEMINI_API_KEY
        $fishKey = $env:FISH_API_KEY
        if (-not $geminiKey -or -not $fishKey) {
            throw "-KeysFromEnv requires GEMINI_API_KEY and FISH_API_KEY environment variables."
        }
        if (-not $SkipKeyTest) {
            if (-not (Test-GeminiKey $geminiKey)) { throw "Gemini API key check failed." }
            if (-not (Test-FishKey $fishKey)) { throw "Fish Audio API key check failed." }
        }
    } else {
        while ($true) {
            Write-Host "Google AI Studio (Gemini API): https://aistudio.google.com/api-keys"
            $geminiKey = (Read-SecretPlain "Gemini API key").Trim()
            if (-not $geminiKey) { Write-Host "(empty, try again)"; continue }
            if ($SkipKeyTest -or (Test-GeminiKey $geminiKey)) {
                if (-not $SkipKeyTest) { Write-Host "  Gemini key OK." -ForegroundColor Green }
                break
            }
            Write-Host "  Gemini key test failed. Try again." -ForegroundColor Yellow
        }
        while ($true) {
            Write-Host "Fish Audio (Kurisu voice): https://fish.audio/app/api-keys"
            $fishKey = (Read-SecretPlain "Fish Audio API key").Trim()
            if (-not $fishKey) { Write-Host "(empty, try again)"; continue }
            if ($SkipKeyTest -or (Test-FishKey $fishKey)) {
                if (-not $SkipKeyTest) { Write-Host "  Fish Audio key OK." -ForegroundColor Green }
                break
            }
            Write-Host "  Fish Audio key test failed. Try again." -ForegroundColor Yellow
        }
    }
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($KeysFile, "GEMINI_API_KEY=$geminiKey`nFISH_API_KEY=$fishKey`n", $utf8NoBom)
    Write-Host "Saved keys to $KeysFile"
}

Write-Section "Verifying core configuration"
Push-Location $RepoRoot
try {
    uv run amadeus check-config
} finally {
    Pop-Location
}

Write-Host ""
Write-Host "Setup complete! Launch Amadeus with .\Start-Amadeus.bat (or .\start-cli.ps1 for Edge app mode)." -ForegroundColor Green
