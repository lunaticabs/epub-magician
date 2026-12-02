#!/usr/bin/env python3
"""Render PDF pages to PNG for PaddleOCR-VL.

Usage:
  python tools/render_pages.py --pdf ../xx.pdf --pages 1-75 --out pages --dpi 300
"""
from __future__ import annotations

import argparse
from pathlib import Path

import pymupdf


def parse_pages(spec: str) -> list[int]:
    pages: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            pages.extend(range(int(a), int(b) + 1))
        else:
            pages.append(int(part))
    return pages


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf", required=True)
    ap.add_argument("--pages", required=True)
    ap.add_argument("--out", default="pages")
    ap.add_argument("--dpi", type=int, default=300)
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open(args.pdf)
    total = doc.page_count
    for n in parse_pages(args.pages):
        if not 1 <= n <= total:
            raise SystemExit(f"page {n} out of range 1..{total}")
        target = out / f"p{n:03d}.png"
        if target.exists() and target.stat().st_size > 0:
            print(f"skip {target}", flush=True)
            continue
        pix = doc[n - 1].get_pixmap(dpi=args.dpi)
        tmp = target.with_name(target.stem + ".tmp.png")
        pix.save(tmp)
        tmp.replace(target)
        print(f"render {target} {pix.width}x{pix.height}", flush=True)


if __name__ == "__main__":
    main()
