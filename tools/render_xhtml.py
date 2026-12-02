#!/usr/bin/env python3
"""Render the Book IR to EPUB 3 XHTML, nav, NCX, OPF and CSS.

Usage:
  python /path/to/tools/render_xhtml.py \
      --ir ir --out build/OEBPS --overrides overrides.json
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import latex2mathml.converter
from lxml import etree

ROOT = Path.cwd()
XHTML = "http://www.w3.org/1999/xhtml"
EPUB = "http://www.idpf.org/2007/ops"
MATHML = "http://www.w3.org/1998/Math/MathML"
OPF = "http://www.idpf.org/2007/opf"
DC = "http://purl.org/dc/elements/1.1/"
XML = "http://www.w3.org/XML/1998/namespace"


def q(tag: str) -> str:
    return f"{{{XHTML}}}{tag}"


def epub_attr(name: str) -> str:
    return f"{{{EPUB}}}{name}"


def xml_lang(el: etree._Element, value: str = "zh-CN") -> None:
    el.set(f"{{{XML}}}lang", value)
    el.set("lang", value)


class Renderer:
    def __init__(self, ir_dir: Path, out_dir: Path, overrides_path: Path) -> None:
        self.ir_dir = ir_dir
        self.out_dir = out_dir
        self.text_dir = out_dir / "text"
        self.images_dir = out_dir / "images"
        self.book = json.loads((ir_dir / "book.json").read_text(encoding="utf-8"))
        self.chapters = []
        for ref in self.book["chapters"]:
            data = json.loads((ir_dir / ref["file"]).read_text(encoding="utf-8"))
            self.chapters.append(data)
        self.overrides = {}
        if overrides_path.exists():
            self.overrides = json.loads(overrides_path.read_text(encoding="utf-8"))
        self.overrides_applied: list[str] = []
        self.overrides_unmatched: list[str] = []
        self.warnings: list[str] = []
        self.math_fallbacks: list[dict[str, Any]] = []
        self.math_used: dict[str, bool] = {}
        self.assets = {a["id"]: a for a in self.book.get("assets", [])}
        self.note_lookup: dict[str, dict[str, Any]] = {}
        self.note_numbers: dict[str, int] = {}
        # override "insert_after": extra blocks injected after a given block id
        self.inserts_after: dict[str, list[dict[str, Any]]] = {}
        self.exchange_diagrams = 0
        self.uuid = "urn:uuid:" + str(uuid.uuid4())

    # ------------------------------------------------------------------
    # overrides
    # ------------------------------------------------------------------
    def apply_overrides(self) -> None:
        applied: set[str] = set()
        block_keys = {
            b["id"] for c in self.chapters for b in c["blocks"]
        }
        note_keys = {
            n["id"] for c in self.chapters for n in c["notes"]
        }
        chapter_keys = {c["id"] for c in self.chapters}
        for chapter in self.chapters:
            cid = chapter["id"]
            if cid in self.overrides:
                ov = self.overrides[cid]
                if "title" in ov:
                    chapter["title"] = ov["title"]
                applied.add(cid)
            for key, ov in self.overrides.items():
                if key in chapter_keys or key.startswith("fn-"):
                    continue
                if any(b["id"] == key for b in chapter["blocks"]):
                    self._apply_block_override(chapter, key, ov)
                    applied.add(key)
            for key, ov in self.overrides.items():
                if key.startswith("fn-") and any(n["id"] == key for n in chapter["notes"]):
                    self._apply_note_override(chapter, key, ov)
                    applied.add(key)
        self.overrides_applied = sorted(applied)
        self.overrides_unmatched = sorted(set(self.overrides) - applied)

    def _chapter_ids(self) -> set[str]:
        return {c["id"] for c in self.chapters}

    @staticmethod
    def _replace_in_inlines(inlines: list[dict[str, Any]], old: str, new: str) -> None:
        for inl in inlines:
            if inl.get("type") == "text":
                inl["text"] = inl["text"].replace(old, new)
            elif inl.get("type") in ("em", "strong", "link"):
                Renderer._replace_in_inlines(inl.get("inlines", []), old, new)

    def _apply_block_override(self, chapter: dict[str, Any], block_id: str, ov: dict[str, Any]) -> None:
        blocks = chapter["blocks"]
        for i, b in enumerate(blocks):
            if b["id"] != block_id:
                continue
            if ov.get("drop"):
                blocks.pop(i)
                return
            if "inlines" in ov:
                b["inlines"] = ov["inlines"]
            elif "text" in ov:
                b["inlines"] = [{"type": "text", "text": ov["text"]}]
            for pair in ov.get("replace", []) or []:
                if isinstance(pair, (list, tuple)) and len(pair) == 2:
                    self._replace_in_inlines(b.get("inlines", []), str(pair[0]), str(pair[1]))
            if "level" in ov and b["type"] == "heading":
                b["level"] = int(ov["level"])
            if "toc" in ov and b["type"] == "heading":
                b["toc"] = bool(ov["toc"])
            if "latex" in ov and b["type"] == "formula":
                b["latex"] = ov["latex"]
            if "caption" in ov and b["type"] == "figure":
                b["caption"] = ov["caption"]
            if "alt" in ov and b["type"] == "figure":
                b["alt"] = ov["alt"]
            # Allow extra blocks to be injected after this block without
            # shifting IR block ids (used for figures/图式 found on the page but
            # not represented as an IR block).
            if "insert_after" in ov:
                self.inserts_after[block_id] = list(ov["insert_after"])
            # Allow a block to be re-typed, e.g. a borderless data "paragraph"
            # that is really a table: {"type": "table", "html": "..."}, or a
            # formula/paragraph that is really a native exchange diagram.
            if "type" in ov:
                b["type"] = ov["type"]
            if "caption" in ov and b["type"] == "table":
                b["caption"] = ov["caption"]
            for key in ("html", "rows", "links", "brace", "asset_id", "alt", "style",
                        "kind", "total", "marks", "segments", "dashed_at", "arrow_at",
                        "ordered", "items", "attribution"):
                if key in ov:
                    b[key] = ov[key]
            return

    def _apply_note_override(self, chapter: dict[str, Any], note_id: str, ov: dict[str, Any]) -> bool:
        for n in chapter["notes"]:
            if n["id"] != note_id:
                continue
            if "inlines" in ov:
                n["inlines"] = ov["inlines"]
            elif "text" in ov:
                n["inlines"] = [{"type": "text", "text": ov["text"]}]
            for pair in ov.get("replace", []) or []:
                if isinstance(pair, (list, tuple)) and len(pair) == 2:
                    self._replace_in_inlines(n.get("inlines", []), str(pair[0]), str(pair[1]))
            return True
        return False

    # ------------------------------------------------------------------
    # xhtml plumbing
    # ------------------------------------------------------------------
    def _document(self, title: str, body_type: str, css_href: str = "../styles.css") -> tuple[etree._Element, etree._Element]:
        html = etree.Element(q("html"), nsmap={None: XHTML, "epub": EPUB})
        xml_lang(html, self.book["book"].get("language", "zh-CN"))
        head = etree.SubElement(html, q("head"))
        meta = etree.SubElement(head, q("meta"))
        meta.set("charset", "utf-8")
        t = etree.SubElement(head, q("title"))
        t.text = title
        link = etree.SubElement(head, q("link"))
        link.set("rel", "stylesheet")
        link.set("type", "text/css")
        link.set("href", css_href)
        body = etree.SubElement(html, q("body"))
        body.set(epub_attr("type"), body_type)
        return html, body

    @staticmethod
    def _serialize(root: etree._Element) -> bytes:
        return etree.tostring(
            root,
            xml_declaration=True,
            encoding="UTF-8",
            doctype="<!DOCTYPE html>",
            pretty_print=False,
        )

    def _write(self, name: str, root: etree._Element) -> None:
        (self.text_dir / name).write_bytes(self._serialize(root))

    def _write_root(self, name: str, root: etree._Element) -> None:
        (self.out_dir / name).write_bytes(self._serialize(root))

    def _write_root_xml(self, name: str, root: etree._Element) -> None:
        (self.out_dir / name).write_bytes(
            etree.tostring(root, xml_declaration=True, encoding="UTF-8")
        )

    # ------------------------------------------------------------------
    # math
    # ------------------------------------------------------------------
    def _math_el(self, latex: str, display: bool, chapter_id: str) -> etree._Element | None:
        try:
            # latex2mathml renders the `&` alignment marker of {aligned} as a
            # literal <mi>&</mi>, which is not well-formed XML.  The alignment
            # marker is not needed for display here, so drop it before conversion.
            latex = re.sub(r"(?<!\\)(?:\\\\)*&", lambda m: m.group(0)[:-1], latex)
            raw = latex2mathml.converter.convert(latex)
            # Escape any remaining bare ampersands while preserving entities.
            raw = re.sub(r"&(?!#\d+;|#x[0-9A-Fa-f]+;|[A-Za-z]+;)", "&amp;", raw)
            math = etree.fromstring(raw.encode("utf-8"))
            if math.tag != f"{{{MATHML}}}math":
                raise ValueError(f"unexpected math root {math.tag}")
            math.set("display", "block" if display else "inline")
            # latex2mathml emits empty <mo> fences for \left./\right.;
            # some readers mis-size these stretchy operators, so drop them.
            for mo in list(math.iter(f"{{{MATHML}}}mo")):
                if not (mo.text or "").strip() and len(mo) == 0:
                    parent = mo.getparent()
                    if parent is not None:
                        parent.remove(mo)
            self.math_used[chapter_id] = True
            return math
        except Exception as exc:
            self.math_fallbacks.append(
                {"chapter": chapter_id, "latex": latex, "error": str(exc)}
            )
            return None

    # ------------------------------------------------------------------
    # inlines
    # ------------------------------------------------------------------
    def _plain(self, inlines: list[dict[str, Any]]) -> str:
        out = []
        for x in inlines:
            t = x["type"]
            if t == "text":
                out.append(x["text"])
            elif t == "math":
                out.append(x["latex"])
            elif t == "note_ref":
                out.append(x["marker"])
            elif t in ("em", "strong"):
                out.append(self._plain(x["inlines"]))
            elif t == "link":
                out.append(self._plain(x["inlines"]))
            elif t == "variant":
                out.append(x["text"])
            elif t == "pagebreak":
                continue
        return "".join(out)

    def _inlines(self, parent: etree._Element, inlines: list[dict[str, Any]], chapter_id: str) -> None:
        for x in inlines:
            t = x["type"]
            if t == "text":
                if parent.text is None and len(parent) == 0:
                    parent.text = (parent.text or "") + x["text"]
                else:
                    if len(parent):
                        parent[-1].tail = (parent[-1].tail or "") + x["text"]
                    else:
                        parent.text = (parent.text or "") + x["text"]
            elif t in ("em", "strong"):
                el = etree.SubElement(parent, q("em" if t == "em" else "strong"))
                self._inlines(el, x["inlines"], chapter_id)
            elif t == "math":
                math = self._math_el(x["latex"], bool(x.get("display")), chapter_id)
                if math is not None:
                    parent.append(math)
                else:
                    span = etree.SubElement(parent, q("span"))
                    span.set("class", "math-fallback")
                    span.set("data-latex", x["latex"])
                    span.text = "[公式]"
            elif t == "note_ref":
                note = self.note_lookup.get(x["note_id"])
                if note is None:
                    self.warnings.append(f"{chapter_id}: dangling note_ref {x['note_id']}")
                    if len(parent):
                        parent[-1].tail = (parent[-1].tail or "") + x.get("marker", "")
                    else:
                        parent.text = (parent.text or "") + x.get("marker", "")
                    continue
                a = etree.SubElement(parent, q("a"))
                a.set("class", "noteref")
                a.set(epub_attr("type"), "noteref")
                a.set("href", f"#fn-{chapter_id}-{note['number']}")
                a.set("id", f"fnref-{chapter_id}-{note['number']}-{x.get('ref_index', 1)}")
                a.set("title", f"原注{x.get('marker', '')}")
                a.text = str(note["number"])
            elif t == "variant":
                span = etree.SubElement(parent, q("span"))
                span.set("class", "variant")
                span.set("data-reg", x.get("regular", ""))
                span.text = x["text"]
            elif t == "link":
                a = etree.SubElement(parent, q("a"))
                a.set("href", x["href"])
                self._inlines(a, x["inlines"], chapter_id)
            elif t == "pagebreak":
                span = etree.SubElement(parent, q("span"))
                span.set("class", "pagebreak")
                span.set(epub_attr("type"), "pagebreak")
                span.set("id", x["anchor"])
                span.set("title", x["label"])
            else:
                self.warnings.append(f"{chapter_id}: unknown inline type {t}")

    # ------------------------------------------------------------------
    # blocks
    # ------------------------------------------------------------------
    def _block(self, parent: etree._Element, b: dict[str, Any], chapter_id: str) -> None:
        t = b["type"]
        if t == "heading":
            level = int(b.get("level", 3))
            tag = "h2" if level <= 2 else "h3"
            el = etree.SubElement(parent, q(tag))
            el.set("id", b["id"])
            cls = "section-title" if level == 2 else "subhead"
            el.set("class", cls)
            self._inlines(el, b["inlines"], chapter_id)
        elif t == "paragraph":
            el = etree.SubElement(parent, q("p"))
            el.set("id", b["id"])
            style = b.get("style")
            if style:
                el.set("class", style)
            self._inlines(el, b["inlines"], chapter_id)
        elif t == "blockquote":
            el = etree.SubElement(parent, q("blockquote"))
            el.set("id", b["id"])
            p = etree.SubElement(el, q("p"))
            self._inlines(p, b["inlines"], chapter_id)
            if b.get("attribution"):
                a = etree.SubElement(el, q("p"))
                a.set("class", "attribution")
                a.text = b["attribution"]
        elif t == "list":
            el = etree.SubElement(parent, q("ol" if b.get("ordered") else "ul"))
            el.set("id", b["id"])
            for item in b.get("items", []):
                li = etree.SubElement(el, q("li"))
                self._inlines(li, item, chapter_id)
        elif t == "table":
            el = etree.SubElement(parent, q("div"))
            el.set("class", "table-wrap")
            el.set("id", b["id"])
            if b.get("caption"):
                cap = etree.SubElement(el, q("p"))
                cap.set("class", "table-caption")
                cap.text = b["caption"]
            if b.get("html"):
                table = self._table_from_html(b["html"], b["id"], chapter_id)
                if table is not None:
                    el.append(table)
            elif b.get("rows"):
                table = etree.SubElement(el, q("table"))
                table.set("class", "book-table")
                tbody = etree.SubElement(table, q("tbody"))
                for row in b["rows"]:
                    tr = etree.SubElement(tbody, q("tr"))
                    for cell in row:
                        td = etree.SubElement(tr, q("td"))
                        self._mathify_cell(td, cell, chapter_id)
        elif t == "diagram":
            kind = b.get("kind")
            if kind == "workday":
                self._workday_diagram(parent, b, chapter_id)
            elif kind == "exchange":
                self._exchange_diagram(parent, b, chapter_id)
            elif kind == "brackets":
                self._brackets_diagram(parent, b, chapter_id)
            else:
                self.warnings.append(f"{chapter_id}: unknown diagram kind {kind!r}")
        elif t == "figure":
            asset = self.assets.get(b["asset_id"])
            fig = etree.SubElement(parent, q("figure"))
            fig.set("id", b["id"])
            fig.set("class", "figure")
            if asset:
                img = etree.SubElement(fig, q("img"))
                img.set("src", "../images/" + Path(asset["path"]).name)
                img.set("alt", b.get("alt", ""))
            else:
                self.warnings.append(f"{chapter_id}: missing figure asset {b['asset_id']}")
            if b.get("caption"):
                cap = etree.SubElement(fig, q("figcaption"))
                cap.text = b["caption"]
        elif t == "formula":
            div = etree.SubElement(parent, q("div"))
            div.set("class", "math-block")
            div.set("id", b["id"])
            math = self._math_el(b["latex"], True, chapter_id)
            if math is not None:
                div.append(math)
            else:
                span = etree.SubElement(div, q("span"))
                span.set("class", "math-fallback")
                span.set("data-latex", b["latex"])
                span.text = "[公式]"
        elif t == "pagebreak":
            span = etree.SubElement(parent, q("span"))
            span.set("class", "pagebreak")
            span.set(epub_attr("type"), "pagebreak")
            span.set("id", b["anchor"])
            span.set("title", b["label"])
        elif t == "separator":
            div = etree.SubElement(parent, q("div"))
            div.set("class", "chapter-separator")
            div.set("role", "separator")
            div.set("aria-hidden", "true")
            div.text = "* * *"
        else:
            self.warnings.append(f"{chapter_id}: unknown block type {t}")

    def _mathify_cell(self, cell: etree._Element, text: str, chapter_id: str) -> None:
        """Turn $...$ fragments inside a table cell into real MathML elements."""
        parts = re.split(r"(\$\$.*?\$\$|\$[^$]*\$)", text, flags=re.S)
        first = True
        for part in parts:
            if not part:
                continue
            if part.startswith("$"):
                latex = part[2:-2] if part.startswith("$$") else part[1:-1]
                math = self._math_el(latex.strip(), False, chapter_id)
                if math is not None:
                    if first:
                        cell.text = math.tail = ""
                        cell.append(math)
                    else:
                        cell.append(math)
                    first = False
                    continue
            if first:
                cell.text = (cell.text or "") + part
                first = False
            else:
                if len(cell):
                    cell[-1].tail = (cell[-1].tail or "") + part
                else:
                    cell.text = (cell.text or "") + part

    def _table_from_html(
        self, raw: str, block_id: str, chapter_id: str
    ) -> etree._Element | None:
        try:
            fragment = etree.fromstring(
                raw.encode("utf-8"),
                parser=etree.HTMLParser(encoding="utf-8", recover=True),
            )
        except Exception as exc:  # pragma: no cover - defensive
            self.warnings.append(f"{chapter_id}: table parse failed ({block_id}): {exc}")
            return None
        table = fragment.find(".//table") if fragment is not None else None
        if table is None:
            self.warnings.append(f"{chapter_id}: table HTML had no <table> ({block_id})")
            return None
        table.set("class", "book-table")
        # Two-row (rowspan/colspan) headers: keep the second row bold too.
        if table.xpath(".//td[@rowspan] | .//td[@colspan]"):
            table.set("class", "book-table multihead")
        for cell in table.xpath(".//td|.//th"):
            text = "".join(cell.itertext())
            if "$" in text:
                for child in list(cell):
                    cell.remove(child)
                cell.text = ""
                self._mathify_cell(cell, text, chapter_id)
        for tr in table.xpath(".//tr"):
            for cell in tr:
                if isinstance(cell.tag, str):
                    cell.set("class", "table-cell")
        return table

    def _brackets_diagram(self, parent: etree._Element, b: dict[str, Any], chapter_id: str) -> None:
        """Render a bracket-span figure natively (HTML/CSS, no raster image).

        Data model::

            {"kind": "brackets", "alt": "...",
             "items": [{"text": "G—W"}, {"text": "…"}, {"text": "P"}, ...],
             "brackets": [{"side": "above", "slot": -1, "from": 3, "to": 10, "label": "②"},
                          {"side": "below", "slot": 1, "from": 5, "to": 12, "label": "③"}]}

        Items occupy the sequence row (one grid column each); brackets are
        horizontal curly brackets spanning item range [from, to] (1-based,
        inclusive) drawn with CSS borders, with their label on the outside.
        """
        fig = etree.SubElement(parent, q("figure"))
        fig.set("class", "brackets")
        if b.get("id"):
            fig.set("id", b["id"])
        alt = b.get("alt", "")
        if alt:
            fig.set("role", "img")
            fig.set("aria-label", alt)
        items = b.get("items", [])
        brackets = b.get("brackets", [])
        above = sorted(
            [x for x in brackets if x.get("side") == "above"],
            key=lambda x: int(x.get("slot", -1)),
        )
        below = sorted(
            [x for x in brackets if x.get("side") == "below"],
            key=lambda x: int(x.get("slot", 1)),
        )
        seq_row = len(above) + 1
        grid = etree.SubElement(fig, q("div"))
        grid.set("class", "br-grid")
        grid.set("style", f"grid-template-columns:repeat({max(1, len(items))},auto)")
        for i, item in enumerate(items):
            span = etree.SubElement(grid, q("span"))
            span.set("class", "br-seq")
            span.set("style", f"grid-row:{seq_row};grid-column:{i + 1}")
            if "math" in item:
                math = self._math_el(str(item["math"]), False, chapter_id)
                if math is not None:
                    span.append(math)
                else:
                    span.text = str(item["math"])
            else:
                span.text = str(item.get("text", ""))

        def add_bracket(br: dict[str, Any], row: int) -> None:
            side = "above" if br.get("side") == "above" else "below"
            el = etree.SubElement(grid, q("div"))
            el.set("class", f"br-item br-{side}")
            start, end = int(br["from"]), int(br["to"])
            el.set("style", f"grid-row:{row};grid-column:{start} / {end + 1}")

            def add_line() -> None:
                # Only the bracket line and its two end ticks: no center tick
                # (a middle vertical mark reads like a separator / square bracket).
                line = etree.SubElement(el, q("span"))
                line.set("class", "br-line")

            def add_label() -> None:
                label = etree.SubElement(el, q("span"))
                label.set("class", "br-label")
                label.text = str(br.get("label", ""))

            if side == "above":
                add_label()
                add_line()
            else:
                add_line()
                add_label()

        row = 1
        for br in above:
            add_bracket(br, row)
            row += 1
        row = seq_row + 1
        for br in below:
            add_bracket(br, row)
            row += 1

    def _exchange_diagram(self, parent: etree._Element, b: dict[str, Any], chapter_id: str) -> None:
        """Render a 两大部类/副类交换图式 as native XHTML + MathML.

        Data model (all columns are 1-based grid columns, column 1 is the row
        label)::

            {"kind": "exchange", "alt": "...",
             "rows": [{"label": "Ⅰ", "cells": [
                 {"col": 2, "math": "4\\,000c +"},
                 {"col": 3, "box": "1\\,000v + 1\\,000m"},
                 {"col": 4, "math": "= 6\\,000"}]},
              {"label": "Ⅱ", "cells": [...]}],
             "links": [{"col": 3, "from_row": 0, "to_row": 1}],
             "brace": {"from_row": 1, "to_row": 2, "text": "3\\,000"}}

        Rows are laid out on odd grid rows; the gap rows between them carry the
        connector lines, so the CSS grid guarantees boxes and connectors stay
        aligned in every reader without measuring text.
        """
        self.exchange_diagrams += 1
        fig = etree.SubElement(parent, q("figure"))
        fig.set("class", "exchange")
        if b.get("id"):
            fig.set("id", b["id"])
        alt = b.get("alt", "")
        if alt:
            fig.set("role", "img")
            fig.set("aria-label", alt)
        rows = b.get("rows", [])
        brace = b.get("brace")
        cols = 1
        for row in rows:
            for cell in row.get("cells", []):
                cols = max(cols, int(cell.get("col", 1)))
        total_cols = cols + (2 if brace else 0)
        grid = etree.SubElement(fig, q("div"))
        grid.set("class", "ex-grid")
        grid.set("style", f"grid-template-columns:repeat({total_cols},auto)")

        def add_math(el: etree._Element, latex: str) -> None:
            math = self._math_el(latex, False, chapter_id)
            if math is not None:
                el.append(math)
            else:
                el.text = latex

        for ri, row in enumerate(rows):
            grow = 2 * ri + 1
            label = etree.SubElement(grid, q("span"))
            label.set("class", "ex-label")
            label.set("style", f"grid-row:{grow};grid-column:1")
            label.text = str(row.get("label", ""))
            for cell in row.get("cells", []):
                span = etree.SubElement(grid, q("span"))
                span.set("class", "ex-cell")
                span.set("style", f"grid-row:{grow};grid-column:{int(cell.get('col', 1))}")
                if "box" in cell:
                    box = etree.SubElement(span, q("span"))
                    box.set("class", "ex-box")
                    add_math(box, str(cell["box"]))
                elif "math" in cell:
                    add_math(span, str(cell["math"]))
                else:
                    span.text = str(cell.get("text", ""))

        for link in b.get("links", []):
            f, t, col = int(link["from_row"]), int(link["to_row"]), int(link["col"])
            line = etree.SubElement(grid, q("div"))
            line.set("class", "ex-link")
            start = 2 * f + 2
            end = 2 * t + 1  # one past the last gap row before row t
            line.set("style", f"grid-row:{start} / {end};grid-column:{col}")

        if brace:
            br = etree.SubElement(grid, q("div"))
            br.set("class", "ex-brace")
            start = 2 * int(brace["from_row"]) + 1
            end = 2 * int(brace["to_row"]) + 2
            br.set("style", f"grid-row:{start} / {end};grid-column:{cols + 1}")
            total = etree.SubElement(grid, q("span"))
            total.set("class", "ex-sum")
            total.set("style", f"grid-row:{start} / {end};grid-column:{cols + 2}")
            add_math(total, str(brace.get("text", "")))

    def _workday_diagram(self, parent: etree._Element, b: dict[str, Any], chapter_id: str) -> None:
        total = max(1, int(b.get("total", 1)))

        def pct(hour: int) -> str:
            return f"{hour * 100 / total:.4f}%"

        fig = etree.SubElement(parent, q("figure"))
        fig.set("id", b["id"])
        fig.set("class", "workday")
        alt = b.get("alt", "")
        if alt:
            fig.set("role", "img")
            fig.set("aria-label", alt)
        wd = etree.SubElement(fig, q("div"))
        wd.set("class", "wd")

        for mark in b.get("marks", []):
            mark = int(mark)
            span = etree.SubElement(wd, q("div"))
            cls = "wd-label"
            if mark == 0:
                cls += " first"
            elif mark == total:
                cls += " last"
            span.set("class", cls)
            span.set("style", f"left:{pct(mark)}")
            span.text = "0" if mark == 0 else f"{mark}小时"

        axis = etree.SubElement(wd, q("div"))
        axis.set("class", "wd-axis")
        for hour in range(total + 1):
            tick = etree.SubElement(wd, q("div"))
            tick.set("class", "wd-tick")
            tick.set("style", f"left:{pct(hour)}")

        if b.get("dashed_at") is not None:
            dash = etree.SubElement(wd, q("div"))
            dash.set("class", "wd-dash")
            dash.set("style", f"left:{pct(int(b['dashed_at']))}")

        if b.get("arrow_at") is not None:
            arrow = etree.SubElement(wd, q("div"))
            arrow.set("class", "wd-arrow")
            arrow.set("style", f"left:{pct(int(b['arrow_at']))}")
            arrow.text = "←"

        for seg in b.get("segments", []):
            start, end = int(seg["from"]), int(seg["to"])
            div = etree.SubElement(wd, q("div"))
            div.set("class", "wd-seg")
            div.set("style", f"left:{pct(start)};width:{pct(end - start)}")
            label = etree.SubElement(div, q("span"))
            label.text = str(seg["label"])

        if b.get("caption"):
            cap = etree.SubElement(fig, q("figcaption"))
            cap.text = b["caption"]

    # ------------------------------------------------------------------
    # notes
    # ------------------------------------------------------------------
    def _notes_section(self, parent: etree._Element, chapter: dict[str, Any]) -> None:
        notes = sorted(chapter.get("notes", []), key=lambda n: n["number"])
        if not notes:
            return
        sec = etree.SubElement(parent, q("section"))
        sec.set("class", "chapter-notes")
        sec.set(epub_attr("type"), "footnotes")
        title = etree.SubElement(sec, q("p"))
        title.set("class", "notes-title")
        title.text = "注释"
        for n in notes:
            aside = etree.SubElement(sec, q("aside"))
            aside.set("class", "note")
            aside.set(epub_attr("type"), "footnote")
            aside.set("id", n["id"])
            aside.set("data-orig-marker", n.get("orig_marker", ""))
            if n.get("page_label"):
                aside.set("data-page", n["page_label"])
            p = etree.SubElement(aside, q("p"))
            num = etree.SubElement(p, q("span"))
            num.set("class", "note-number")
            num.text = str(n["number"])
            self._inlines(p, n["inlines"], chapter["id"])
            for idx, ref in enumerate(n.get("refs", []), 1):
                a = etree.SubElement(p, q("a"))
                a.set("class", "backref")
                a.set("href", f"#{ref}")
                a.set("title", "返回正文")
                a.text = "↩" if len(n.get("refs", [])) == 1 else f"↩{idx}"

    # ------------------------------------------------------------------
    # chapter documents
    # ------------------------------------------------------------------
    def _chapter_title(self, parent: etree._Element, chapter: dict[str, Any]) -> None:
        h1 = etree.SubElement(parent, q("h1"))
        h1.set("id", chapter["id"])
        h1.set("class", "chapter-title")
        title = chapter["title"]
        if chapter.get("type") == "chapter" and title.startswith("第") and "章" in title:
            head, rest = title.split("章", 1)
            num = etree.SubElement(h1, q("span"))
            num.set("class", "chapter-num")
            num.text = head + "章"
            num.tail = " "
            if rest.strip():
                name = etree.SubElement(h1, q("span"))
                name.set("class", "chapter-name")
                name.text = rest.strip()
        else:
            h1.text = title

    def render_chapter(self, chapter: dict[str, Any]) -> None:
        cid = chapter["id"]
        self.note_lookup = {n["id"]: n for n in chapter.get("notes", [])}
        self.math_used[cid] = False
        title = chapter["title"]
        html, body = self._document(title, "bodymatter")
        sec = etree.SubElement(body, q("section"))
        sec.set("class", "chapter")
        sec.set(epub_attr("type"), "preface" if chapter.get("type") == "preface" else "chapter")
        start_pb = chapter.get("start_pagebreak")
        if start_pb:
            span = etree.SubElement(sec, q("span"))
            span.set("class", "pagebreak")
            span.set(epub_attr("type"), "pagebreak")
            span.set("id", start_pb["anchor"])
            span.set("title", start_pb["label"])
        self._chapter_title(sec, chapter)
        for b in chapter["blocks"]:
            self._block(sec, b, cid)
            for extra in self.inserts_after.get(b["id"], []):
                self._block(sec, extra, cid)
        self._notes_section(sec, chapter)
        div = etree.SubElement(sec, q("div"))
        div.set("class", "chapter-separator")
        div.set("role", "separator")
        div.set("aria-hidden", "true")
        div.text = "* * *"
        self._write(f"{cid}.xhtml", html)

    # ------------------------------------------------------------------
    # front matter
    # ------------------------------------------------------------------
    def render_cover(self) -> None:
        html, body = self._document("封面", "cover")
        div = etree.SubElement(body, q("div"))
        div.set("class", "cover")
        cover = next((a for a in self.book.get("assets", []) if a["id"] == "cover"), None)
        if cover:
            img = etree.SubElement(div, q("img"))
            img.set("src", f"../images/{Path(cover['path']).name}")
            img.set("alt", cover.get("alt", "封面"))
        else:
            # A cover image is optional: fall back to a typographic cover.
            p = etree.SubElement(div, q("p"))
            p.set("class", "book-title")
            p.text = self.book["book"]["title"]
        self._write("cover.xhtml", html)

    def render_title(self) -> None:
        book = self.book["book"]
        title_page = book.get("title_page", {})
        html, body = self._document("扉页", "titlepage")
        sec = etree.SubElement(body, q("section"))
        sec.set("class", "title-page")
        series_text = title_page.get("series", "")
        if series_text:
            series = etree.SubElement(sec, q("p"))
            series.set("class", "series-name")
            series.text = series_text
        h1 = etree.SubElement(sec, q("h1"))
        h1.set("class", "book-title")
        h1.text = title_page.get("title", book["title"])
        edition_text = title_page.get("edition", book.get("edition", ""))
        if edition_text:
            edition = etree.SubElement(sec, q("p"))
            edition.set("class", "book-edition")
            edition.text = edition_text
        author = etree.SubElement(sec, q("p"))
        author.set("class", "book-author")
        author.text = "　".join(book.get("authors", []))
        publisher = etree.SubElement(sec, q("p"))
        publisher.set("class", "book-publisher")
        publisher.text = book.get("publisher", "")
        note_text = title_page.get("note", "")
        if note_text:
            note = etree.SubElement(sec, q("p"))
            note.set("class", "preview-note")
            note.text = note_text
        self._write("title.xhtml", html)

    def _toc_items(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for chapter in self.chapters:
            sections = []
            for b in chapter["blocks"]:
                if b["type"] == "heading" and b.get("toc"):
                    sections.append({"id": b["id"], "text": self._plain(b["inlines"])})
            items.append(
                {
                    "id": chapter["id"],
                    "title": chapter["title"],
                    "type": chapter.get("type", "chapter"),
                    "sections": sections,
                }
            )
        return items

    def render_toc(self) -> None:
        html, body = self._document("目录", "frontmatter")
        sec = etree.SubElement(body, q("section"))
        sec.set("class", "toc-page")
        h1 = etree.SubElement(sec, q("h1"))
        h1.set("class", "toc-title")
        h1.text = "目　录"
        nav = etree.SubElement(sec, q("nav"))
        nav.set("class", "toc-list")
        ol = etree.SubElement(nav, q("ol"))
        for item in self._toc_items():
            li = etree.SubElement(ol, q("li"))
            li.set("class", "front-item" if item["type"] != "chapter" else "chapter-item")
            a = etree.SubElement(li, q("a"))
            a.set("href", f"{item['id']}.xhtml#{item['id']}")
            a.text = item["title"]
            if item["sections"]:
                sol = etree.SubElement(li, q("ol"))
                for s in item["sections"]:
                    sli = etree.SubElement(sol, q("li"))
                    sli.set("class", "section-item")
                    sa = etree.SubElement(sli, q("a"))
                    sa.set("href", f"{item['id']}.xhtml#{s['id']}")
                    sa.text = s["text"]
        self._write("toc.xhtml", html)

    # ------------------------------------------------------------------
    # nav / ncx / opf
    # ------------------------------------------------------------------
    def _page_list(self) -> list[tuple[str, str, str]]:
        items: list[tuple[str, str, str]] = []
        for chapter in self.chapters:
            cid = chapter["id"]
            sb = chapter.get("start_pagebreak")
            if sb:
                items.append((cid, sb["anchor"], sb["label"]))
            for b in chapter["blocks"]:
                if b["type"] == "pagebreak":
                    items.append((cid, b["anchor"], b["label"]))
                for x in b.get("inlines", []):
                    if x.get("type") == "pagebreak":
                        items.append((cid, x["anchor"], x["label"]))
        return items

    def render_nav(self) -> None:
        html, body = self._document("目录", "frontmatter", css_href="styles.css")
        nav = etree.SubElement(body, q("nav"))
        nav.set(epub_attr("type"), "toc")
        nav.set("id", "toc")
        h1 = etree.SubElement(nav, q("h1"))
        h1.text = "目录"
        ol = etree.SubElement(nav, q("ol"))
        for item in self._toc_items():
            li = etree.SubElement(ol, q("li"))
            a = etree.SubElement(li, q("a"))
            a.set("href", f"text/{item['id']}.xhtml#{item['id']}")
            a.text = item["title"]
            if item["sections"]:
                sol = etree.SubElement(li, q("ol"))
                for s in item["sections"]:
                    sli = etree.SubElement(sol, q("li"))
                    sa = etree.SubElement(sli, q("a"))
                    sa.set("href", f"text/{item['id']}.xhtml#{s['id']}")
                    sa.text = s["text"]
        page_items = self._page_list()
        if page_items:
            page_nav = etree.SubElement(body, q("nav"))
            page_nav.set(epub_attr("type"), "page-list")
            page_nav.set("hidden", "hidden")
            page_ol = etree.SubElement(page_nav, q("ol"))
            for cid, anchor, label in page_items:
                li = etree.SubElement(page_ol, q("li"))
                a = etree.SubElement(li, q("a"))
                a.set("href", f"text/{cid}.xhtml#{anchor}")
                a.text = label

        landmarks = etree.SubElement(body, q("nav"))
        landmarks.set(epub_attr("type"), "landmarks")
        landmarks.set("hidden", "hidden")
        lol = etree.SubElement(landmarks, q("ol"))
        body_chapter = next(
            (c["id"] for c in self.chapters if c.get("type") == "chapter"),
            self.chapters[0]["id"] if self.chapters else None,
        )
        landmarks_items = [
            ("cover", "text/cover.xhtml", "封面"),
            ("toc", "text/toc.xhtml", "目录"),
        ]
        if body_chapter:
            landmarks_items.append(("bodymatter", f"text/{body_chapter}.xhtml", "正文"))
        for typ, href, label in landmarks_items:
            li = etree.SubElement(lol, q("li"))
            a = etree.SubElement(li, q("a"))
            a.set(epub_attr("type"), typ)
            a.set("href", href)
            a.text = label
        self._write_root("nav.xhtml", html)

    def render_ncx(self) -> None:
        ncx = etree.Element(
            "ncx",
            nsmap={None: "http://www.daisy.org/z3986/2005/ncx/"},
            version="2005-1",
        )
        head = etree.SubElement(ncx, "head")
        for name, content in [
            ("dtb:uid", self.uuid),
            ("dtb:depth", "2"),
            ("dtb:totalPageCount", "0"),
            ("dtb:maxPageNumber", "0"),
        ]:
            m = etree.SubElement(head, "meta")
            m.set("name", name)
            m.set("content", content)
        doc_title = etree.SubElement(ncx, "docTitle")
        t = etree.SubElement(doc_title, "text")
        t.text = self.book["book"]["title"]
        nav_map = etree.SubElement(ncx, "navMap")
        order = 0

        def add_nav(parent, label: str, src: str) -> None:
            nonlocal order
            order += 1
            np = etree.SubElement(parent, "navPoint", id=f"navPoint-{order}", playOrder=str(order))
            nl = etree.SubElement(np, "navLabel")
            text = etree.SubElement(nl, "text")
            text.text = label
            c = etree.SubElement(np, "content")
            c.set("src", src)

        for item in self._toc_items():
            np = etree.SubElement(nav_map, "navPoint", id=f"navPoint-{order + 1}", playOrder=str(order + 1))
            order += 1
            nl = etree.SubElement(np, "navLabel")
            text = etree.SubElement(nl, "text")
            text.text = item["title"]
            c = etree.SubElement(np, "content")
            c.set("src", f"text/{item['id']}.xhtml#{item['id']}")
            for s in item["sections"]:
                order += 1
                snp = etree.SubElement(np, "navPoint", id=f"navPoint-{order}", playOrder=str(order))
                snl = etree.SubElement(snp, "navLabel")
                st = etree.SubElement(snl, "text")
                st.text = s["text"]
                sc = etree.SubElement(snp, "content")
                sc.set("src", f"text/{item['id']}.xhtml#{s['id']}")
        self._write_root_xml("toc.ncx", ncx)

    def render_opf(self) -> None:
        uid = self.uuid
        self.book["uuid"] = uid
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        pkg = etree.Element(
            f"{{{OPF}}}package",
            nsmap={None: OPF, "dc": DC},
            version="3.0",
        )
        pkg.set("unique-identifier", "BookId")
        pkg.set(f"{{{XML}}}lang", self.book["book"].get("language", "zh-CN"))
        metadata = etree.SubElement(pkg, f"{{{OPF}}}metadata")
        ident = etree.SubElement(metadata, f"{{{DC}}}identifier")
        ident.set("id", "BookId")
        ident.text = self.book["uuid"]
        for tag, text in [
            ("title", self.book["book"]["title"]),
            ("creator", "、".join(self.book["book"].get("authors", []))),
            ("publisher", self.book["book"].get("publisher", "")),
            ("language", self.book["book"].get("language", "zh-CN")),
            ("date", self.book["book"].get("date", "")),
            ("description", self.book["book"].get("description", "")),
        ]:
            if not text:
                continue
            el = etree.SubElement(metadata, f"{{{DC}}}{tag}")
            el.text = text
        modified = etree.SubElement(metadata, f"{{{OPF}}}meta")
        modified.set("property", "dcterms:modified")
        modified.text = now
        if any(a["id"] == "cover" for a in self.book.get("assets", [])):
            cover_meta = etree.SubElement(metadata, f"{{{OPF}}}meta")
            cover_meta.set("name", "cover")
            cover_meta.set("content", "cover-image")

        manifest = etree.SubElement(pkg, f"{{{OPF}}}manifest")
        items = [
            ("css", "styles.css", "text/css", None),
            ("ncx", "toc.ncx", "application/x-dtbncx+xml", None),
            ("nav", "nav.xhtml", "application/xhtml+xml", "nav"),
            ("cover", "text/cover.xhtml", "application/xhtml+xml", None),
            ("title", "text/title.xhtml", "application/xhtml+xml", None),
            ("toc", "text/toc.xhtml", "application/xhtml+xml", None),
        ]
        for c in self.chapters:
            props = "mathml" if self.math_used.get(c["id"]) else None
            items.append((c["id"], f"text/{c['id']}.xhtml", "application/xhtml+xml", props))
        for a in self.book.get("assets", []):
            href = "images/" + Path(a["path"]).name
            if a["id"] == "cover":
                items.append(("cover-image", href, a["media_type"], "cover-image"))
            else:
                items.append((a["id"], href, a["media_type"], None))
        for item_id, href, media_type, props in items:
            item = etree.SubElement(manifest, f"{{{OPF}}}item")
            item.set("id", item_id)
            item.set("href", href)
            item.set("media-type", media_type)
            if props:
                item.set("properties", props)

        spine = etree.SubElement(pkg, f"{{{OPF}}}spine")
        spine.set("toc", "ncx")
        for ref in ["cover", "title", "toc"] + [c["id"] for c in self.chapters]:
            itemref = etree.SubElement(spine, f"{{{OPF}}}itemref")
            itemref.set("idref", ref)
        (self.out_dir / "content.opf").write_bytes(
            etree.tostring(pkg, xml_declaration=True, encoding="UTF-8", pretty_print=True)
        )

    # ------------------------------------------------------------------
    # css
    # ------------------------------------------------------------------
    def render_css(self) -> None:
        css = """@charset "utf-8";
