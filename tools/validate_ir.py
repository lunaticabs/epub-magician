#!/usr/bin/env python3
"""Validate the Book IR against the schema and the structural invariants in 方案 §12."""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path.cwd()


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ir", default="ir")
    ap.add_argument("--schema", default=str(Path(__file__).resolve().parent.parent / "schema" / "book-ir.schema.json"))
    ap.add_argument("--out", default="reports/qa_ir.json")
    args = ap.parse_args()

    ir = ROOT / args.ir
    schema = load(ROOT / args.schema)
    book = load(ir / "book.json")

    errors: list[str] = []
    warnings: list[str] = []

    v = Draft202012Validator(schema)
    for e in sorted(v.iter_errors(book), key=lambda e: list(e.path)):
        errors.append(f"book.json: {list(e.path)}: {e.message}")

    chapter_schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$defs": schema["$defs"],
        "$ref": "#/$defs/chapter",
    }
    cv = Draft202012Validator(chapter_schema)

    all_block_ids: Counter[str] = Counter()
    all_note_ids: Counter[str] = Counter()
    page_anchors: Counter[str] = Counter()
    stats = {"chapters": [], "blocks": 0, "notes": 0, "note_refs": 0, "pagebreaks": 0}

    spine_ids = set(book.get("spine", []))
    chapter_ids = {c["id"] for c in book["chapters"]}
    for missing in ({"cover", "title", "toc"} | chapter_ids) - spine_ids:
        errors.append(f"spine missing {missing}")
    for c in book["chapters"]:
        if not (ir / c["file"]).exists():
            errors.append(f"chapter file missing: {c['file']}")

    assets = {a["id"] for a in book.get("assets", [])}
    for a in book.get("assets", []):
        if not (ROOT / a["path"]).exists():
            errors.append(f"asset file missing: {a['path']}")

    for ref in book["chapters"]:
        path = ir / ref["file"]
        if not path.exists():
            continue
        ch = load(path)
        for e in sorted(cv.iter_errors(ch), key=lambda e: list(e.path)):
            errors.append(f"{ref['file']}: {list(e.path)}: {e.message}")
        cid = ch["id"]
        if cid != ref["id"]:
            errors.append(f"{ref['file']}: id {cid} != {ref['id']}")
        cstats = {"id": cid, "blocks": len(ch["blocks"]), "notes": len(ch["notes"]),
                  "note_refs": 0, "pagebreaks": 0, "math": 0, "figures": 0, "diagrams": 0, "tables": 0}
        start_pb = ch.get("start_pagebreak")
        if start_pb:
            page_anchors[start_pb["anchor"]] += 1
            cstats["pagebreaks"] += 1
        note_ids = {n["id"] for n in ch["notes"]}
        note_by_id = {n["id"]: n for n in ch["notes"]}
        for n in ch["notes"]:
            all_note_ids[n["id"]] += 1
            if n["number"] < 1:
                errors.append(f"{cid}: note {n['id']} bad number")
            if len(n.get("refs", [])) == 0:
                warnings.append(f"{cid}: note {n['id']} has no backref")
        numbers = [n["number"] for n in ch["notes"]]
        if numbers != list(range(1, len(numbers) + 1)):
            errors.append(f"{cid}: note numbers are not 1..N: {numbers}")
        refs_total = 0
        for b in ch["blocks"]:
            all_block_ids[b["id"]] += 1
            if b["type"] == "pagebreak":
                page_anchors[b["anchor"]] += 1
                cstats["pagebreaks"] += 1
            if b["type"] == "figure":
                cstats["figures"] += 1
                if b["asset_id"] not in assets:
                    errors.append(f"{cid}: figure asset missing {b['asset_id']}")
            if b["type"] == "diagram":
                cstats["diagrams"] += 1
            if b["type"] == "table":
                cstats["tables"] += 1
            if b["type"] == "formula":
                cstats["math"] += 1
            for inl in b.get("inlines", []):
                if inl["type"] == "note_ref":
                    refs_total += 1
                    if inl["note_id"] not in note_ids:
                        errors.append(f"{cid}: {b['id']} dangling note_ref {inl['note_id']}")
                    if inl.get("ref_index", 1) < 1:
                        errors.append(f"{cid}: {b['id']} bad ref_index")
                    note = note_by_id.get(inl["note_id"])
                    if note is not None:
                        expected = f"fnref-{cid}-{note['number']}-{inl.get('ref_index', 1)}"
                        if expected not in note.get("refs", []):
                            errors.append(f"{cid}: {b['id']} ref {expected} not registered on note")
                if inl["type"] == "pagebreak":
                    page_anchors[inl["anchor"]] += 1
                    cstats["pagebreaks"] += 1
                if inl["type"] == "math":
                    cstats["math"] += 1
            if b["type"] == "heading" and b.get("toc") and b.get("level") != 2:
                warnings.append(f"{cid}: toc heading {b['id']} level {b.get('level')}")
        cstats["note_refs"] = refs_total
        stats["blocks"] += len(ch["blocks"])
        stats["notes"] += len(ch["notes"])
        stats["note_refs"] += refs_total
        stats["pagebreaks"] += cstats["pagebreaks"]
        stats["chapters"].append(cstats)

    for bid, n in all_block_ids.items():
        if n > 1:
            errors.append(f"duplicate block id {bid} ({n})")
    for nid, n in all_note_ids.items():
        if n > 1:
            errors.append(f"duplicate note id {nid} ({n})")
    for aid, n in page_anchors.items():
        if n > 1:
            errors.append(f"duplicate pagebreak anchor {aid} ({n})")

    note_map = {}
    for ref in book["chapters"]:
        path = ir / ref["file"]
        if not path.exists():
            continue
        ch = load(path)
        note_map[ch["id"]] = [
            {
                "number": n["number"],
                "orig_marker": n["orig_marker"],
                "page": n.get("source", {}).get("ocr_page"),
                "page_label": n.get("page_label"),
                "refs": n.get("refs", []),
            }
            for n in ch["notes"]
        ]
    (ROOT / "reports" / "note_map.json").write_text(
        json.dumps(note_map, ensure_ascii=False, indent=1), encoding="utf-8"
    )

    report = {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "stats": stats,
    }
    out = ROOT / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"IR validation: {len(errors)} errors, {len(warnings)} warnings -> {out}", flush=True)
    for e in errors[:20]:
        print("  ERROR", e, flush=True)
    for w in warnings[:10]:
        print("  WARN ", w, flush=True)
    if errors:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
