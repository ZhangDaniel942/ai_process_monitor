# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec: build a standalone Windows (x64) application directory.

Usage from the project root (on Windows):

    .venv\Scripts\python.exe packaging\make_icon.py
    uv run --with pyinstaller pyinstaller --noconfirm --clean ^
        --workpath build\pyinstaller-windows --distpath dist\windows ^
        packaging\AIProcessMonitorWindows.spec

Output: dist\windows\AI Process Monitor\AI Process Monitor.exe
"""

import re
import tomllib
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent
APP_NAME = "AI Process Monitor"
VERSION = tomllib.loads(
    (ROOT / "pyproject.toml").read_text(encoding="utf-8")
)["project"]["version"]
ICON = ROOT / "build" / "AppIcon.ico"

# Windows file-version resource (shown by Explorer / Antivirus / uninstaller).
_numbers = [int(part) for part in re.findall(r"\d+", VERSION)[:4]]
while len(_numbers) < 4:
    _numbers.append(0)
_version_tuple = tuple(_numbers)
_version_text = ".".join(str(part) for part in _version_tuple[:3])
_version_file = ROOT / "build" / "windows_version_info.txt"
_version_file.parent.mkdir(parents=True, exist_ok=True)
_version_file.write_text(
    f"""VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={_version_tuple},
    prodvers={_version_tuple},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo(
      [
        StringTable(
          '040904B0',
          [
            StringStruct('CompanyName', 'AI Process Monitor'),
            StringStruct('FileDescription', 'AI Process Monitor'),
            StringStruct('FileVersion', '{_version_text}'),
            StringStruct('InternalName', 'AI Process Monitor'),
            StringStruct('OriginalFilename', 'AI Process Monitor.exe'),
            StringStruct('ProductName', 'AI Process Monitor'),
            StringStruct('ProductVersion', '{VERSION}'),
          ]
        )
      ]
    ),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
""",
    encoding="utf-8",
)

a = Analysis(
    [str(ROOT / "packaging" / "entry.py")],
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ICON),
    version=str(_version_file),
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name=APP_NAME,
)