@namespace epub "http://www.idpf.org/2007/ops";

body {
    font-family: "Songti SC", "SimSun", "STSong", "Noto Serif CJK SC", "Source Han Serif SC", serif;
    font-size: 1em;
    line-height: 1.75;
    color: #1a1a1a;
    margin: 0;
    padding: 0 0.5em;
    text-align: justify;
}

section.chapter {
    break-before: page;
    page-break-before: always;
}

h1.chapter-title {
    font-size: 1.7em;
    font-weight: bold;
    text-align: center;
    margin: 2em 0 2.2em 0;
    text-indent: 0;
}

h1.chapter-title .chapter-num,
h1.chapter-title .chapter-name {
    display: block;
}

h1.chapter-title .chapter-num {
    font-size: 1.1em;
    letter-spacing: 0.2em;
    color: #444;
    margin-bottom: 0.35em;
}

h2.section-title {
    font-size: 1.25em;
    font-weight: bold;
    text-align: center;
    margin: 1.8em 0 0.9em 0;
    text-indent: 0;
    break-after: avoid;
    page-break-after: avoid;
}

h3.subhead {
    font-size: 1.05em;
    font-weight: bold;
    margin: 1.2em 0 0.5em 0;
    text-indent: 0;
    break-after: avoid;
    page-break-after: avoid;
}

