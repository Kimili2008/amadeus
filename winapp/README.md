# Amadeus for Windows 11 (`winapp/`)

Windows 11 desktop shell and system-lock daemon for Amadeus, designed symmetrically alongside `macapp/` and sharing the local HTML/CSS/font UI assets in `../macapp/Resources/ui/`.

## Components

- `desktop/`: WebView2 (`pywebview`) main window + Settings / Quick Menu / Study Lock auxiliary windows, system tray (`pystray`), managed OLV + Core process supervisor, Core SSE client, ICS calendar snapshot sync, Win32 layered screen-dimming overlay, and sanitized diagnostics zip exporter.
- `winlock/`: Elevated loopback HTTP daemon (`127.0.0.1:12397`) that enforces study/sleep locks via fenced Windows `hosts` entries (`0.0.0.0` / `::`), optional distracting-process termination, and automatic midnight-to-06:00 sleep-lock handover.
- `../macapp/Resources/ui/`: Shared amber-LCD HTML/CSS/font UI (`bridge.js` routes commands via `window.pywebview.api.send` when `?host=win11` or `window.pywebview` is active; `lock_card.html` serves the study lock confirmation card).
- PowerShell & batch launchers: `setup-win11.ps1`, `start-amadeus.ps1`, `stop-amadeus.ps1`, `start-cli.ps1`, `create-shortcut.ps1`, `Start-Amadeus.bat`.

## Prerequisites

- Windows 11 with Microsoft Edge WebView2 Runtime (preinstalled on Windows 11)
- Python 3.11 or 3.12 (for `desktop/` dependencies such as `pywebview` / `pythonnet`) and `uv`
- A local Open-LLM-VTuber checkout (set `AMADEUS_OLV_DIR` or place it at `../Open-LLM-VTuber` or `./olv`)

## Setup & Launch

```powershell
cd winapp
.\setup-win11.ps1
.\Start-Amadeus.bat
```

To launch Core + OLV without WebView2 (opens Edge `--app` mode instead):

```powershell
.\start-cli.ps1
```

## Study / Sleep Lock Service (Optional, Administrator)

Run from an Administrator PowerShell prompt:

```powershell
cd winapp\winlock
.\install-lock-service.ps1
```

To remove the scheduled task and restore `hosts`:

```powershell
.\uninstall-lock-service.ps1
```

## Tests

```powershell
# Desktop shell unit tests (from repo root)
uv run --project winapp/desktop --group dev pytest winapp/desktop/tests

# WinLock unit & integration tests (never modifies real system hosts)
$env:PYTHONPATH = "$PWD\winapp"
uv run --project winapp/desktop --group dev pytest winapp/winlock/tests
```

## Private Assets & Secrets

- Never commit `winapp/keys.env`, `winapp/desktop/data/`, `winapp/winlock/data/`, `winapp/logs/`, or copyrighted Live2D/audio/logo assets.
- When no custom `.ico`/logo image is present under the shared UI directory, the desktop shell falls back to a generated amber tray icon.
