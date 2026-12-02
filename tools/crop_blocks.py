#!/usr/bin/env python3
"""Crop formula / table regions from the rendered page PNGs for visual QA.

For every `formula` block in the given chapters, crop its OCR source bbox from
pages/pNNN.png with padding and write an index.  Optionally also crop table
blocks.  The crops are meant to be inspected with an image viewer / an agent's
read_image tool and compared with the LaTeX/HTML stored in the IR.

Usage:
  python /path/to/tools/crop_blocks.py --ir ir --chapters ch05 ch06
"""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

from PIL import Image

ROOT = Path.cwd()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ir", default="ir")
    ap.add_argument("--chapters", nargs="+", default=["ch05", "ch06"])
    ap.add_argument("--kinds", nargs="+", default=["formula"])
    ap.add_argument("--pages", default="pages")
    ap.add_argument("--out", default="reports/proof/crops")
    ap.add_argument("--pad", type=int, default=24)
    args = ap.parse_args()

    ir = ROOT / args.ir
    out = ROOT / args.out
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)
    pages_dir = ROOT / args.pages

    index: list[dict] = []
    for cid in args.chapters:
        chapter = json.loads((ir / "chapters" / f"{cid}.json").read_text(encoding="utf-8"))
        for b in chapter["blocks"]:
            if b["type"] not in args.kinds:
                continue
            src = b.get("source") or {}
            page = src.get("ocr_page")
            bbox = src.get("bbox")
            if not page or not bbox:
                continue
            page_img = pages_dir / f"p{page:03d}.png"
            if not page_img.exists():
                continue
            img = Image.open(page_img)
            x0, y0, x1, y1 = [float(v) for v in bbox]
            x0 = max(0, int(x0) - args.pad)
            y0 = max(0, int(y0) - args.pad)
            x1 = min(img.width, int(x1) + args.pad)
            y1 = min(img.height, int(y1) + args.pad)
            crop = img.crop((x0, y0, x1, y1))
            name = f"{cid}-{b['id']}.png"
            crop.save(out / name)
            payload = {
                "chapter": cid,
                "block": b["id"],
                "type": b["type"],
                "page": page,
                "bbox": bbox,
                "crop": str((out / name).relative_to(ROOT)),
                "latex": b.get("latex"),
                "html": b.get("html"),
                "alt": b.get("alt"),
            }
            index.append(payload)

    (out / "index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(f"cropped {len(index)} blocks -> {out}")


if __name__ == "__main__":
    main()