p {
    text-indent: 2em;
    margin: 0.35em 0;
}

p.signature {
    text-indent: 0;
    text-align: right;
    margin: 0.3em 0;
}

p.center {
    text-indent: 0;
    text-align: center;
}

blockquote {
    margin: 0.8em 2em;
    font-size: 0.95em;
}

p.attribution {
    text-indent: 0;
    text-align: right;
}

.chapter-separator {
    margin: 3em 0 1em;
    text-align: center;
    letter-spacing: 0.6em;
    color: #666;
    text-indent: 0;
}

span.pagebreak {
    display: none;
}

a.noteref {
    font-size: 0.75em;
    line-height: 0;
    vertical-align: super;
    text-decoration: none;
}

section.chapter-notes {
    margin-top: 2.5em;
    padding-top: 0.8em;
    border-top: 1px solid #999;
    font-size: 0.88em;
    line-height: 1.55;
    color: #333;
}

/* Some readers (notably Readest) treat epub:type="footnote" as popup-only and
   inject `aside[epub|type~="footnote"] { display: none; }` into the reading
   view.  Keep the chapter-end notes visible as well; the noteref popup still
   works in those readers.  The higher specificity beats their normal rule. */
section.chapter-notes,
section.chapter-notes aside.note,
section.chapter-notes aside[epub|type~="footnote"] {
    display: block !important;
    visibility: visible !important;
    height: auto !important;
}

