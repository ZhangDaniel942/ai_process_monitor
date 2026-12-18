#!/usr/bin/env bash
# Build a standalone macOS .app bundle for Daniel AI Process Monitor.
#
# Usage:  ./packaging/build_app.sh
# Output: dist/Daniel AI Process Monitor.app
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -x .venv/bin/python ]; then
  echo "error: .venv not found. Run 'uv sync' first." >&2
  exit 1
fi

echo "==> Rendering app icon"
.venv/bin/python packaging/make_icon.py

echo "==> Cleaning previous build output"
rm -rf "build/pyinstaller" "dist/Daniel AI Process Monitor.app"

echo "==> Running PyInstaller"
uv run --with pyinstaller pyinstaller --noconfirm --clean \
  --workpath build/pyinstaller \
  --distpath dist \
  packaging/DanielAIProcessMonitor.spec

echo
echo "Built: $(pwd)/dist/Daniel AI Process Monitor.app"
echo "Install: cp -R \"dist/Daniel AI Process Monitor.app\" /Applications/"
