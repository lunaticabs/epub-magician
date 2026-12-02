#!/usr/bin/env python3
"""Compile PaddleOCR-VL page JSON into the Book IR (see README.md).

Usage (from a book project directory):
  python /path/to/tools/build_ir.py \
      --ocr ocr --chapters chapters.yaml --out ir --report reports/ir_build.json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"
CIRCLED_SET = set(CIRCLED)
TITLE_LABELS = {"header", "doc_title", "paragraph_title"}


def page_anchor(
    page: int, label: str, ranges: list[dict[str, Any]] | None = None
) -> str:
    """Human-readable, reader-friendly pagebreak anchor.

    Body pages use the printed page number (page-17), so readers such as
    Zotero/Readium display the book's page number.  Front matter restarts at 1,
    so it needs a namespace to keep IDs unique.  ``page_anchor_ranges`` in
    chapters.yaml maps PDF page ranges to prefixes, e.g. pages 1-7 to
    ``page-preface-``; a book without front matter needs no configuration.
    """
    for spec in ranges or []:
        if int(spec["from"]) <= page <= int(spec["to"]):
            return f"{spec.get('prefix', 'page-')}{label}"
    return f"page-{label}"


# ---------------------------------------------------------------------------
# text helpers
# ---------------------------------------------------------------------------

def join_lines(s: str) -> str:
    """Join OCR line wraps; the source is Chinese prose, so newlines are soft."""
    s = s.replace("\r", "").replace("\u00a0", " ")
    s = re.sub(r"[ \t]*\n[ \t]*", "", s)
    return s


def tidy_text(s: str) -> str:
    s = join_lines(s)
    # Preserve the single spaces that separate headings/labels (e.g. "第一节 商品"),
    # but collapse accidental runs of spaces.
    s = re.sub(r"[ \t]{2,}", " ", s)
    return s.strip()


def normalize_match(s: str) -> str:
    s = s.replace(" ", "").replace("\u3000", "")
    s = re.sub(r"[，。；：！？、,.!?;:()（）【】\[\]“”\"‘’'·…—\-—]", "", s)
    return s


def ends_sentence(text: str) -> bool:
    s = text.rstrip()
    while s and s[-1] in "”’」』）】》］":
        s = s[:-1].rstrip()
    return bool(s) and s[-1] in "。！？…："


def clean_continuation(text: str) -> str:
    text = tidy_text(text)
    # OCR sometimes leaves a dash at the top of a continued page.
    return re.sub(r"^[\s\-—–·•]+", "", text)


def clean_latex(latex: str) -> str:
    """Fix systematic VL confusions in inline/display LaTeX.

    The book writes the two departments as Roman numerals Ⅰ/Ⅱ.  PaddleOCR-VL
    sometimes reads the glyph Ⅱ as capital Pi in math mode, which renders as a
    Greek letter instead of the department numeral.
    """
    return re.sub(r"\\Pi(?![A-Za-z])", lambda m: r"\mathrm{II}", latex)


# ---------------------------------------------------------------------------
# OCR loading
# ---------------------------------------------------------------------------

@dataclass
class Block:
    page: int
    seq: int
    label: str
    content: str
    bbox: list[float] | None
    block_id: int | None
    block_order: int | None

    @property
    def source(self) -> dict[str, Any]:
        return {
            "ocr_page": self.page,
            "block_id": self.block_id,
            "block_order": self.block_order,
            "seq": self.seq,
            "bbox": self.bbox,
        }


def load_page_file(path: Path, page: int) -> list[Block]:
    if not path.exists():
        raise SystemExit(f"missing OCR JSON: {path}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    res = raw.get("res", raw)
    blocks: list[Block] = []
    for seq, b in enumerate(res.get("parsing_res_list", [])):
        blocks.append(
            Block(
                page=page,
                seq=seq,
                label=(b.get("block_label") or "").strip(),
                content=b.get("block_content") or "",
                bbox=b.get("block_bbox"),
                block_id=b.get("block_id"),
                block_order=b.get("block_order"),
            )
        )
    return blocks


def load_pages(
    ocr_dir: Path,
    page_numbers: list[int],
    supplement_pages: list[dict[str, Any]] | None = None,
) -> dict[int, list[Block]]:
    pages: dict[int, list[Block]] = {}
    for n in page_numbers:
        pages[n] = load_page_file(ocr_dir / f"p{n:03d}.json", n)
    # Supplementary pages are transcribed from another printing when the scan
    # has a physical gap (e.g. printed page 231 of ch10).  They use a synthetic
    # page key above the PDF range so the PDF page numbering stays untouched.
    for spec in supplement_pages or []:
        key = int(spec["key"])
        if key in pages:
            raise SystemExit(f"supplement page key collides with PDF page: {key}")
        path = ocr_dir.parent / str(spec["file"])
        pages[key] = load_page_file(path, key)
    return pages


def page_label_of(blocks: list[Block]) -> str | None:
    for b in reversed(blocks):
        if b.label == "number":
            m = re.search(r"\d+", b.content)
            if m:
                return str(int(m.group(0)))
    return None


def resolve_page_order(
    pages: dict[int, list[Block]],
    swaps: list[list[int]] | None,
    supplement_pages: list[dict[str, Any]] | None = None,
) -> list[int]:
    """Return the reading order of OCR pages.

    ``swaps`` is a list of ``[a, b]`` pairs meaning page ``b`` was scanned out
    of order and should be read before ``a`` (the pair replaces the slot of the
    smaller page number).  Pages not mentioned keep their numeric order.

    ``supplement_pages`` entries have a synthetic ``key`` and are inserted
    immediately after the page number given by ``after``.
    """
    supplements = supplement_pages or []
    supplement_keys = {int(x["key"]) for x in supplements}
    mapping: dict[int, int] = {}
    for pair in swaps or []:
        if len(pair) != 2:
            raise SystemExit(f"page_swaps entry must be [a, b]: {pair!r}")
        a, b = int(pair[0]), int(pair[1])
        mapping[a] = b
        mapping[b] = a
    order: list[int] = []
    emitted: set[int] = set()
    for n in sorted(pages):
        if n in emitted or n in supplement_keys or n not in pages:
            continue
        m = mapping.get(n)
        if m is not None and m in pages:
            order.extend([m, n])
            emitted.update((m, n))
        else:
            order.append(n)
            emitted.add(n)
    for spec in supplements:
        key = int(spec["key"])
        after = int(spec["after"])
        if key not in pages:
            continue
        if after not in order:
            raise SystemExit(f"supplement page {key}: after page {after} not in order")
        order.insert(order.index(after) + 1, key)
    return order


def build_page_map(
    pages: dict[int, list[Block]],
    page_order: list[int] | None = None,
    anchor_ranges: list[dict[str, Any]] | None = None,
    body_start: int = 1,
) -> tuple[list[dict[str, Any]], dict[int, str]]:
    labels: dict[int, str] = {}
    for n in sorted(pages):
        label = page_label_of(pages[n])
        if label:
            labels[n] = label
    # OCR occasionally misreads a run of footer numbers ("53".."58" -> "i").
    # Fill interior gaps when the printed page numbers advance one per page, and
    # extend a trailing body run from the last reliable footer number.
    known = sorted(labels)
    for a, b in zip(known, known[1:]):
        if b == a + 1:
            continue
        try:
            pa, pb = int(labels[a]), int(labels[b])
        except ValueError:
            continue
        if pb - pa == b - a:
            for n in range(a + 1, b):
                labels[n] = str(pa + (n - a))
    if known:
        a = known[-1]
        try:
            pa = int(labels[a])
        except ValueError:
            pa = None
        if pa is not None and a >= body_start:
            for n in range(a + 1, max(pages) + 1):
                labels[n] = str(pa + (n - a))
    entries: list[dict[str, Any]] = []
    seen_anchors: set[str] = set()
    for n in page_order or sorted(labels):
        if n not in labels:
            continue
        anchor = page_anchor(n, labels[n], anchor_ranges)
        if anchor in seen_anchors:
            # e.g. a duplicated scan of the same printed page: keep the first
            # copy only so page-list anchors stay unique.
            continue
        seen_anchors.add(anchor)
        entries.append(
            {
                "pdf_page": n,
                "ocr_page": n,
                "label": labels[n],
                "anchor": anchor,
            }
        )
    return entries, labels


# ---------------------------------------------------------------------------
# chapter detection
# ---------------------------------------------------------------------------

def chapter_match(block: Block, chapter: dict[str, Any]) -> bool:
    if block.label not in TITLE_LABELS:
        return False
    text = normalize_match(block.content)
    if not text:
        return False
    terms = [normalize_match(t) for t in chapter.get("match", [])]
    if not terms:
        return False
    if chapter.get("type") == "chapter":
        pattern = chapter.get("pattern") or r"^第[一二三四五六七八九十百]+章"
        if not re.match(pattern, text):
            return False
        return text.startswith(terms[0]) or terms[0] in text[:12]
    return any(text == t or text.startswith(t) for t in terms)


def find_chapter_starts(
    pages: dict[int, list[Block]],
    chapters_cfg: list[dict[str, Any]],
    skip_pages: set[int],
    page_order: list[int] | None = None,
) -> list[dict[str, Any]]:
    flat: list[Block] = []
    for n in page_order or sorted(pages):
        if n in skip_pages:
            continue
        flat.extend(pages[n])

    # First block index of each page: a chapter can start at the top of the
    # hinted page, so the probe must not skip that page's first block.
    page_pos: dict[int, int] = {}
    for i, b in enumerate(flat):
        page_pos.setdefault(b.page, i)
    starts: list[dict[str, Any]] = []
    for ch in chapters_cfg:
        hint = int(ch.get("start_page_hint", 1))
        begin = page_pos.get(max(1, hint - 1), 0)
        found = None
        for i in range(begin, len(flat)):
            if chapter_match(flat[i], ch):
                found = i
                break
        if found is None:
            raise SystemExit(f"cannot locate chapter {ch['id']} (hint page {hint})")

        title_span = [found]
        b = flat[found]
        if ch.get("type") == "chapter":
            terms = [normalize_match(t) for t in ch.get("match", [])]
            if len(terms) >= 2 and normalize_match(b.content) == terms[0]:
                for j in range(found + 1, min(found + 5, len(flat))):
                    b2 = flat[j]
                    if b2.page != b.page:
                        break
                    if not b2.content.strip():
                        # Some chapter openers have an empty text block between
                        # the number and the name (e.g. 第十一章); skip it.
                        continue
                    if b2.label in {"number", "header_image", "footer", "footer_image"}:
                        continue
                    if b2.label in {"doc_title", "paragraph_title"}:
                        t2 = normalize_match(b2.content)
                        if t2.startswith(terms[1]) or terms[1] in t2[:24]:
                            title_span.append(j)
                        break
                    # Skip stray non-title blocks between the number and the
                    # name (e.g. ch06's decorative "i" line), don't stop early.
                    continue
        starts.append(
            {
                "chapter": ch,
                "start_idx": found,
                "title_span": title_span,
                "title_source": flat[found].source,
            }
        )
    starts.sort(key=lambda x: x["start_idx"])
    for i, s in enumerate(starts):
        s["end_idx"] = starts[i + 1]["start_idx"] if i + 1 < len(starts) else len(flat)
    return starts


# ---------------------------------------------------------------------------
# notes
# ---------------------------------------------------------------------------

def split_footnote_block(content: str) -> list[dict[str, Any]]:
    """Split a footnote block into entries, preserving combined markers like ①②."""
    content = content.replace("\r", "")
    # A footnote marker OCR'd as a leading dash is left marker-less here; the
    # page-level collector assigns it the next unused marker in printed order.
    lines = content.split("\n")
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for line in lines:
        # drop OCR junk before a footnote marker, e.g. "ìng②" or "I ④"
        line = re.sub(r"^[^\u4e00-\u9fff①-⑳]{0,8}(?=[①-⑳])", "", line)
        # "- ①..." / "—②..." : the page's leading dash is not a marker
        line = re.sub(r"^[\s\-—–·•\*]+(?=[①-⑳])", "", line)
        m = re.match(r"^\s*([①-⑳]+)\s*(.*)$", line)
        if not m:
            # OCR sometimes writes ③ as "(3)" or "（3）"
            m2 = re.match(r"^\s*[（(]?\s*([0-9]{1,2})\s*[）).、]\s*(.*)$", line)
            if m2:
                n = int(m2.group(1))
                if 1 <= n <= len(CIRCLED):
                    m = None
                    markers = [CIRCLED[n - 1]]
                    text = m2.group(2)
                else:
                    markers = []
                    text = line
            else:
                markers = []
                text = line
        else:
            markers = list(m.group(1))
            text = m.group(2)
        if markers:
            if current is not None:
                entries.append(current)
            current = {"markers": markers, "text": text}
        else:
            if current is None:
                current = {"markers": [], "text": line}
            else:
                current["text"] += ("\n" + line) if current["text"] else line
    if current is not None:
        entries.append(current)
    out: list[dict[str, Any]] = []
    for e in entries:
        text = tidy_text(e["text"])
        text = re.sub(r"^\s*([①-⑳]+)\s*", "", text)
        text = text.strip()
        if not text:
            continue
        out.append({"markers": e["markers"], "text": text})
    return out


def parse_math_inlines(text: str) -> list[dict[str, Any]]:
    """Parse $...$ / $$...$$ into text/math inlines (no note refs)."""
    out: list[dict[str, Any]] = []
    pos = 0
    pattern = re.compile(r"(\$\$.*?\$\$|\$[^$]*\$)", re.S)
    for m in pattern.finditer(text):
        if m.start() > pos:
            out.append({"type": "text", "text": text[pos : m.start()]})
        raw = m.group(0)
        display = raw.startswith("$$")
        latex = raw[2:-2] if display else raw[1:-1]
        latex = latex.strip()
        if latex:
            out.append({"type": "math", "latex": clean_latex(latex), "display": display})
        pos = m.end()
    if pos < len(text):
        out.append({"type": "text", "text": text[pos:]})
    return [x for x in out if x["type"] != "text" or x["text"]]


# ---------------------------------------------------------------------------
# builder
# ---------------------------------------------------------------------------

@dataclass
class Note:
    page: int
    markers: list[str]
    text: str
    source: dict[str, Any]
    page_label: str | None = None
    number: int | None = None
    id: str | None = None
    refs: list[str] = field(default_factory=list)

    @property
    def orig_marker(self) -> str:
        return "".join(self.markers)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "id": self.id,
            "number": self.number,
            "orig_marker": self.orig_marker,
            "inlines": parse_math_inlines(self.text),
            "source": self.source,
            "refs": self.refs,
        }
        if self.page_label:
            d["page_label"] = self.page_label
        return d


class ChapterBuilder:
    def __init__(
        self,
        chapter_cfg: dict[str, Any],
        flat: list[Block],
        start_idx: int,
        end_idx: int,
        title_span: set[int],
        pages: dict[int, list[Block]],
        page_labels: dict[int, str],
        figures: list[dict[str, Any]],
        assets: dict[str, dict[str, Any]],
        report: dict[str, Any],
        page_order: list[int] | None = None,
        anchor_ranges: list[dict[str, Any]] | None = None,
    ) -> None:
        self.cfg = chapter_cfg
        self.chapter_id = chapter_cfg["id"]
        self.flat = flat
        self.next_page: dict[int, int] = {}
        if page_order:
            for a, b in zip(page_order, page_order[1:]):
                self.next_page[a] = b
        self.start_idx = start_idx
        self.end_idx = end_idx
        self.title_span = title_span
        self.pages = pages
        self.page_labels = page_labels
        self.anchor_ranges = anchor_ranges or []
        self.figures = figures
        self.assets = assets
        self.report = report

        self.blocks: list[dict[str, Any]] = []
        self.counter = 0
        self.notes: list[Note] = []
        self.note_map: dict[tuple[int, str], Note] = {}
        self.note_ref_counts: dict[str, int] = {}
        self.prev_paragraph: dict[str, Any] | None = None
        self.prev_plain_tail = ""
        self.prev_page: int | None = None
        self.seen_pages: set[int] = set()
        self.figures_done: set[str] = set()
        self._ordered: list[Note] = []
        self.page_break_added: set[int] = set()
        self.pending_formula_skips: list[int] = []
        self.pending_table_caption: str | None = None

        self._collect_notes()

    def _is_next_page(self, page: int) -> bool:
        """True when ``page`` follows the previous block's page in reading order."""
        return self.prev_page is not None and self.next_page.get(self.prev_page) == page

    # -- notes -------------------------------------------------------------
    def _collect_notes(self) -> None:
        page_entries: list[dict[str, Any]] = []
        page_of_entry: dict[int, int] = {}
        source_of: dict[int, dict[str, Any]] = {}
        for i in range(self.start_idx, self.end_idx):
            b = self.flat[i]
            if b.label != "footnote":
                continue
            for entry in split_footnote_block(b.content):
                idx = len(page_entries)
                page_entries.append(entry)
                page_of_entry[idx] = b.page
                source_of[idx] = b.source

        # Manual per-page marker repairs: e.g. a merged note printed "②③"
        # whose first marker the VL misread as "I③", so only ③ survived.
        for fix in self.cfg.get("note_marker_fixes", []) or []:
            fix_page = int(fix["page"])
            old_markers = str(fix.get("from", ""))
            new_markers = list(str(fix.get("to", "")))
            needle = str(fix.get("text_contains", ""))
            for idx, entry in enumerate(page_entries):
                if page_of_entry[idx] != fix_page:
                    continue
                if old_markers and old_markers not in entry["markers"]:
                    continue
                if needle and needle not in entry["text"]:
                    continue
                entry["markers"] = new_markers
                self.report["warnings"].append(
                    f"note marker fixed on page {fix_page}: {old_markers!r} -> {''.join(new_markers)!r}"
                )

        # Assign markers in printed order.  The original book restarts at ① on
        # every page; a leading dash is a ①..⑳ marker the VL misread.  Fill
        # marker-less entries with the next unused marker on that page.
        used_by_page: dict[int, set[str]] = {}
        seq_by_page: dict[int, int] = {}
        for idx, entry in enumerate(page_entries):
            page = page_of_entry[idx]
            used = used_by_page.setdefault(page, set())
            nxt = seq_by_page.get(page, 1)
            if entry["markers"]:
                used.update(entry["markers"])
                try:
                    nxt = max(CIRCLED.index(m) + 2 for m in entry["markers"])
                except ValueError:
                    nxt = nxt + len(entry["markers"])
            else:
                while nxt <= len(CIRCLED) and CIRCLED[nxt - 1] in used:
                    nxt += 1
                if nxt <= len(CIRCLED):
                    entry["markers"] = [CIRCLED[nxt - 1]]
                    used.add(CIRCLED[nxt - 1])
                    nxt += 1
            seq_by_page[page] = nxt
            note = Note(
                page=page,
                markers=entry["markers"],
                text=entry["text"],
                source=source_of[idx],
                page_label=self.page_labels.get(page),
            )
            self.notes.append(note)
            for marker in note.markers:
                key = (page, marker)
                if key in self.note_map:
                    self.report["warnings"].append(
                        f"duplicate footnote marker {marker} on page {page}"
                    )
                    continue
                self.note_map[key] = note

    def _resolve_note(self, page: int, marker: str) -> tuple[Note | None, str | None]:
        key = (page, marker)
        if key in self.note_map:
            return self.note_map[key], None
        # A footnote may be printed on the following page; be conservative.
        candidates = []
        for p in (page - 1, page + 1):
            n = self.note_map.get((p, marker))
            if n is not None:
                candidates.append(n)
        if len(candidates) == 1:
            return candidates[0], "cross_page"
        return None, "unmatched"

    def _number_note(self, note: Note) -> None:
        if note.number is not None:
            return
        note.number = len(self._ordered) + 1
        note.id = f"fn-{self.chapter_id}-{note.number}"
        self._ordered.append(note)

    # -- ids ---------------------------------------------------------------
    def _new_id(self) -> str:
        self.counter += 1
        return f"{self.chapter_id}-b{self.counter:03d}"

    # -- inline parsing -----------------------------------------------------
    def _inlines(self, text: str, page: int) -> tuple[list[dict[str, Any]], int]:
        """Parse text into inlines, resolving note refs. Returns (inlines, ref_count)."""
        text = tidy_text(text)
        # Protect LaTeX superscript note markers before math parsing.
        note_tokens: list[str] = []

        def protect(m: re.Match[str]) -> str:
            note_tokens.append(m.group(1))
            return f"\ue100{len(note_tokens) - 1}\ue101"

        text = re.sub(r"\$\s*\^\s*\{\s*([①-⑳]+)\s*\}\s*\$", protect, text)
        text = re.sub(r"\$\s*\^\s*([①-⑳]+)\s*\$", protect, text)

        # Split math and plain text.
        parts: list[tuple[str, str]] = []
        pos = 0
        for m in re.finditer(r"\$\$.*?\$\$|\$[^$]*\$", text, re.S):
            if m.start() > pos:
                parts.append(("text", text[pos : m.start()]))
            raw = m.group(0)
            display = raw.startswith("$$")
            latex = (raw[2:-2] if display else raw[1:-1]).strip()
            if latex:
                parts.append(("math", clean_latex(latex)))
            pos = m.end()
        if pos < len(text):
            parts.append(("text", text[pos:]))

        out: list[dict[str, Any]] = []
        refs = 0
        for kind, value in parts:
            if kind == "math":
                out.append({"type": "math", "latex": value, "display": False})
                continue
            # restore protected note markers
            value = re.sub(
                r"\ue100(\d+)\ue101",
                lambda m: "\x00" + note_tokens[int(m.group(1))] + "\x00",
                value,
            )
            # split on plain circled markers
            buf = []
            i = 0
            while i < len(value):
                ch = value[i]
                if ch == "\x00":
                    j = value.find("\x00", i + 1)
                    if j == -1:
                        buf.append(value[i:])
                        break
                    if buf:
                        out.append({"type": "text", "text": "".join(buf)})
                        buf = []
                    markers = value[i + 1 : j]
                    for marker in markers:
                        note, reason = self._resolve_note(page, marker)
                        if note is None:
                            self.report["unmatched_markers"].append(
                                {"chapter": self.chapter_id, "page": page, "marker": marker}
                            )
                            buf.append(marker)
                            continue
                        if reason == "cross_page":
                            self.report["warnings"].append(
                                f"{self.chapter_id}: note {marker} on page {page} matched across page"
                            )
                        self._number_note(note)
                        refs += 1
                        self.note_ref_counts[note.id] = self.note_ref_counts.get(note.id, 0) + 1
                        idx = self.note_ref_counts[note.id]
                        ref_id = f"fnref-{self.chapter_id}-{note.number}-{idx}"
                        note.refs.append(ref_id)
                        out.append(
                            {
                                "type": "note_ref",
                                "note_id": note.id,
                                "marker": marker,
                                "ref_index": idx,
                            }
                        )
                    i = j + 1
                    continue
                if ch in CIRCLED_SET:
                    if buf:
                        out.append({"type": "text", "text": "".join(buf)})
                        buf = []
                    note, reason = self._resolve_note(page, ch)
                    if note is None:
                        self.report["unmatched_markers"].append(
                            {"chapter": self.chapter_id, "page": page, "marker": ch}
                        )
                        buf.append(ch)
                    else:
                        if reason == "cross_page":
                            self.report["warnings"].append(
                                f"{self.chapter_id}: note {ch} on page {page} matched across page"
                            )
                        self._number_note(note)
                        refs += 1
                        self.note_ref_counts[note.id] = self.note_ref_counts.get(note.id, 0) + 1
                        idx = self.note_ref_counts[note.id]
                        ref_id = f"fnref-{self.chapter_id}-{note.number}-{idx}"
                        note.refs.append(ref_id)
                        out.append(
                            {
                                "type": "note_ref",
                                "note_id": note.id,
                                "marker": ch,
                                "ref_index": idx,
                            }
                        )
                    i += 1
                    continue
                buf.append(ch)
                i += 1
            if buf:
                out.append({"type": "text", "text": "".join(buf)})
        # merge adjacent text nodes, drop empties
        merged: list[dict[str, Any]] = []
        for x in out:
            if x["type"] == "text":
                if not x["text"]:
                    continue
                if merged and merged[-1]["type"] == "text":
                    merged[-1]["text"] += x["text"]
                    continue
            merged.append(x)
        return merged, refs

    # -- blocks ------------------------------------------------------------
    def _pagebreak(self, page: int) -> dict[str, Any] | None:
        label = self.page_labels.get(page)
        if not label:
            self.report["warnings"].append(f"no printed page number for OCR page {page}")
            return None
        return {
            "id": self._new_id(),
            "type": "pagebreak",
            "label": label,
            "anchor": page_anchor(page, label, self.anchor_ranges),
        }

    def _has_page_start_figure(self, page: int) -> bool:
        return any(
            fig.get("placement") == "page_start" and int(fig["page"]) == page
            for fig in self.figures
        )

    def _insert_page_start_figures(self, page: int) -> None:
        for fig in self.figures:
            if fig.get("placement") == "page_start" and int(fig["page"]) == page:
                self._add_figure(fig)

    def _ensure_pagebreak(self, page: int) -> None:
        """Add the page-break anchor and page-start figures once per page."""
        if page in self.page_break_added:
            return
        self.page_break_added.add(page)
        if page != self.chapter_start_page:
            pb = self._pagebreak(page)
            if pb:
                self.blocks.append(pb)
        self._insert_page_start_figures(page)

    def _add_figure(self, fig: dict[str, Any]) -> None:
        if fig["id"] in self.figures_done:
            return
        source = {
            "ocr_page": int(fig["page"]),
            "block_id": None,
            "block_order": None,
            "seq": 0,
            "bbox": None,
        }
        if fig.get("kind") == "workday":
            self.figures_done.add(fig["id"])
            block: dict[str, Any] = {
                "id": self._new_id(),
                "type": "diagram",
                "kind": "workday",
                "total": int(fig["total"]),
                "marks": [int(x) for x in fig.get("marks", [])],
                "segments": [
                    {"from": int(seg["from"]), "to": int(seg["to"]), "label": str(seg["label"])}
                    for seg in fig.get("segments", [])
                ],
                "alt": fig.get("alt", ""),
                "caption": fig.get("caption", ""),
                "source": source,
            }
            if fig.get("dashed_at") is not None:
                block["dashed_at"] = int(fig["dashed_at"])
            if fig.get("arrow_at") is not None:
                block["arrow_at"] = int(fig["arrow_at"])
            self.blocks.append(block)
            return
        if fig.get("kind") == "brackets":
            # Variable-length bracket figure (e.g. the three overlapping capital
            # circulation forms over one cycle sequence): rendered natively by
            # render_xhtml as HTML/CSS, no raster image.
            self.figures_done.add(fig["id"])
            block = {
                "id": self._new_id(),
                "type": "diagram",
                "kind": "brackets",
                "items": [dict(x) for x in fig.get("items", [])],
                "brackets": [dict(x) for x in fig.get("brackets", [])],
                "alt": fig.get("alt", ""),
                "caption": fig.get("caption", ""),
                "source": source,
            }
            self.blocks.append(block)
            return
        asset = self.assets.get(fig["id"])
        if not asset:
            self.report["warnings"].append(f"missing asset manifest for {fig['id']}")
            return
        self.figures_done.add(fig["id"])
        if fig.get("replace_formula"):
            self.pending_formula_skips.append(int(fig["page"]))
        self.blocks.append(
            {
                "id": self._new_id(),
                "type": "figure",
                "asset_id": fig["id"],
                "alt": fig.get("alt", ""),
                "caption": fig.get("caption", ""),
                "source": source,
            }
        )

    def _maybe_after_paragraph_figures(self, page: int, plain: str) -> None:
        for fig in self.figures:
            if fig.get("placement") != "after_para":
                continue
            if int(fig["page"]) != page or fig["id"] in self.figures_done:
                continue
            needle = fig.get("after_text", "")
            if needle and tidy_text(needle) in plain:
                self._add_figure(fig)

    def _add_heading(self, page: int, text: str, level: int, toc: bool, source: dict[str, Any]) -> None:
        inlines, _ = self._inlines(text, page)
        if not inlines:
            return
        self.blocks.append(
            {
                "id": self._new_id(),
                "type": "heading",
                "level": level,
                "toc": toc,
                "inlines": inlines,
                "source": source,
            }
        )

    def _add_paragraph(self, page: int, text: str, source: dict[str, Any], style: str | None = None) -> None:
        text = tidy_text(text)
        if not text:
            return
        inlines, _ = self._inlines(text, page)
        if not inlines:
            return
        block: dict[str, Any] = {
            "id": self._new_id(),
            "type": "paragraph",
            "inlines": inlines,
            "source": source,
        }
        if style:
            block["style"] = style
        self.blocks.append(block)
        self.prev_paragraph = block
        self.prev_plain_tail = self._plain_tail(inlines)
        self.prev_page = page

    @staticmethod
    def _plain_tail(inlines: list[dict[str, Any]]) -> str:
        for x in reversed(inlines):
            if x["type"] == "text":
                return x["text"]
            if x["type"] == "math":
                return "x"
            if x["type"] == "note_ref":
                continue
        return ""

    @staticmethod
    def _plain_text(inlines: list[dict[str, Any]]) -> str:
        out: list[str] = []
        for x in inlines:
            if x["type"] == "text":
                out.append(x["text"])
            elif x["type"] == "math":
                out.append(x.get("latex", ""))
            elif x["type"] == "note_ref":
                continue
            elif x["type"] == "pagebreak":
                continue
        return "".join(out)

    def _merge_paragraph(self, page: int, text: str) -> bool:
        """Merge a cross-page continuation into the previous paragraph."""
        prev = self.prev_paragraph
        if prev is None or self.prev_page is None:
            return False
        if not self._is_next_page(page):
            return False
        if ends_sentence(self.prev_plain_tail):
            return False
        text = clean_continuation(text)
        if not text:
            return False
        # avoid merging when the previous block is a heading/table/figure
        if prev["type"] != "paragraph":
            return False
        inlines, _ = self._inlines(text, page)
        if not inlines:
            return False
        pb = self._pagebreak(page)
        if pb:
            prev["inlines"].append(
                {"type": "pagebreak", "label": pb["label"], "anchor": pb["anchor"]}
            )
        prev["inlines"].extend(inlines)
        self.prev_plain_tail = self._plain_tail(inlines)
        self.prev_page = page
        return True

    # -- main --------------------------------------------------------------
    def build(self) -> dict[str, Any]:
        self.chapter_start_page = self.flat[self.start_idx].page
        self.seen_pages: set[int] = set()
        self.prev_paragraph = None
        self.prev_plain_tail = ""
        self.prev_page = None

        for i in range(self.start_idx, self.end_idx):
            b = self.flat[i]
            page = b.page
            if i in self.title_span:
                continue

            # footnotes are collected ahead of time
            if b.label == "footnote":
                continue
            if b.label in {"number", "header_image", "footer", "footer_image",
                           "aside_text", "vision_footnote", "content", "image", "header"}:
                continue
            if not b.content.strip() and b.label not in {"table", "figure", "formula", "chart"}:
                continue

            is_first_on_page = page not in self.seen_pages
            self.seen_pages.add(page)

            if b.label == "figure_title" or (
                b.label == "paragraph_title" and normalize_match(b.content).startswith("续前表")
            ):
                # "表 4-1" / "续前表" is the caption of the table block that follows.
                text = tidy_text(b.content)
                nxt_table = False
                for j in range(i + 1, min(i + 4, self.end_idx)):
                    if self.flat[j].label in {"table", "chart"}:
                        nxt_table = True
                        break
                    if self.flat[j].label not in {"number", "header_image", "footer"}:
                        break
                if nxt_table and re.match(r"^(续前表|表\s*[0-9０-９一二三四五六七八九十]+)", text):
                    self.pending_table_caption = text
                    continue

            if b.label in {"paragraph_title", "doc_title"}:
                text = tidy_text(b.content)
                text = re.sub(r"^[\s\-—–·•]+", "", text)
                # Strip stray digits/symbols jammed before a section number,
                # e.g. "-5 第五节 ..." (ch07 p175).
                text = re.sub(
                    r"^[\s\-—–·•0-9０-９]+(?=第[一二三四五六七八九十百]+[节章])",
                    "",
                    text,
                )
                if not text:
                    continue
                # A short title-like fragment at the top of a page can actually be
                # the tail of the previous page's paragraph (e.g. "人等着呢！").
                if (
                    b.label == "paragraph_title"
                    and len(text) <= 12
                    and not re.match(r"^第[一二三四五六七八九十百]+节", normalize_match(text))
                    and not text.startswith(("（", "("))
                    and self.prev_paragraph is not None
                    and self.prev_page is not None
                    and self._is_next_page(page)
                    and not ends_sentence(self.prev_plain_tail)
                ):
                    if self._merge_paragraph(page, text):
                        self.page_break_added.add(page)
                        continue
                self._ensure_pagebreak(page)
                if b.label == "doc_title":
                    self._add_heading(page, text, 2, False, b.source)
                elif re.match(r"^第[一二三四五六七八九十百]+节", normalize_match(text)):
                    self._add_heading(page, text, 2, True, b.source)
                elif "=" in text and len(text) <= 40:
                    # value-form equation printed as a centred display line
                    self._add_paragraph(page, text, b.source, style="center")
                else:
                    self._add_heading(page, text, 3, False, b.source)
                self.prev_paragraph = None
                self.prev_page = page
                continue

            if b.label == "text":
                text = tidy_text(b.content)
                if not text:
                    continue
                # merge across a page boundary only when the previous page ended mid-sentence
                can_merge = (
                    page != self.chapter_start_page
                    and is_first_on_page
                    and self.prev_paragraph is not None
                    and self.prev_page is not None
                    and self._is_next_page(page)
                    and not self._has_page_start_figure(page)
                    and not ends_sentence(self.prev_plain_tail)
                )
                if can_merge and self._merge_paragraph(page, text):
                    self.page_break_added.add(page)
                    self._insert_page_start_figures(page)
                    if self.prev_paragraph is not None:
                        self._maybe_after_paragraph_figures(
                            page, self._plain_text(self.prev_paragraph.get("inlines", []))
                        )
                    continue
                self._ensure_pagebreak(page)
                style = None
                if self.cfg.get("type") == "preface" and re.match(
                    r"^(中国人民大学|20\d{2}年)", text
                ):
                    style = "signature"
                self._add_paragraph(page, text, b.source, style=style)
                self._maybe_after_paragraph_figures(page, text)
                continue

            if b.label in {"formula", "display_formula", "inline_formula"}:
                if page in self.pending_formula_skips:
                    self.pending_formula_skips.remove(page)
                    continue
                self._ensure_pagebreak(page)
                latex = b.content.strip()
                latex = latex.replace("\\[", "").replace("\\]", "").strip()
                if latex.startswith("$$") and latex.endswith("$$"):
                    latex = latex[2:-2].strip()
                elif latex.startswith("$") and latex.endswith("$"):
                    latex = latex[1:-1].strip()
                latex = clean_latex(latex)
                if latex:
                    self.blocks.append(
                        {
                            "id": self._new_id(),
                            "type": "formula",
                            "latex": latex,
                            "display": True,
                            "source": b.source,
                        }
                    )
                self.prev_paragraph = None
                self.prev_page = page
                continue

            if b.label in {"table", "chart"}:
                self._ensure_pagebreak(page)
                self._add_table(b)
                self.prev_paragraph = None
                self.prev_page = page
                continue

            if b.label in {"figure", "image"}:
                self._ensure_pagebreak(page)
                self.prev_paragraph = None
                self.prev_page = page
                continue

            # unknown label with content: keep it as a paragraph rather than drop text
            text = tidy_text(b.content)
            if text:
                self.report["warnings"].append(
                    f"{self.chapter_id}: unknown block label {b.label!r} on page {page}, kept as paragraph"
                )
                self._ensure_pagebreak(page)
                self._add_paragraph(page, text, b.source)
            self.prev_page = page

        # Any figure configured for after_para that wasn't matched: report.
        # placement "override_only" figures are injected by render_xhtml through
        # a 1:1 block override instead (keeps block ids stable for proofreading).
        for fig in self.figures:
            if fig["id"] in self.figures_done:
                continue
            if fig.get("placement") in ("page_start", "after_para"):
                self.report["warnings"].append(f"figure {fig['id']} was not inserted")

        # Unreferenced notes: keep them, numbered after referenced notes.
        for note in self.notes:
            if note.number is None:
                note.number = len(self._ordered) + 1
                note.id = f"fn-{self.chapter_id}-{note.number}"
                self._ordered.append(note)
                self.report["unreferenced_notes"].append(
                    {"chapter": self.chapter_id, "page": note.page, "marker": note.orig_marker, "text": note.text}
                )

        # The next chapter's opener page may begin with a decorative header_image;
        # report the last real content block, not that stray block.
        content_labels = {"text", "paragraph_title", "doc_title", "display_formula",
                          "formula", "table", "figure", "chart"}
        end_block = self.flat[self.end_idx - 1]
        for j in range(self.end_idx - 1, self.start_idx - 1, -1):
            cand = self.flat[j]
            if cand.label in content_labels and cand.content.strip():
                end_block = cand
                break

        start_label = self.page_labels.get(self.chapter_start_page)
        chapter = {
            "id": self.chapter_id,
            "type": self.cfg.get("type", "chapter"),
            "title": self.cfg["title"],
            "title_source": self.cfg.get("title_source"),
            "start": self.flat[self.start_idx].source,
            "end": end_block.source,
            "blocks": self.blocks,
            "notes": [n.to_dict() for n in self._ordered],
        }
        if start_label:
            chapter["start_pagebreak"] = {
                "label": start_label,
                "anchor": page_anchor(
                    self.chapter_start_page, start_label, self.anchor_ranges
                ),
            }
        if chapter["title_source"] is None:
            chapter.pop("title_source")
        return chapter

    def _add_table(self, b: Block) -> None:
        content = b.content.strip()
        caption = self.pending_table_caption
        self.pending_table_caption = None
        content = re.sub(r"\s*\n\s*", "", content)
        # VL sometimes emits a literal two-character "\n" inside table cells
        content = content.replace("\\n", "")
        if content.startswith("<table"):
            from lxml import html as lhtml

            try:
                frag = lhtml.fragment_fromstring(content, create_parent="div")
                for bad in frag.xpath(".//script|.//style"):
                    bad.drop_tree()
                for el in frag.iter():
                    for attr in list(el.attrib):
                        if attr.startswith("on"):
                            del el.attrib[attr]
                table = frag.find(".//table")
                if table is not None:
                    for tr in list(table.xpath(".//tr")):
                        cells = [c for c in tr if isinstance(c.tag, str)]
                        if cells and all(not "".join(c.itertext()).strip() for c in cells):
                            tr.getparent().remove(tr)
                    html = lhtml.tostring(table, encoding="unicode")
                    block: dict[str, Any] = {
                        "id": self._new_id(),
                        "type": "table",
                        "html": html,
                        "source": b.source,
                    }
                    if caption:
                        block["caption"] = caption
                    self.blocks.append(block)
                    return
            except Exception as exc:  # pragma: no cover - defensive
                self.report["warnings"].append(f"table clean failed on page {b.page}: {exc}")
        self.report["warnings"].append(
            f"table block not parsed on page {b.page}; kept as paragraph"
        )
        self._add_paragraph(b.page, content, b.source)