p.notes-title {
    text-indent: 0;
    font-weight: bold;
    margin: 0 0 0.6em 0;
}

aside.note {
    margin: 0.35em 0 0.35em 1.6em;
    text-indent: -1.6em;
    break-inside: avoid;
    page-break-inside: avoid;
}

aside.note p {
    text-indent: -1.6em;
    margin: 0;
}

span.note-number {
    display: inline-block;
    width: 1.6em;
    text-indent: 0;
    font-weight: bold;
}

a.backref {
    text-decoration: none;
    font-size: 0.9em;
    margin-left: 0.25em;
}

figure.figure {
    margin: 1em 0;
    text-align: center;
    break-inside: avoid;
    page-break-inside: avoid;
}

figure.figure img {
    max-width: 100%;
    height: auto;
    /* LaTeX SVGs are transparent; keep them readable in dark-mode readers. */
    background: #fff;
}

figure.figure figcaption {
    font-size: 0.85em;
    color: #555;
    margin-top: 0.35em;
    text-indent: 0;
}

/* tables (simple structured tables and cleaned HTML tables) */
table.book-table.multihead tr:nth-child(2) td,
table.book-table.multihead tr:nth-child(2) th {
    font-weight: bold;
}

/* Editorial note for a missing page in the source scan. */
p.lacuna {
    text-indent: 0;
    margin: 0.9em 0;
    text-align: center;
    font-size: 0.88em;
    color: #666;
}

