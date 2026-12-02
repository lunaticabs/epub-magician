#!/usr/bin/env python3
"""Combine the individual QA reports into reports/qa.json (方案 §4.2)."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path.cwd()


def load(name: str) -> dict:
    p = ROOT / "reports" / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def main() -> None:
    ir = load("qa_ir.json")
    render = load("render.json")
    epub = load("qa_epub.json")
    build = load("ir_build.json")
    diff = load("text_diff.json")

    resolved_markers = build.get("unmatched_markers", [])

    ok = (
        bool(ir.get("ok", False))
        and bool(epub.get("ok", False))
        and not render.get("math_fallbacks")
        and not render.get("overrides_unmatched")
    )
    book_path = ROOT / "ir" / "book.json"
    book = json.loads(book_path.read_text(encoding="utf-8")) if book_path.exists() else {}
    book_meta = book.get("book", {})
    scope = book_meta.get("title", "")
    if book_meta.get("description"):
        scope = f"{scope}：{book_meta['description']}" if scope else book_meta["description"]

    report = {
        "ok": ok,
        "scope": scope,
        "ir": ir,
        "render": render,
        "epub": epub,
        "build": {
            "chapters": build.get("chapters", []),
            "warnings": build.get("warnings", []),
            "unmatched_markers_in_base_ir": resolved_markers,
            "note": "基础 IR 保留 OCR 原始标记；上述 unmatched marker 已在 render 阶段由 overrides 处理。",
        },
        "text_diff": {
            k: {"ratio": v.get("ratio"), "ocr_chars": v.get("ocr_chars"), "ref_chars": v.get("ref_chars")}
            for k, v in diff.items()
        },
    }
    out = ROOT / "reports" / "qa.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"wrote {out} ok={ok}", flush=True)


if __name__ == "__main__":
    main()
