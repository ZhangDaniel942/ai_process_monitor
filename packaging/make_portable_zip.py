"""Create the Windows portable ZIP with a stable top-level folder.

Usage:
    python packaging/make_portable_zip.py <source-dir> <output-zip> <top-level-folder>
"""

from __future__ import annotations

import stat
import sys
import zipfile
from pathlib import Path


def build_zip(source_dir: Path, output_zip: Path, top_name: str) -> None:
    if not source_dir.is_dir():
        raise SystemExit(f"error: source directory not found: {source_dir}")
    output_zip.parent.mkdir(parents=True, exist_ok=True)
    if output_zip.exists():
        output_zip.unlink()

    files = sorted(
        (path for path in source_dir.rglob("*") if path.is_file()),
        key=lambda path: path.relative_to(source_dir).as_posix().lower(),
    )
    with zipfile.ZipFile(output_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in files:
            relative = path.relative_to(source_dir).as_posix()
            arcname = f"{top_name}/{relative}"
            info = zipfile.ZipInfo.from_file(path, arcname)
            mode = path.stat().st_mode
            # Preserve basic read/write bits; Windows Explorer only relies on names.
            info.external_attr = (stat.S_IMODE(mode) | stat.S_IFREG) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            with path.open("rb") as source, archive.open(info, "w") as target:
                while True:
                    chunk = source.read(1024 * 1024)
                    if not chunk:
                        break
                    target.write(chunk)
    with zipfile.ZipFile(output_zip, "r") as archive:
        bad = archive.testzip()
        if bad is not None:
            raise SystemExit(f"error: zip integrity check failed at {bad}")


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        print(
            "usage: make_portable_zip.py <source-dir> <output-zip> <top-level-folder>",
            file=sys.stderr,
        )
        return 2
    build_zip(Path(argv[1]), Path(argv[2]), argv[3])
    print(f"portable zip written: {Path(argv[2])} ({Path(argv[2]).stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