div.table-wrap {
    margin: 1.2em 0;
    break-inside: avoid;
    page-break-inside: avoid;
    overflow-x: auto;
}

p.table-caption {
    text-indent: 0;
    font-size: 0.9em;
    margin: 0 0 0.35em 0;
    text-align: left;
}

table.book-table {
    border-collapse: collapse;
    margin: 0 auto;
    font-size: 0.82em;
    line-height: 1.45;
}

table.book-table td,
table.book-table th {
    border: 1px solid #666;
    padding: 0.35em 0.55em;
    text-align: center;
    vertical-align: middle;
    text-indent: 0;
}

table.book-table tr:first-child td,
table.book-table tr:first-child th {
    font-weight: bold;
}

table.book-table math {
    font-size: 1em;
}

/* Native bracket-span figure (e.g. the three overlapping capital circulation
   forms drawn over one cycle sequence); brackets are CSS borders. */
figure.brackets {
    margin: 1.4em 0;
    text-align: center;
    break-inside: avoid;
    page-break-inside: avoid;
    overflow-x: auto;
}

figure.brackets .br-grid {
    display: grid;
    justify-content: center;
    align-items: center;
    column-gap: 0;
    row-gap: 0.16em;
    font-size: 0.95em;
    line-height: 1.4;
}

