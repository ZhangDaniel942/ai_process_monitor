"""Render the app icon from the in-app brand mark and build AppIcon.icns.

Run with the project venv, e.g. ``.venv/bin/python packaging/make_icon.py``.
The icon is drawn directly onto a transparent canvas, so no window server is
required and the rounded tile has no opaque background behind its corners.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from ai_monitor.widgets import draw_brand_mark  # noqa: E402

BUILD = ROOT / "build"
ICONSET = BUILD / "AppIcon.iconset"
CANVAS = 1024
CONTENT = 832  # Big Sur style: artwork sits inset inside the 1024 canvas

ICON_SIZES = {
    "icon_16x16.png": 16,
    "icon_16x16@2x.png": 32,
    "icon_32x32.png": 32,
    "icon_32x32@2x.png": 64,
    "icon_128x128.png": 128,
    "icon_128x128@2x.png": 256,
    "icon_256x256.png": 256,
    "icon_256x256@2x.png": 512,
    "icon_512x512.png": 512,
    "icon_512x512@2x.png": 1024,
}


def render_master() -> QImage:
    canvas = QImage(CANVAS, CANVAS, QImage.Format.Format_ARGB32_Premultiplied)
    canvas.fill(Qt.GlobalColor.transparent)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    offset = (CANVAS - CONTENT) // 2
    draw_brand_mark(painter, CONTENT, offset, offset)
    painter.end()
    return canvas


def main() -> None:
    BUILD.mkdir(parents=True, exist_ok=True)
    if ICONSET.exists():
        for stale in ICONSET.glob("*.png"):
            stale.unlink()
    ICONSET.mkdir(parents=True, exist_ok=True)
    master = render_master()
    master.save(str(BUILD / "AppIcon_1024.png"))

    for name, size in ICON_SIZES.items():
        scaled = master.scaled(
            size,
            size,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        scaled.save(str(ICONSET / name))

    icns_path = BUILD / "AppIcon.icns"
    subprocess.run(
        ["iconutil", "-c", "icns", str(ICONSET), "-o", str(icns_path)],
        check=True,
    )
    print(f"icon written: {icns_path}")


if __name__ == "__main__":
    main()
