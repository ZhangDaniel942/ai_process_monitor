#!/usr/bin/env bash
# Package a built .app bundle into release artifacts.
#
# Usage:  ./packaging/package_release.sh [version]
# Output: dist/release/AI-Process-Monitor-v<version>-macOS-<arch>.dmg
#         dist/release/AI-Process-Monitor-v<version>-macOS-<arch>.zip
#         dist/release/SHA256SUMS
set -euo pipefail
cd "$(dirname "$0")/.."

APP="dist/AI Process Monitor.app"
OUT="dist/release"

if [ ! -d "$APP" ]; then
  echo "error: $APP not found. Run ./packaging/build_app.sh first." >&2
  exit 1
fi

read_version() {
  .venv/bin/python - <<'PY'
import tomllib
from pathlib import Path
print(tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))["project"]["version"])
PY
}

VERSION="${1:-$(read_version)}"
if ! [[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+([.-][0-9A-Za-z.-]+)?$ ]]; then
  echo "error: invalid version '$VERSION'" >&2
  exit 1
fi
ARCH="$(uname -m)"
PLIST_VERSION="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$APP/Contents/Info.plist")"
if [ "$PLIST_VERSION" != "$VERSION" ]; then
  echo "error: app bundle version ($PLIST_VERSION) does not match $VERSION; run ./packaging/build_app.sh" >&2
  exit 1
fi

echo "==> Verifying code signature"
codesign --verify --deep --strict "$APP"

DMG_NAME="AI-Process-Monitor-v${VERSION}-macOS-${ARCH}.dmg"
ZIP_NAME="AI-Process-Monitor-v${VERSION}-macOS-${ARCH}.zip"
mkdir -p "$OUT"
rm -f "$OUT/$DMG_NAME" "$OUT/$ZIP_NAME" "$OUT/SHA256SUMS"

STAGE="$(mktemp -d "${TMPDIR:-/tmp}/ai-process-monitor-dmg.XXXXXX")"
trap 'rm -rf "$STAGE"' EXIT
ditto "$APP" "$STAGE/AI Process Monitor.app"
ln -s /Applications "$STAGE/Applications"

echo "==> Creating $ZIP_NAME"
ditto -c -k --keepParent "$APP" "$OUT/$ZIP_NAME"

echo "==> Creating $DMG_NAME"
hdiutil create \
  -volname "AI Process Monitor" \
  -srcfolder "$STAGE" \
  -ov -format UDZO \
  "$OUT/$DMG_NAME" >/dev/null

echo "==> Writing and verifying SHA256SUMS"
(
  cd "$OUT"
  shasum -a 256 "$DMG_NAME" "$ZIP_NAME" > SHA256SUMS
  shasum -a 256 -c SHA256SUMS
)
unzip -tq "$OUT/$ZIP_NAME" >/dev/null
hdiutil verify "$OUT/$DMG_NAME" >/dev/null

echo
echo "Release artifacts:"
ls -lh "$OUT/$DMG_NAME" "$OUT/$ZIP_NAME" "$OUT/SHA256SUMS"