figure.brackets .br-seq {
    white-space: nowrap;
    /* the cycle sequence is a Latin/symbol line (G—W…P…W′—G′); a Latin serif
       keeps the em dashes and primes tight instead of full-width CJK forms */
    font-family: "Times New Roman", "Nimbus Roman", "Liberation Serif", Georgia, serif;
}

figure.brackets .br-item {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    min-height: 1.55em;
}

figure.brackets .br-label {
    font-size: 0.85em;
    padding: 0.05em 0.1em;
    white-space: nowrap;
}

figure.brackets .br-line {
    position: relative;
    display: block;
    width: 100%;
    height: 0;
}

figure.brackets .br-above .br-line {
    border-top: 1.5px solid currentColor;
}

figure.brackets .br-below .br-line {
    border-bottom: 1.5px solid currentColor;
}

figure.brackets .br-above .br-line::before,
figure.brackets .br-above .br-line::after {
    content: "";
    position: absolute;
    top: 0;
    height: 0.45em;
    border-left: 1.5px solid currentColor;
}

figure.brackets .br-below .br-line::before,
figure.brackets .br-below .br-line::after {
    content: "";
    position: absolute;
    bottom: 0;
    height: 0.45em;
    border-left: 1.5px solid currentColor;
}

figure.brackets .br-line::before { left: 0; }
figure.brackets .br-line::after { right: 0; }

