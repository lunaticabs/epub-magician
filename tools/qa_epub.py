#!/usr/bin/env python3
"""QA an EPUB: XHTML well-formedness, internal links, OPF/NCX, zip layout, epubcheck."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import zipfile
from pathlib import Path

from lxml import etree

ROOT = Path.cwd()
XHTML = "http://www.w3.org/1999/xhtml"
OPF = "http://www.idpf.org/2007/opf"
NCX = "http://www.daisy.org/z3986/2005/ncx/"


def parse(path: Path) -> etree._Element:
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    return etree.parse(str(path), parser).getroot()


def local(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--epub", default="dist/book.epub")
    ap.add_argument("--build", default="build/OEBPS")
    ap.add_argument("--out", default="reports/qa_epub.json")
    ap.add_argument("--epubcheck", default=str(Path(__file__).resolve().parent / "epubcheck" / "epubcheck.jar"))
    args = ap.parse_args()

    epub = ROOT / args.epub
    oebps = ROOT / args.build
    errors: list[str] = []
    warnings: list[str] = []
    stats = {"xhtml": 0, "ids": 0, "links": 0, "images": 0, "manifest": 0, "spine": 0}

    ids_by_file: dict[str, set[str]] = {}
    hrefs: list[tuple[str, str]] = []
    image_hrefs: list[tuple[str, str]] = []

    for path in sorted(oebps.rglob("*.xhtml")):
        rel = path.relative_to(oebps).as_posix()
        stats["xhtml"] += 1
        try:
            root = parse(path)
        except Exception as exc:
            errors.append(f"{rel}: XML parse error: {exc}")
            continue
        ids = [el.get("id") for el in root.iter() if el.get("id")]
        dup = {i for i in ids if ids.count(i) > 1}
        if dup:
            errors.append(f"{rel}: duplicate ids {sorted(dup)}")
        ids_by_file[rel] = set(ids)
        stats["ids"] += len(ids)
        for el in root.iter():
            if el.get("id") and el.get("id") not in ids_by_file[rel]:
                pass
            for attr in ("href", "src"):
                val = el.get(attr)
                if not val:
                    continue
                tag = local(el.tag)
                if attr == "href" and tag == "link":
                    continue
                if val.startswith(("http:", "https:", "mailto:", "tel:", "data:")):
                    continue
                if val.startswith("#"):
                    hrefs.append((rel, val))
                elif attr == "href":
                    hrefs.append((rel, val))
                elif attr == "src":
                    image_hrefs.append((rel, val))
        # collect link/img from CSS too? handled separately

    for rel, href in hrefs:
        stats["links"] += 1
        target, _, frag = href.partition("#")
        if not target:
            target = Path(rel).name
        target_path = (oebps / Path(rel).parent / target).resolve()
        try:
            target_rel = target_path.relative_to(oebps.resolve()).as_posix()
        except ValueError:
            errors.append(f"{rel}: link escapes OEBPS: {href}")
            continue
        if target_rel.endswith(".xhtml"):
            if target_rel not in ids_by_file:
                errors.append(f"{rel}: link target missing: {href}")
            elif frag and frag not in ids_by_file[target_rel]:
                errors.append(f"{rel}: missing fragment #{frag} in {target_rel}")
        else:
            if not target_path.exists():
                errors.append(f"{rel}: link target missing: {href}")

    for rel, src in image_hrefs:
        stats["images"] += 1
        target = (oebps / Path(rel).parent / src).resolve()
        if not target.exists():
            errors.append(f"{rel}: image missing: {src}")

    # OPF
    opf_path = oebps / "content.opf"
    try:
        opf = parse(opf_path)
    except Exception as exc:
        errors.append(f"content.opf: {exc}")
        opf = None
    manifest: dict[str, dict] = {}
    if opf is not None:
        for item in opf.iter(f"{{{OPF}}}item"):
            iid = item.get("id")
            href = item.get("href")
            mt = item.get("media-type")
            manifest[iid] = {"href": href, "media_type": mt, "properties": item.get("properties")}
            stats["manifest"] += 1
            p = (oebps / href).resolve()
            if not p.exists():
                errors.append(f"content.opf: manifest href missing: {href}")
            if mt == "application/xhtml+xml" and not href.endswith(".xhtml"):
                warnings.append(f"content.opf: {iid} media-type xhtml but href {href}")
            if href.endswith(".png") and mt != "image/png":
                errors.append(f"content.opf: {iid} wrong media-type {mt}")
            if href.endswith(".jpg") and mt != "image/jpeg":
                errors.append(f"content.opf: {iid} wrong media-type {mt}")
            if href.endswith(".svg") and mt != "image/svg+xml":
                errors.append(f"content.opf: {iid} wrong media-type {mt}")
        spine = [el.get("idref") for el in opf.iter(f"{{{OPF}}}itemref")]
        stats["spine"] = len(spine)
        for idref in spine:
            if idref not in manifest:
                errors.append(f"content.opf: spine idref missing from manifest: {idref}")
        cover_has_image = False
        cover_path = oebps / "text" / "cover.xhtml"
        if cover_path.exists():
            cover_has_image = bool(
                parse(cover_path).xpath("//*[local-name()='img']")
            )
        if cover_has_image:
            if opf.find(f".//{{{OPF}}}meta[@name='cover']") is None:
                warnings.append("content.opf: no <meta name='cover'>")
            if "cover-image" not in {m.get("properties") for m in manifest.values()}:
                warnings.append("content.opf: no cover-image property")

    # NCX
    try:
        ncx = parse(oebps / "toc.ncx")
        for c in ncx.iter(f"{{{NCX}}}content"):
            src = c.get("src")
            target, _, frag = (src or "").partition("#")
            if not target or not target.endswith(".xhtml"):
                warnings.append(f"toc.ncx: odd src {src}")
                continue
            if not (oebps / target).exists():
                errors.append(f"toc.ncx: missing {src}")
            elif frag and frag not in ids_by_file.get(target, set()):
                errors.append(f"toc.ncx: missing fragment #{frag} in {target}")
    except Exception as exc:
        errors.append(f"toc.ncx: {exc}")

    # ZIP layout
    try:
        with zipfile.ZipFile(epub) as zf:
            infos = zf.infolist()
            if not infos:
                errors.append("EPUB is empty")
            else:
                first = infos[0]
                if first.filename != "mimetype":
                    errors.append(f"first zip entry is {first.filename}, not mimetype")
                if first.compress_type != zipfile.ZIP_STORED:
                    errors.append("mimetype entry is compressed")
                if zf.read("mimetype") != b"application/epub+zip":
                    errors.append("mimetype content is wrong")
            if "META-INF/container.xml" not in zf.namelist():
                errors.append("missing META-INF/container.xml")
            for name in zf.namelist():
                if name.endswith("/"):
                    continue
                if name.startswith("OEBPS/") and not (oebps / name[6:]).exists():
                    warnings.append(f"zip has {name} not in build dir")
    except Exception as exc:
        errors.append(f"zip check failed: {exc}")

    # epubcheck
    epubcheck_ok = None
    epubcheck_out = ""
    jar = ROOT / args.epubcheck
    if jar.exists() and epub.exists():
        try:
            proc = subprocess.run(
                ["java", "-jar", str(jar), str(epub)],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
            )
        except FileNotFoundError:
            warnings.append("java not found; epubcheck skipped")
        else:
            epubcheck_out = (proc.stdout or "") + (proc.stderr or "")
            epubcheck_ok = proc.returncode == 0
            if not epubcheck_ok:
                errors.append(f"epubcheck failed (exit {proc.returncode})")
    else:
        warnings.append("epubcheck jar or EPUB missing; skipped")

    report = {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "stats": stats,
        "epubcheck_ok": epubcheck_ok,
        "epubcheck": epubcheck_out[-12000:],
    }
    out = ROOT / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"EPUB QA: {len(errors)} errors, {len(warnings)} warnings -> {out}", flush=True)
    for e in errors[:20]:
        print("  ERROR", e, flush=True)
    for w in warnings[:10]:
        print("  WARN ", w, flush=True)
    if epubcheck_out:
        print("\n".join(epubcheck_out.strip().splitlines()[-12:]), flush=True)
    if errors:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
