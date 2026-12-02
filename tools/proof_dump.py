#!/usr/bin/env python3
"""Dump proofreading material for the chapter-level review.

For each chapter this writes to reports/proof/:
  {cid}_ocr.txt    one block per line: "<block-id>\\t<plain text>" (notes as fn- ids)
  {cid}_ref.txt    reference EPUB paragraphs/headings, one per line
  {cid}_diff.txt   readable char-level diff with OCR block ids and offsets
  {cid}_blocks.json  machine-readable mapping used by the diff

The reference EPUB is the 校对版; it is a QA aid, not an authority.

Usage:
  python /path/to/tools/proof_dump.py --ir ir --out reports/proof
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import zipfile
from pathlib import Path

from lxml import etree, html

ROOT = Path.cwd()
XHTML = "http://www.w3.org/1999/xhtml"


def plain_inlines(inlines: list[dict]) -> str:
    out: list[str] = []
    for x in inlines:
        t = x.get("type")
        if t == "text":
            out.append(x.get("text", ""))
        elif t == "math":
            out.append("〖式〗")
        elif t == "note_ref":
            # note markers are references, not prose; keep them out of the diff
            continue
        elif t in ("em", "strong", "link"):
            out.append(plain_inlines(x.get("inlines", [])))
        elif t == "variant":
            out.append(x.get("text", ""))
    return "".join(out)


def collect_ocr(chapter: dict) -> tuple[str, list[tuple[int, str, int]]]:
    """Concatenate block text and return (text, [(offset, block_id, page)])."""
    parts: list[str] = []
    index: list[tuple[int, str, int]] = []
    pos = 0
    for b in chapter["blocks"]:
        if b["type"] == "heading":
            text = plain_inlines(b.get("inlines", []))
        elif b["type"] == "paragraph":
            text = plain_inlines(b.get("inlines", []))
        elif b["type"] == "formula":
            text = "〖式〗"
        elif b["type"] == "table":
            text = "[TABLE]"
        elif b["type"] == "figure":
            text = "[FIGURE]"
        elif b["type"] == "diagram":
            text = "[DIAGRAM]"
        else:  # pagebreak and friends
            continue
        text = re.sub(r"\s+", "", text)
        if not text:
            continue
        index.append((pos, b["id"], int((b.get("source") or {}).get("ocr_page") or 0)))
        parts.append(text)
        pos += len(text)
    return "".join(parts), index


def block_at(index: list[tuple[int, str, int]], offset: int) -> tuple[str, int]:
    lo, hi = 0, len(index) - 1
    while lo <= hi:
        mid = (lo + hi) // 2
        if index[mid][0] <= offset:
            lo = mid + 1
        else:
            hi = mid - 1
    if not index:
        return "", 0
    entry = index[max(0, hi)]
    return entry[1], entry[2]


def collect_ref(path: Path) -> list[str]:
    parser = html.HTMLParser(encoding="utf-8", recover=True)
    tree = html.parse(str(path), parser)
    root = tree.getroot()
    out: list[str] = []
    for el in root.iter():
        tag = el.tag if isinstance(el.tag, str) else ""
        if tag == "div" and el.find("math") is not None and len(el) == 1:
            out.append("〖式〗")
            continue
        if tag not in ("p", "h2", "h3"):
            continue
        anc = el.getparent()
        skip = False
        while anc is not None:
            cls = anc.get("class", "") if isinstance(anc.tag, str) else ""
            if "footnotes" in cls:
                skip = True
                break
            anc = anc.getparent()
        if skip:
            continue
        for sup in el.xpath(".//sup[contains(@class,'fn-ref')]"):
            sup.text = ""
            for c in list(sup):
                sup.remove(c)
        for m in el.findall(".//math"):
            m.text = "〖式〗"
            for c in list(m):
                m.remove(c)
        t = "".join(el.itertext()).strip()
        if t:
            out.append(re.sub(r"\s+", "", t))
    return out


def collect_ref_notes(path: Path) -> list[str]:
    parser = html.HTMLParser(encoding="utf-8", recover=True)
    tree = html.parse(str(path), parser)
    root = tree.getroot()
    out: list[str] = []
    for sec in root.xpath("//section[contains(@class,'footnotes')]"):
        for el in sec.xpath(".//p"):
            t = "".join(el.itertext()).strip()
            if t:
                out.append(re.sub(r"\s+", "", t))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ir", default="ir")
    ap.add_argument("--out", default="reports/proof")
    ap.add_argument("--ref-epub", default=None, help="optional reference EPUB")
    ap.add_argument("--limit", type=int, default=600)
    ap.add_argument("--context", type=int, default=40)
    args = ap.parse_args()

    ir = ROOT / args.ir
    out = ROOT / args.out
    out.mkdir(parents=True, exist_ok=True)
    book = json.loads((ir / "book.json").read_text(encoding="utf-8"))

    ref_epub = (ROOT / args.ref_epub).resolve() if args.ref_epub else None
    tmp = ROOT / "reports" / "_ref_tmp"
    if ref_epub and ref_epub.exists():
        tmp.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(ref_epub) as zf:
            for name in zf.namelist():
                if name.startswith("OEBPS/ch") and name.endswith(".xhtml"):
                    (tmp / Path(name).name).write_bytes(zf.read(name))
    else:
        print("no reference EPUB; writing OCR dumps only", flush=True)

    for ref in book["chapters"]:
        cid = ref["id"]
        chapter = json.loads((ir / ref["file"]).read_text(encoding="utf-8"))
        if chapter.get("type") != "chapter":
            continue
        ocr, index = collect_ocr(chapter)

        lines = []
        for b in chapter["blocks"]:
            page = (b.get("source") or {}).get("ocr_page") or 0
            if b["type"] in ("paragraph", "heading"):
                lines.append(f"{b['id']}\t[p{page:03d}]\t{plain_inlines(b.get('inlines', []))}")
            elif b["type"] == "formula":
                lines.append(f"{b['id']}\t[p{page:03d}]\t[FORMULA] {b.get('latex', '')}")
            elif b["type"] == "table":
                lines.append(f"{b['id']}\t[p{page:03d}]\t[TABLE]")
            elif b["type"] == "figure":
                lines.append(f"{b['id']}\t[p{page:03d}]\t[FIGURE] {b.get('alt', '')}")
            elif b["type"] == "diagram":
                lines.append(f"{b['id']}\t[p{page:03d}]\t[DIAGRAM] {b.get('alt', '')}")
        note_lines = []
        for n in chapter.get("notes", []):
            npage = (n.get("source") or {}).get("ocr_page") or 0
            note_lines.append(
                f"{n['id']}\t[p{npage:03d}]\t[NOTE {n.get('orig_marker', '')}] {plain_inlines(n.get('inlines', []))}"
            )
        (out / f"{cid}_ocr.txt").write_text(
            "\n".join(lines + note_lines) + "\n", encoding="utf-8"
        )
        (out / f"{cid}_notes.txt").write_text("\n".join(note_lines) + "\n", encoding="utf-8")

        ref_path = tmp / f"{cid}.xhtml"
        if not ref_path.exists():
            continue
        ref_paras = collect_ref(ref_path)
        (out / f"{cid}_ref.txt").write_text(
            "\n".join(f"{i + 1}\t{p}" for i, p in enumerate(ref_paras)) + "\n",
            encoding="utf-8",
        )
        ref_notes = collect_ref_notes(ref_path)
        (out / f"{cid}_ref_notes.txt").write_text(
            "\n".join(f"{i + 1}\t{p}" for i, p in enumerate(ref_notes)) + "\n",
            encoding="utf-8",
        )
        ref = "".join(ref_paras)

        sm = difflib.SequenceMatcher(None, ocr, ref, autojunk=False)
        rows = []
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag == "equal":
                continue
            if i2 - i1 == 0 and j2 - j1 == 0:
                continue
            block_id, block_page = block_at(index, i1)
            rows.append(
                {
                    "type": tag,
                    "block": block_id,
                    "page": block_page,
                    "ocr_pos": i1,
                    "ref_pos": j1,
                    "ocr": ocr[max(0, i1 - args.context) : i2 + args.context],
                    "ref": ref[max(0, j1 - args.context) : j2 + args.context],
                    "ocr_changed": ocr[i1:i2],
                    "ref_changed": ref[j1:j2],
                }
            )
        rows = rows[: args.limit]
        (out / f"{cid}_diff.json").write_text(
            json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        text = []
        for n, r in enumerate(rows, 1):
            text.append(
                f"### diff {n} [{r['type']}] block={r['block']} page={r['page']} ocr_pos={r['ocr_pos']}\n"
                f"OCR: ...{r['ocr']}...\n"
                f"REF: ...{r['ref']}...\n"
                f"OCR_CHANGED: {r['ocr_changed']!r}\n"
                f"REF_CHANGED: {r['ref_changed']!r}\n"
            )
        (out / f"{cid}_diff.txt").write_text("\n".join(text), encoding="utf-8")
        print(f"{cid}: ocr_chars={len(ocr)} ref_chars={len(ref)} diffs={len(rows)}")


if __name__ == "__main__":
    main()