/* Native exchange diagrams (两大部类/副类交换图式): boxes + connector lines
   are drawn by a CSS grid, formulas are inline MathML, no scanned image. */
figure.exchange {
    margin: 1.4em 0;
    text-align: center;
    break-inside: avoid;
    page-break-inside: avoid;
    overflow-x: auto;
}

figure.exchange .ex-grid {
    display: grid;
    justify-content: center;
    align-items: center;
    column-gap: 0.28em;
    row-gap: 1.05em;
    font-size: 0.95em;
    line-height: 1.45;
}

figure.exchange .ex-label {
    font-weight: bold;
    padding-right: 0.35em;
    text-align: right;
    white-space: nowrap;
}

figure.exchange .ex-cell {
    white-space: nowrap;
    text-align: left;
}

figure.exchange .ex-box {
    display: inline-block;
    border: 1.5px solid currentColor;
    padding: 0.18em 0.4em;
    border-radius: 0.12em;
}

figure.exchange .ex-link {
    justify-self: center;
    align-self: stretch;
    width: 0;
    min-height: 1.1em;
    border-left: 1.5px solid currentColor;
}

figure.exchange .ex-brace {
    justify-self: center;
    align-self: stretch;
    width: 0.5em;
    border-right: 1.5px solid currentColor;
    border-radius: 0 0.55em 0.55em 0 / 0 1em 1em 0;
}

figure.exchange .ex-sum {
    text-align: left;
    padding-left: 0.15em;
    white-space: nowrap;
}

/* Native workday diagrams (no images, no SVG) */
figure.workday {
    margin: 1.4em 0;
    text-align: center;
    break-inside: avoid;
    page-break-inside: avoid;
}