# ---------------------------------------------------------------------------
# continued tables ("续前表"): join the halves back into one table
# ---------------------------------------------------------------------------

CONTINUED_TABLE_RE = re.compile(r"^(续前表|续表|续上表|续表\s*[0-9]+)")


def _cells(row_html: str) -> list[str]:
    out: list[str] = []
    for cell in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row_html, re.S):
        cell = cell.replace("\\n", "").replace("<br>", "").replace("<br/>", "")
        cell = re.sub(r"<[^>]+>", "", cell)
        cell = re.sub(r"[（(]", "（", cell)
        cell = re.sub(r"[)）]", "）", cell)
        out.append(re.sub(r"\s+", "", cell))
    return out


def merge_table_html(first: str, second: str) -> str:
    """Append the rows of `second` to `first`, dropping a repeated header row.

    The printed book splits long tables across pages and repeats the header on
    the continuation page.  In the reflowable EPUB the halves become one table,
    so a duplicated header row is removed.
    """
    rows1 = re.findall(r"<tr[^>]*>.*?</tr>", first, re.S)
    rows2 = re.findall(r"<tr[^>]*>.*?</tr>", second, re.S)
    if rows1 and rows2 and _cells(rows1[0]) == _cells(rows2[0]):
        rows2 = rows2[1:]
    head = first[: first.find("<tr")] if "<tr" in first else "<table>"
    if not head.lstrip().startswith("<table"):
        head = "<table>"
    return head + "".join(rows1 + rows2) + "</table>"


