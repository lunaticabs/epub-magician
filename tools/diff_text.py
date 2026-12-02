#!/usr/bin/env python3
"""Compare the rendered OCR text with the existing 校对版 EPUB as a QA aid.

This is not an authority: the existing EPUB has its own typos and omits the
figures.  It is useful for spotting dropped/duplicated paragraphs.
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


def text_of(el) -> str:
    return "".join(el.itertext())


def collect_ref(path: Path) -> list[str]:
    parser = html.HTMLParser(encoding="utf-8")
    tree = html.parse(str(path), parser)
    root = tree.getroot()
    out: list[str] = []
    for el in root.iter():
        tag = el.tag if isinstance(el.tag, str) else ""
        if tag in ("p", "h2"):
            # skip footnote section paragraphs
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
            # remove note-ref superscript text
            for sup in el.xpath(".//sup[contains(@class,'fn-ref')]"):
                sup.text = ""
                for c in list(sup):
                    sup.remove(c)
            t = text_of(el)
            if t.strip():
                out.append(t.strip())
    return out


def collect_ocr(path: Path) -> list[str]:
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    tree = etree.parse(str(path), parser)
    root = tree.getroot()
    out: list[str] = []
    for el in root.iter():
        tag = el.tag.split("}")[-1]
        if tag in ("p", "h2", "h3"):
            anc = el.getparent()
            skip = False
            while anc is not None:
                cls = anc.get("class", "")
                if "chapter-notes" in cls:
                    skip = True
                    break
                anc = anc.getparent()
            if skip:
                continue
            for a in el.xpath(".//*[contains(@class,'noteref')]"):
                a.text = ""
                for c in list(a):
                    a.remove(c)
            for span in el.xpath(".//*[contains(@class,'pagebreak')]"):
                span.text = ""
            t = "".join(el.itertext())
            if t.strip():
                out.append(t.strip())
    return out


def norm(s: str) -> str:
    s = re.sub(r"\s+", "", s)
    s = s.replace("\u3000", "")
    return s


def compare(a: str, b: str, limit: int = 80) -> dict:
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    diffs = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        if max(i2 - i1, j2 - j1) < 2:
            continue
        diffs.append(
            {
                "type": tag,
                "ocr": a[max(0, i1 - 30) : min(len(a), i2 + 30)],
                "ref": b[max(0, j1 - 30) : min(len(b), j2 + 30)],
                "ocr_changed": a[i1:i2],
                "ref_changed": b[j1:j2],
            }
        )
        if len(diffs) >= limit:
            break
    return {
        "ratio": round(sm.ratio(), 5),
        "ocr_chars": len(a),
        "ref_chars": len(b),
        "diffs": diffs,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ocr-build", default="build/OEBPS/text")
    ap.add_argument("--ref-epub", default=None, help="optional reference EPUB")
    ap.add_argument("--out", default="reports/text_diff.json")
    ap.add_argument("--limit", type=int, default=60)
    args = ap.parse_args()

    ocr_dir = ROOT / args.ocr_build
    if not args.ref_epub:
        print("no --ref-epub given; skipping text diff", flush=True)
        return
    ref_epub = (ROOT / args.ref_epub).resolve()
    if not ref_epub.exists():
        print(f"reference EPUB not found: {ref_epub}; skipping text diff", flush=True)
        return
    tmp = ROOT / "reports" / "_ref_tmp"
    tmp.mkdir(parents=True, exist_ok=True)

    # Chapter ids come from the built book so newly added chapters are picked up
    # without a hard-coded list.  The reference EPUB is only available for
    # preface + ch01..ch11; afterword/appendix chapters are skipped.
    book = json.loads((ROOT / "ir" / "book.json").read_text(encoding="utf-8"))
    cids = [c["id"] for c in book["chapters"] if (ocr_dir / f"{c['id']}.xhtml").exists()]
    with zipfile.ZipFile(ref_epub) as zf:
        names = set(zf.namelist())
        for cid in cids:
            name = f"OEBPS/{cid}.xhtml"
            if name in names:
                (tmp / f"{cid}.xhtml").write_bytes(zf.read(name))

    report = {}
    for cid in cids:
        ref_path = tmp / f"{cid}.xhtml"
        ocr_path = ocr_dir / f"{cid}.xhtml"
        if not ref_path.exists() or not ocr_path.exists():
            continue
        ref = norm("".join(collect_ref(ref_path)))
        ocr = norm("".join(collect_ocr(ocr_path)))
        report[cid] = compare(ocr, ref, args.limit)

    out = ROOT / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    for cid, r in report.items():
        print(f"{cid}: ratio={r['ratio']} ocr={r['ocr_chars']} ref={r['ref_chars']} diffs={len(r['diffs'])}")
    print(f"-> {out}")


if __name__ == "__main__":
    main()
