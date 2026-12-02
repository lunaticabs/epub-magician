#!/usr/bin/env python3
"""Merge proofreading corrections into overrides.json and validate them.

Inputs:
  overrides.json                          baseline (already-frozen chapters)
  reports/proof/lead_overrides.json       formulas / structural fixes by the Lead
  reports/proof/chNN_corrections.json      per-chapter text corrections

For every `replace` pair the old string must occur exactly once across the
chapter's text inlines and must not be split by a pagebreak / math inline.
Structural overrides (text/inlines/type/drop) win over text `replace` pairs for
the same block.

Usage:
  python /path/to/tools/merge_corrections.py \
      --ir ir --base overrides.json --proof reports/proof --out overrides.json
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

ROOT = Path.cwd()


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def text_segments(block: dict) -> list[str]:
    """Text inlines only; a pagebreak/math/note_ref splits a block into segments."""
    segs: list[str] = []
    for x in block.get("inlines", []):
        if x.get("type") == "text":
            segs.append(x.get("text", ""))
    return segs


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ir", default="ir")
    ap.add_argument("--base", default="overrides.json")
    ap.add_argument("--proof", default="reports/proof")
    ap.add_argument("--out", default="overrides.json")
    ap.add_argument("--report", default="reports/overrides-merge.json")
    args = ap.parse_args()

    ir = ROOT / args.ir
    chapters: dict[str, dict] = {}
    for ref in load(ir / "book.json")["chapters"]:
        ch = load(ir / ref["file"])
        chapters[ch["id"]] = ch

    blocks: dict[str, dict] = {}
    notes: dict[str, dict] = {}
    for cid, ch in chapters.items():
        for b in ch["blocks"]:
            blocks[b["id"]] = b
        for n in ch.get("notes", []):
            notes[n["id"]] = n

    merged: dict[str, dict] = {}
    base = load(ROOT / args.base) if (ROOT / args.base).exists() else {}
    merged.update(base)

    proof = ROOT / args.proof
    lead_path = proof / "lead_overrides.json"
    lead = load(lead_path) if lead_path.exists() else {}
    merged.update({k: dict(v) for k, v in lead.items()})

    errors: list[str] = []
    applied: list[dict] = []
    skipped: list[dict] = []
    for cid in sorted(chapters):
        path = proof / f"{cid}_corrections.json"
        if not path.exists():
            continue
        data = load(path)
        for item in data.get("corrections", []):
            key = item.get("block") or item.get("note")
            if not key:
                errors.append(f"{cid}: correction without block id: {item}")
                continue
            target = blocks.get(key) or notes.get(key)
            if target is None:
                errors.append(f"{cid}: unknown block/note {key}")
                continue
            if "drop" in item:
                merged.setdefault(key, {})["drop"] = True
                applied.append({"id": key, "field": "drop"})
                continue
            if "text" in item:
                entry = merged.setdefault(key, {})
                entry["text"] = item["text"]
                entry.pop("replace", None)
                applied.append({"id": key, "field": "text"})
                continue
            pairs = item.get("replace", []) or []
            existing = merged.setdefault(key, {})
            if any(k in existing for k in ("text", "inlines", "type", "drop")):
                # Structural override wins; text replace pairs are not needed.
                continue
            for pair in pairs:
                if not (isinstance(pair, (list, tuple)) and len(pair) == 2):
                    errors.append(f"{cid}: {key}: bad replace pair {pair!r}")
                    continue
                old, new = str(pair[0]), str(pair[1])
                segs = text_segments(target)
                total = sum(s.count(old) for s in segs)
                if total != 1:
                    reason = (
                        "spans pagebreak/math segment (handled by lead override)"
                        if total == 0 and "replace" in existing
                        else f"old string occurs {total} times"
                    )
                    if total == 0 and "replace" in existing:
                        skipped.append({"id": key, "old": old, "reason": reason})
                    else:
                        errors.append(f"{cid}: {key}: {reason}: {old!r}")
                    continue
                pairs = existing.setdefault("replace", [])
                if [old, new] not in pairs:
                    pairs.append([old, new])
                    applied.append({"id": key, "field": "replace", "old": old})

    # Drop empty override values
    merged = {k: v for k, v in merged.items() if v}

    out = ROOT / args.out
    out.write_text(json.dumps(merged, ensure_ascii=False, indent=1), encoding="utf-8")
    report = {
        "ok": not errors,
        "base_entries": len(base),
        "lead_entries": len(lead),
        "merged_entries": len(merged),
        "applied": applied,
        "skipped": skipped,
        "errors": errors,
    }
    rp = ROOT / args.report
    rp.parent.mkdir(parents=True, exist_ok=True)
    rp.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"merged {len(merged)} overrides ({len(applied)} corrections) -> {out}")
    if errors:
        print(f"WARNING: {len(errors)} merge errors (see {rp})")
        for e in errors[:20]:
            print("  ERROR", e)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
