"""Render the app icon from the in-app brand mark for macOS and Windows.

Run with the project venv, e.g. ``.venv/bin/python packaging/make_icon.py``.
The icon is drawn directly onto a transparent canvas, so no window server is
required and the rounded tile has no opaque background behind its corners.
macOS gets ``build/AppIcon.icns`` through ``iconutil``; Windows gets a
multi-resolution ``build/AppIcon.ico`` written directly without extra tools or
dependencies.
"""

from __future__ import annotations

import struct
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
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)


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


def _scale(master: QImage, size: int) -> QImage:
    return master.scaled(
        size,
        size,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )


def _ico_bitmap(image: QImage) -> bytes:
    """Encode a 32-bit BGRA DIB entry for an ICO file (PNG-free for max compatibility)."""
    img = image.convertToFormat(QImage.Format.Format_ARGB32)
    width, height = img.width(), img.height()
    pixels = bytearray()
    mask_row_bytes = ((width + 31) // 32) * 4
    mask = bytearray()
    for y in range(height - 1, -1, -1):
        for x in range(width):
            pixel = int(img.pixel(x, y))
            alpha = (pixel >> 24) & 0xFF
            red = (pixel >> 16) & 0xFF
            green = (pixel >> 8) & 0xFF
            blue = pixel & 0xFF
            pixels.extend((blue, green, red, alpha))
    for y in range(height - 1, -1, -1):
        row = bytearray(mask_row_bytes)
        for x in range(width):
            alpha = int(img.pixel(x, y)) >> 24
            if (alpha & 0xFF) == 0:
                row[x // 8] |= 0x80 >> (x % 8)
        mask.extend(row)
    header = struct.pack(
        "<IiiHHIIiiII",
        40,                 # biSize
        width,
        height * 2,         # biHeight includes XOR + AND masks
        1,                  # biPlanes
        32,                 # biBitCount
        0,                  # biCompression = BI_RGB
        len(pixels) + len(mask),
        0, 0, 0, 0,
    )
    return header + bytes(pixels) + bytes(mask)


def write_ico(master: QImage, path: Path) -> None:
    entries: list[tuple[int, bytes]] = []
    for size in ICO_SIZES:
        entries.append((size, _ico_bitmap(_scale(master, size))))
    offset = 6 + 16 * len(entries)
    directory = [struct.pack("<HHH", 0, 1, len(entries))]
    payload = bytearray()
    for size, bitmap in entries:
        dimension = 0 if size >= 256 else size
        directory.append(struct.pack(
            "<BBBBHHII",
            dimension, dimension, 0, 0, 1, 32, len(bitmap), offset,
        ))
        payload.extend(bitmap)
        offset += len(bitmap)
    path.write_bytes(b"".join(directory) + bytes(payload))


def main() -> None:
    BUILD.mkdir(parents=True, exist_ok=True)
    if ICONSET.exists():
        for stale in ICONSET.glob("*.png"):
            stale.unlink()
    ICONSET.mkdir(parents=True, exist_ok=True)
    master = render_master()
    master.save(str(BUILD / "AppIcon_1024.png"))

    for name, size in ICON_SIZES.items():
        _scale(master, size).save(str(ICONSET / name))

    ico_path = BUILD / "AppIcon.ico"
    write_ico(master, ico_path)
    print(f"icon written: {ico_path}")

    if sys.platform == "darwin":
        icns_path = BUILD / "AppIcon.icns"
        subprocess.run(
            ["iconutil", "-c", "icns", str(ICONSET), "-o", str(icns_path)],
            check=True,
        )
        print(f"icon written: {icns_path}")


if __name__ == "__main__":
    main()
