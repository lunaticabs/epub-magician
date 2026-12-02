#!/usr/bin/env python3
"""Pack build/ into an EPUB 3 file with an uncompressed first mimetype entry.

Usage (from the book project directory):
  python /path/to/tools/pack_epub.py --build build --out dist/book.epub
"""
from __future__ import annotations

import argparse
import zipfile
from pathlib import Path

ROOT = Path.cwd()

CONTAINER = """<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", default="build")
    ap.add_argument("--out", default="dist/book.epub")
    args = ap.parse_args()

    build = ROOT / args.build
    oebps = build / "OEBPS"
    if not (oebps / "content.opf").exists():
        raise SystemExit(f"missing {oebps / 'content.opf'}; run render_xhtml.py first")

    (build / "META-INF").mkdir(parents=True, exist_ok=True)
    (build / "mimetype").write_bytes(b"application/epub+zip")
    (build / "META-INF" / "container.xml").write_text(CONTAINER, encoding="utf-8")

    out = ROOT / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()

    files: list[Path] = []
    for p in sorted(oebps.rglob("*")):
        if p.is_file():
            files.append(p)
    files.sort(key=lambda p: p.relative_to(oebps).as_posix())

    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        info = zipfile.ZipInfo("mimetype")
        info.compress_type = zipfile.ZIP_STORED
        info.external_attr = 0o644 << 16
        zf.writestr(info, b"application/epub+zip")
        zf.write(build / "META-INF" / "container.xml", "META-INF/container.xml")
        for p in files:
            zf.write(p, "OEBPS/" + p.relative_to(oebps).as_posix())

    print(f"wrote {out} ({out.stat().st_size / 1024:.1f} KiB, {len(files) + 2} entries)", flush=True)


if __name__ == "__main__":
    main()
