$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Host "Creating .venv and installing the Python packages..."
    py -3 -m venv (Join-Path $root ".venv")
    & $python -m pip install -r (Join-Path $root "requirements.txt")
    Write-Host "Installing browser support (Playwright + Chromium) for the Google Analytics and browser tests..."
    & $python -m pip install -r (Join-Path $root "requirements-browser.txt")
    & $python -m playwright install chromium
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Chromium did not finish installing. You can retry from the dashboard with the 'Install browser support' button."
    }
}

if (-not (Test-Path (Join-Path $root ".tools\k6\k6.exe"))) {
    Write-Host "k6.exe is not in .tools\k6. The dashboard still opens, and the built-in engine can run a small smoke test."
    Write-Host "Install k6 with: .\scripts\install-k6.ps1"
}

Write-Host "Starting Local Load Lab. The window prints the exact localhost address, normally http://127.0.0.1:8765"
Write-Host "Press Ctrl+C here to stop the dashboard. An active test stops with it and keeps a partial report."
& $python -m loadlab --open