figure.workday .wd {
    position: relative;
    height: 10em;
    margin: 0 3em;
    color: inherit;
}

.workday .wd-label {
    position: absolute;
    top: 0;
    transform: translateX(-50%);
    font-size: 0.82em;
    white-space: nowrap;
}

.workday .wd-label.first {
    transform: none;
}

.workday .wd-label.last {
    transform: translateX(-100%);
}

.workday .wd-axis {
    position: absolute;
    left: 0;
    right: 0;
    top: 3.2em;
    border-top: 1.6px solid currentColor;
}

.workday .wd-tick {
    position: absolute;
    top: 2.35em;
    height: 0.85em;
    border-left: 1.3px solid currentColor;
}

.workday .wd-dash {
    position: absolute;
    top: 2.2em;
    height: 3.2em;
    border-left: 1.2px dashed currentColor;
}

.workday .wd-arrow {
    position: absolute;
    top: 2.9em;
    transform: translateX(-50%);
    font-size: 1.15em;
    line-height: 1;
}

.workday .wd-seg {
    position: absolute;
    top: 4.35em;
    height: 1.15em;
    border-bottom: 1.3px solid currentColor;
    border-left: 1.3px solid currentColor;
    border-right: 1.3px solid currentColor;
    border-radius: 0 0 0.45em 0.45em;
}

.workday .wd-seg span {
    position: absolute;
    left: 50%;
    top: 1.55em;
    transform: translateX(-50%);
    white-space: nowrap;
    font-size: 0.82em;
}

figure.workday figcaption {
    font-size: 0.82em;
    color: inherit;
    opacity: 0.72;
    margin-top: 0.4em;
}

@media (max-width: 480px) {
    figure.workday .wd {
        margin: 0 1.8em;
    }
    .workday .wd-label,
    .workday .wd-seg span {
        font-size: 0.72em;
    }
}

div.math-block {
    text-align: center;
    margin: 0.9em 0;
    overflow-x: auto;
    text-indent: 0;
    break-inside: avoid;
    page-break-inside: avoid;
}

/* Keep a multi-row MathML formula together on one page. */
div.math-block math,
math {
    break-inside: avoid;
    page-break-inside: avoid;
}

math {
    font-family: "STIX Two Math", "Cambria Math", "Latin Modern Math", serif;
    font-size: 1.02em;
}

span.math-fallback {
    color: #a33;
    font-family: monospace;
}

/* cover */
body[epub|type="cover"] {
    padding: 0;
    margin: 0;
}

div.cover {
    margin: 0;
    padding: 0;
    text-align: center;
}

div.cover img {
    max-width: 100%;
    max-height: 100vh;
}

/* title page */
section.title-page {
    text-align: center;
    margin-top: 18%;
}

p.series-name {
    font-size: 0.95em;
    color: #555;
    letter-spacing: 0.1em;
    margin: 0 0 1.5em 0;
    text-indent: 0;
}

h1.book-title {
    font-size: 2.2em;
    font-weight: bold;
    margin: 0.4em 0 0.2em 0;
    letter-spacing: 0.08em;
    text-indent: 0;
}

p.book-edition {
    font-size: 1.2em;
    margin-bottom: 2em;
    text-indent: 0;
    letter-spacing: 0.05em;
}

p.book-author {
    font-size: 1.15em;
    margin: 1.5em 0;
    letter-spacing: 0.06em;
    text-indent: 0;
}

p.book-publisher {
    font-size: 1em;
    color: #444;
    margin-top: 4em;
    letter-spacing: 0.06em;
    text-indent: 0;
}

p.preview-note {
    font-size: 0.85em;
    color: #777;
    margin-top: 3em;
    text-indent: 0;
    letter-spacing: 0.05em;
}

/* toc */
h1.toc-title {
    text-align: center;
    font-size: 1.6em;
    font-weight: bold;
    letter-spacing: 0.3em;
    margin: 1.2em 0 2em 0;
    text-indent: 0;
}

nav.toc-list ol {
    list-style: none;
    margin: 0;
    padding: 0;
}

nav.toc-list > ol > li.chapter-item {
    margin: 1.15em 0 0.25em 0;
    font-size: 1.05em;
    font-weight: bold;
    border-bottom: 1px solid #e0e0e0;
    padding-bottom: 0.15em;
}

nav.toc-list li.front-item {
    margin: 0.4em 0;
    font-size: 1.02em;
    font-weight: bold;
}

nav.toc-list li.section-item {
    margin: 0.28em 0 0.28em 1.6em;
    font-size: 0.94em;
    color: #333;
    font-weight: normal;
}

nav.toc-list a {
    text-decoration: none;
    color: #1a1a1a;
}
"""
        (self.out_dir / "styles.css").write_text(css, encoding="utf-8")

    # ------------------------------------------------------------------
    # assets / packaging helpers
    # ------------------------------------------------------------------
    def copy_assets(self) -> None:
        self.images_dir.mkdir(parents=True, exist_ok=True)
        # Drop images from a previous build that are no longer in the manifest.
        for stale in self.images_dir.glob("*"):
            if stale.is_file():
                stale.unlink()
        for a in self.book.get("assets", []):
            src = ROOT / a["path"]
            if not src.exists():
                self.warnings.append(f"missing asset file {src}")
                continue
            shutil.copy2(src, self.images_dir / src.name)

    def render(self) -> None:
        self.text_dir.mkdir(parents=True, exist_ok=True)
        self.images_dir.mkdir(parents=True, exist_ok=True)
        # clean stale generated files
        for p in self.text_dir.glob("*.xhtml"):
            p.unlink()
        for stale in (self.text_dir / "nav.xhtml", self.text_dir / "toc.ncx"):
            if stale.exists():
                stale.unlink()
        self.apply_overrides()
        self.render_cover()
        self.render_title()
        self.render_toc()
        for chapter in self.chapters:
            self.render_chapter(chapter)
        self.render_nav()
        self.render_ncx()
        self.render_opf()
        self.render_css()
        self.copy_assets()

        report = {
            "chapters": [c["id"] for c in self.chapters],
            "mathml": {k: bool(v) for k, v in self.math_used.items()},
            "math_fallbacks": self.math_fallbacks,
            "exchange_diagrams": self.exchange_diagrams,
            "overrides_applied": self.overrides_applied,
            "overrides_unmatched": self.overrides_unmatched,
            "warnings": self.warnings,
            "uuid": self.book.get("uuid"),
        }
        report_path = ROOT / "reports" / "render.json"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(
            f"rendered {len(self.chapters)} chapters, mathml={report['mathml']}, "
            f"fallbacks={len(self.math_fallbacks)}, warnings={len(self.warnings)}",
            flush=True,
        )

        # overrides-applied report
        (ROOT / "reports" / "overrides-applied.json").write_text(
            json.dumps(
                {"applied": self.overrides_applied, "unmatched": self.overrides_unmatched},
                ensure_ascii=False,
                indent=1,
            ),
            encoding="utf-8",
        )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ir", default="ir")
    ap.add_argument("--out", default="build/OEBPS")
    ap.add_argument("--overrides", default="overrides.json")
    args = ap.parse_args()
    renderer = Renderer(ROOT / args.ir, ROOT / args.out, ROOT / args.overrides)
    renderer.render()


if __name__ == "__main__":
    main()
