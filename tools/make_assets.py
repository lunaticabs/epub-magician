#!/usr/bin/env python3
"""Build cover/figure assets and assets/manifest.json.

Usage:
  python /path/to/tools/make_assets.py \
      --pdf /path/to/book.pdf \
      --chapters chapters.yaml --assets assets
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
from pathlib import Path

import pymupdf
import yaml
from PIL import Image, ImageChops

ROOT = Path.cwd()


def make_cover(pdf: Path, out: Path) -> dict:
    doc = pymupdf.open(pdf)
    pix = doc[0].get_pixmap(dpi=300)
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    # Keep the cover tall enough for modern readers, small enough for EPUB.
    target_h = 1600
    if img.height != target_h:
        img = img.resize((round(img.width * target_h / img.height), target_h), Image.LANCZOS)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, "JPEG", quality=90, optimize=True)
    return {
        "id": "cover",
        "path": str(out.relative_to(ROOT)),
        "media_type": "image/jpeg",
        "alt": "封面",
        "width": img.width,
        "height": img.height,
    }


def render_latex_svg(tex_path: Path, out: Path) -> None:
    """Compile a standalone XeLaTeX formula and convert the PDF to self-contained SVG."""
    xelatex = shutil.which("xelatex")
    dvisvgm = shutil.which("dvisvgm")
    if not xelatex or not dvisvgm:
        raise SystemExit("xelatex and dvisvgm are required for formula assets")
    tmp = ROOT / "build" / "latex_tmp"
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True, exist_ok=True)
    tex_copy = tmp / "formula.tex"
    shutil.copy2(tex_path, tex_copy)
    proc = subprocess.run(
        [xelatex, "-interaction=nonstopmode", "-halt-on-error", "formula.tex"],
        cwd=tmp,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        print((proc.stdout or "")[-4000:], flush=True)
        print((proc.stderr or "")[-2000:], flush=True)
        raise SystemExit(f"xelatex failed for {tex_path}")
    pdf = tmp / "formula.pdf"
    if not pdf.exists():
        raise SystemExit(f"xelatex did not produce a PDF for {tex_path}")
    out.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [dvisvgm, "--pdf", "--no-fonts", "--scale=2.8", str(pdf), "-o", str(out)],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        print((proc.stdout or "")[-2000:], flush=True)
        print((proc.stderr or "")[-2000:], flush=True)
        raise SystemExit(f"dvisvgm failed for {tex_path}")
    shutil.rmtree(tmp, ignore_errors=True)


def trim_white(img: Image.Image, padding: int = 16) -> Image.Image:
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    bg = Image.new(img.mode, img.size, (255, 255, 255))
    diff = ImageChops.difference(img, bg)
    bbox = diff.getbbox()
    if bbox:
        img = img.crop(bbox)
    canvas = Image.new("RGB", (img.width + padding * 2, img.height + padding * 2), "white")
    canvas.paste(img, (padding, padding))
    return canvas


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf", required=True)
    ap.add_argument("--chapters", default="chapters.yaml")
    ap.add_argument("--assets", default="assets")
    args = ap.parse_args()

    assets_dir = ROOT / args.assets
    assets_dir.mkdir(parents=True, exist_ok=True)
    cfg = yaml.safe_load((ROOT / args.chapters).read_text(encoding="utf-8"))

    manifest = {"assets": [make_cover(ROOT / args.pdf, assets_dir / "cover.jpg")]}

    for fig in cfg.get("figures", []) or []:
        if fig.get("kind"):
            # Native HTML/CSS diagrams (e.g. workday) need no image asset.
            continue
        if fig.get("latex_file"):
            name = fig["id"].replace("-", "_") + ".svg"
            out = assets_dir / name
            render_latex_svg(ROOT / fig["latex_file"], out)
            manifest["assets"].append(
                {
                    "id": fig["id"],
                    "path": str(out.relative_to(ROOT)),
                    "media_type": "image/svg+xml",
                    "alt": fig.get("alt", ""),
                }
            )
            print(f"formula {fig['id']} -> {out} ({out.stat().st_size} bytes)", flush=True)
            continue
        page = int(fig["page"])
        src = ROOT / "pages" / f"p{page:03d}.png"
        if not src.exists():
            raise SystemExit(f"missing page image: {src}")
        img = Image.open(src)
        crop = fig.get("crop")
        if crop:
            img = img.crop(tuple(int(x) for x in crop))
        img = trim_white(img)
        name = fig["id"].replace("-", "_") + ".png"
        out = assets_dir / name
        img.save(out, "PNG", optimize=True)
        manifest["assets"].append(
            {
                "id": fig["id"],
                "path": str(out.relative_to(ROOT)),
                "media_type": "image/png",
                "alt": fig.get("alt", ""),
                "width": img.width,
                "height": img.height,
            }
        )
        print(f"figure {fig['id']} -> {out} {img.width}x{img.height}", flush=True)

    (assets_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(f"wrote {assets_dir / 'manifest.json'} ({len(manifest['assets'])} assets)", flush=True)


if __name__ == "__main__":
    main()
