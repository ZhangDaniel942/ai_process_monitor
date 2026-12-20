# Build a standalone Windows (x64) application directory for AI Process Monitor.
#
# Usage (from the project root on Windows):
#   pwsh -NoProfile -File packaging\build_windows.ps1
# Output:
#   dist\windows\AI Process Monitor\AI Process Monitor.exe
$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
  throw ".venv not found. Run 'uv sync' first."
}

Write-Host "==> Rendering app icon"
& $python "packaging\make_icon.py"
if ($LASTEXITCODE -ne 0) { throw "make_icon.py failed with exit code $LASTEXITCODE" }

Write-Host "==> Cleaning previous build output"
Remove-Item -Recurse -Force "build\pyinstaller-windows", "dist\windows" -ErrorAction SilentlyContinue

Write-Host "==> Running PyInstaller"
uv run --with pyinstaller pyinstaller --noconfirm --clean `
  --workpath "build\pyinstaller-windows" `
  --distpath "dist\windows" `
  "packaging\AIProcessMonitorWindows.spec"
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE" }

$exe = Join-Path $root "dist\windows\AI Process Monitor\AI Process Monitor.exe"
if (-not (Test-Path $exe)) {
  throw "Expected executable was not created: $exe"
}

Write-Host ""
Write-Host "Built: $exe"
