# Package the built Windows application directory into release artifacts.
#
# Usage (from the project root on Windows):
#   pwsh -NoProfile -File packaging\package_release.ps1 [-Version 0.8.0]
# Output:
#   dist\release\AI-Process-Monitor-v<version>-Windows-x64-portable.zip
#   dist\release\AI-Process-Monitor-v<version>-Windows-x64-setup.exe
#
# The unified SHA256SUMS is produced by the release job after collecting the
# macOS and Windows artifacts.
param(
  [string]$Version = ""
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
  throw ".venv not found. Run 'uv sync' first."
}

$pyprojectVersion = (& $python -c "import tomllib, pathlib; print(tomllib.loads(pathlib.Path('pyproject.toml').read_text(encoding='utf-8'))['project']['version'])" | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or -not $pyprojectVersion) {
  throw "Unable to read version from pyproject.toml"
}
if (-not $Version) {
  $Version = $pyprojectVersion
}
if ($Version -ne $pyprojectVersion) {
  throw "Version '$Version' does not match pyproject.toml ($pyprojectVersion)"
}
if ($Version -notmatch '^[0-9]+\.[0-9]+\.[0-9]+([.-][0-9A-Za-z.-]+)?$') {
  throw "Invalid version '$Version'"
}

$appDir = Join-Path $root "dist\windows\AI Process Monitor"
$exe = Join-Path $appDir "AI Process Monitor.exe"
if (-not (Test-Path -LiteralPath $exe)) {
  throw "$exe not found. Run packaging\build_windows.ps1 first."
}

$outDir = Join-Path $root "dist\release"
New-Item -ItemType Directory -Force -Path $outDir | Out-Null

$zipName = "AI-Process-Monitor-v${Version}-Windows-x64-portable.zip"
$setupName = "AI-Process-Monitor-v${Version}-Windows-x64-setup.exe"
$zipPath = Join-Path $outDir $zipName
$setupPath = Join-Path $outDir $setupName
if (Test-Path -LiteralPath $zipPath) { Remove-Item -Force -LiteralPath $zipPath }
if (Test-Path -LiteralPath $setupPath) { Remove-Item -Force -LiteralPath $setupPath }

Write-Host "==> Creating $zipName"
& $python "packaging\make_portable_zip.py" $appDir $zipPath "AI Process Monitor"
if ($LASTEXITCODE -ne 0) { throw "Portable ZIP creation failed with exit code $LASTEXITCODE" }

$makensis = $null
$cmd = Get-Command "makensis.exe" -ErrorAction SilentlyContinue
if ($cmd) { $makensis = $cmd.Source }
if (-not $makensis) {
  $candidates = @(
    "${env:ProgramFiles(x86)}\NSIS\makensis.exe",
    "$env:ProgramFiles\NSIS\makensis.exe"
  )
  foreach ($candidate in $candidates) {
    if ($candidate -and (Test-Path -LiteralPath $candidate)) {
      $makensis = $candidate
      break
    }
  }
}
if (-not $makensis) {
  throw "makensis.exe not found. Install NSIS 3.x (for example: choco install nsis -y --no-progress)."
}

Write-Host "==> Building $setupName with NSIS"
& $makensis "/DAPP_VERSION=$Version" "/DSOURCE_DIR=$appDir" "/DOUT_FILE=$setupPath" "packaging\windows_installer.nsi"
if ($LASTEXITCODE -ne 0) { throw "NSIS failed with exit code $LASTEXITCODE" }
if (-not (Test-Path -LiteralPath $setupPath)) {
  throw "Installer was not created: $setupPath"
}

Write-Host ""
Write-Host "Release artifacts:"
Get-Item -LiteralPath $zipPath, $setupPath | Format-Table Name, @{Name = "SizeMB"; Expression = { "{0:N2}" -f ($_.Length / 1MB) } } -AutoSize
