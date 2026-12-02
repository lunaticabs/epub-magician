#!/usr/bin/env python3
"""Run PaddleOCR-VL (MLX/Metal backend) over rendered page images.

The VL server must already be running, e.g.:

  mlx_vlm.server --model ~/.ocr-bench/models/PaddleOCR-VL-1.6 \
      --host 127.0.0.1 --port 8080 --max-num-seqs 4

Set OCR_BENCH to the directory that holds models/, paddlex/ and the OCR
virtualenv; it defaults to ./.ocr-bench.  OCR_SERVER_URL and OCR_MODEL_DIR
override the server and model paths.  Install the OCR stack with
``uv sync --extra ocr`` (PaddlePaddle, PaddleX, PaddleOCR); the MLX server is
started separately with ``uv run --with mlx-vlm``.

Usage:
  python tools/run_ocr.py --pages 1-75 --out ocr
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

# PaddleX cache must be writable; keep it outside the book project.
ROOT = Path.cwd()
OCR_BENCH = Path(os.environ.get("OCR_BENCH", ROOT / ".ocr-bench")).expanduser()
os.environ.setdefault("PADDLE_PDX_CACHE_HOME", str(OCR_BENCH / "paddlex"))
os.environ.setdefault("XDG_CACHE_HOME", str(OCR_BENCH / "xdg-cache"))

from paddleocr import PaddleOCRVL  # noqa: E402

MODEL_DIR = Path(
    os.environ.get("OCR_MODEL_DIR", OCR_BENCH / "models" / "PaddleOCR-VL-1.6")
).expanduser()
SERVER_URL = os.environ.get("OCR_SERVER_URL", "http://127.0.0.1:8080/v1")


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


def valid_result(path: Path) -> bool:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return bool(d.get("res", {}).get("parsing_res_list"))
    except Exception:
        return False


def save_result(res, out: Path, md_dir: Path) -> None:
    d = res.json if hasattr(res, "json") else res
    page = Path(d["res"]["input_path"]).stem  # p001
    target = out / f"{page}.json"
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(target)

    # Markdown is only for human QA/diff; the build consumes JSON.
    markdown = None
    for attr in ("markdown", "md"):
        value = getattr(res, attr, None)
        if isinstance(value, str) and value.strip():
            markdown = value
            break
    if markdown:
        md_dir.mkdir(parents=True, exist_ok=True)
        (md_dir / f"{page}.md").write_text(markdown, encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pages", default="1-75")
    ap.add_argument("--out", default="ocr")
    ap.add_argument("--pages-dir", default="pages")
    ap.add_argument("--chunk", type=int, default=6)
    ap.add_argument("--concurrency", type=int, default=16)
    ap.add_argument("--max-new-tokens", type=int, default=None)
    ap.add_argument("--server-url", default=SERVER_URL)
    ap.add_argument("--model-dir", default=str(MODEL_DIR))
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    out = ROOT / args.out
    out.mkdir(parents=True, exist_ok=True)
    md_dir = out / "md"
    pages_dir = ROOT / args.pages_dir

    wanted = parse_pages(args.pages)
    todo: list[Path] = []
    for n in wanted:
        img = pages_dir / f"p{n:03d}.png"
        if not img.exists():
            raise SystemExit(f"missing image: {img}")
        j = out / f"p{n:03d}.json"
        if not args.force and valid_result(j):
            continue
        todo.append(img)

    print(f"total={len(wanted)} todo={len(todo)}", flush=True)
    if not todo:
        return

    pipeline = PaddleOCRVL(
        vl_rec_backend="mlx-vlm-server",
        vl_rec_server_url=args.server_url,
        vl_rec_api_model_name=args.model_dir,
        vl_rec_max_concurrency=args.concurrency,
        use_doc_orientation_classify=False,
        use_doc_unwarping=False,
        use_layout_detection=True,
        use_chart_recognition=False,
        use_seal_recognition=False,
        use_ocr_for_image_block=False,
        format_block_content=False,
        merge_layout_blocks=True,
        use_queues=True,
    )

    t_all = time.time()
    done = 0
    for i in range(0, len(todo), args.chunk):
        chunk = todo[i : i + args.chunk]
        t0 = time.time()
        results = pipeline.predict([str(p) for p in chunk])
        got: set[str] = set()
        for res in results:
            save_result(res, out, md_dir)
            got.add(Path(res.json["res"]["input_path"]).stem)
        missing = [p.stem for p in chunk if p.stem not in got]
        if missing:
            raise SystemExit(f"no result for: {missing}")
        done += len(chunk)
        dt = time.time() - t0
        print(
            f"[{done}/{len(todo)}] {chunk[0].stem}..{chunk[-1].stem} "
            f"{dt:.1f}s ({dt / len(chunk):.1f}s/page) elapsed={time.time() - t_all:.0f}s",
            flush=True,
        )

    print(f"done {done} pages in {time.time() - t_all:.0f}s", flush=True)


if __name__ == "__main__":
    sys.exit(main())