def merge_continued_tables(chapter: dict[str, Any]) -> list[dict[str, Any]]:
    """Merge table blocks whose caption is a continuation marker (续前表).

    Only page-break blocks may sit between the two halves; prose in between
    means the second table is a genuinely new table and is left alone.  The
    page-break anchors between the halves are moved after the merged table so
    the page-list keeps every printed page.
    """
    blocks = chapter["blocks"]
    out: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []
    last_table_idx: int | None = None
    merges: list[dict[str, Any]] = []
    for b in blocks:
        if b["type"] == "pagebreak":
            pending.append(b)
            continue
        caption = (b.get("caption") or "").strip()
        if (
            b["type"] == "table"
            and CONTINUED_TABLE_RE.match(caption)
            and last_table_idx is not None
        ):
            prev = out[last_table_idx]
            prev["html"] = merge_table_html(prev.get("html", ""), b.get("html", ""))
            merges.append(
                {
                    "chapter": chapter["id"],
                    "table": prev["id"],
                    "caption": prev.get("caption"),
                    "merged_block": b["id"],
                    "continuation_caption": caption,
                }
            )
            out.extend(pending)
            pending = []
            last_table_idx = None
            continue
        if pending:
            out.extend(pending)
            pending = []
        if b["type"] == "table":
            last_table_idx = len(out)
        else:
            last_table_idx = None
        out.append(b)
    if pending:
        out.extend(pending)
    chapter["blocks"] = out
    return merges


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ocr", default="ocr")
    ap.add_argument("--chapters", default="chapters.yaml")
    ap.add_argument("--out", default="ir")
    ap.add_argument("--report", default="reports/ir_build.json")
    ap.add_argument("--assets-manifest", default="assets/manifest.json")
    args = ap.parse_args()

    # All paths are relative to the book project directory (the CWD), so the
    # same tools work for any book checked out under examples/.
    root = Path.cwd()
    cfg = yaml.safe_load((root / args.chapters).read_text(encoding="utf-8"))
    skip_pages = set(int(x) for x in cfg.get("skip_pages", []))
    anchor_ranges = cfg.get("page_anchor_ranges", []) or []
    body_start = int(cfg.get("body_start_pdf_page", 1))
    pages_cfg = str(cfg.get("book", {}).get("source", {}).get("pages", "1-75"))
    m = re.match(r"(\d+)-(\d+)$", pages_cfg)
    if not m:
        raise SystemExit("book.source.pages must look like 1-75")
    page_numbers = list(range(int(m.group(1)), int(m.group(2)) + 1))
    supplement_pages = cfg.get("supplement_pages", []) or []

    pages = load_pages(root / args.ocr, page_numbers, supplement_pages)
    page_order = resolve_page_order(pages, cfg.get("page_swaps"), supplement_pages)
    page_map, page_labels = build_page_map(
        pages, page_order, anchor_ranges=anchor_ranges, body_start=body_start
    )
    starts = find_chapter_starts(pages, cfg["chapters"], skip_pages, page_order)

    flat: list[Block] = []
    for n in page_order:
        if n in skip_pages:
            continue
        flat.extend(pages[n])

    # figure / asset config
    figs = cfg.get("figures", []) or []
    assets_manifest: dict[str, Any] = {}
    manifest_path = root / args.assets_manifest
    if manifest_path.exists():
        assets_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assets_by_id = {a["id"]: a for a in assets_manifest.get("assets", [])}

    report: dict[str, Any] = {
        "pages": len(page_numbers),
        "supplement_pages": len(supplement_pages),
        "page_map_entries": len(page_map),
        "missing_page_numbers": [n for n in page_numbers if n not in page_labels],
        "unmatched_markers": [],
        "unreferenced_notes": [],
        "warnings": [],
        "chapters": [],
    }

    out_dir = root / args.out
    (out_dir / "chapters").mkdir(parents=True, exist_ok=True)

    chapter_entries = []
    for s in starts:
        ch_cfg = s["chapter"]
        figs_for_chapter = [
            f for f in figs
            if str(f.get("chapter", "")).strip() in {"", ch_cfg["id"]}
        ]
        builder = ChapterBuilder(
            chapter_cfg=ch_cfg,
            flat=flat,
            start_idx=s["start_idx"],
            end_idx=s["end_idx"],
            title_span=set(s["title_span"]),
            pages=pages,
            page_labels=page_labels,
            figures=figs_for_chapter,
            assets=assets_by_id,
            report=report,
            page_order=page_order,
            anchor_ranges=anchor_ranges,
        )
        chapter = builder.build()
        chapter["title_source"] = s["title_source"]
        report.setdefault("table_merges", []).extend(merge_continued_tables(chapter))
        chapter_path = out_dir / "chapters" / f"{ch_cfg['id']}.json"
        chapter_path.write_text(json.dumps(chapter, ensure_ascii=False, indent=1), encoding="utf-8")
        chapter_entries.append(
            {
                "id": ch_cfg["id"],
                "type": ch_cfg.get("type", "chapter"),
                "title": ch_cfg["title"],
                "file": f"chapters/{ch_cfg['id']}.json",
            }
        )
        report["chapters"].append(
            {
                "id": ch_cfg["id"],
                "title": ch_cfg["title"],
                "start_page": chapter["start"]["ocr_page"],
                "end_page": chapter["end"]["ocr_page"],
                "blocks": len(chapter["blocks"]),
                "notes": len(chapter["notes"]),
                "note_refs": sum(len(n["refs"]) for n in chapter["notes"]),
            }
        )

    book = {
        "schema_version": "1.0",
        "book": cfg["book"],
        "page_map": page_map,
        "assets": assets_manifest.get("assets", []),
        "spine": ["cover", "title", "toc"] + [c["id"] for c in chapter_entries],
        "chapters": chapter_entries,
    }
    (out_dir / "book.json").write_text(
        json.dumps(book, ensure_ascii=False, indent=1), encoding="utf-8"
    )

    report_path = root / args.report
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(
        f"built {len(chapter_entries)} chapters, {sum(c['blocks'] for c in report['chapters'])} blocks, "
        f"{sum(c['notes'] for c in report['chapters'])} notes -> {out_dir}",
        flush=True,
    )
    if report["unmatched_markers"]:
        print(f"WARNING: {len(report['unmatched_markers'])} unmatched markers", flush=True)
    if report["warnings"]:
        print(f"WARNING: {len(report['warnings'])} warnings (see {report_path})", flush=True)


if __name__ == "__main__":
    main()
