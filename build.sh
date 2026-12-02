#!/usr/bin/env bash
# Build a book project: OCR page JSON -> Book IR -> XHTML -> EPUB 3 -> QA.
#
# Usage:
#   ./build.sh [PROJECT_DIR]
#
# The project directory must contain chapters.yaml and ocr/; everything is
# generated relative to it.  Optional environment variables:
#   PY          Python interpreter (default: .venv/bin/python, else python3)
#   BOOK_PDF    source PDF; when set, page PNGs and cover assets are regenerated
#   EPUB        output path (default: dist/book.epub)
#   REF_EPUB    optional reference EPUB for the text-diff QA report
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CALLER="$(pwd)"
PROJECT="${1:-$ROOT/examples/political-economy}"
if [[ "$PROJECT" != /* ]]; then
    PROJECT="$CALLER/$PROJECT"
fi
if [[ ! -d "$PROJECT" ]]; then
    echo "no such project: $PROJECT" >&2
    exit 1
fi
PROJECT="$(cd "$PROJECT" && pwd)"

if [[ -z "${PY:-}" ]]; then
    if [[ -x "$ROOT/.venv/bin/python" ]]; then
        PY="$ROOT/.venv/bin/python"
    else
        PY="python3"
    fi
fi
BOOK_PDF="${BOOK_PDF:-}"
if [[ -n "$BOOK_PDF" && "$BOOK_PDF" != /* ]]; then
    BOOK_PDF="$(pwd)/$BOOK_PDF"
fi
REF_EPUB="${REF_EPUB:-}"

cd "$PROJECT"
if [[ ! -f chapters.yaml ]]; then
    echo "chapters.yaml not found in $PROJECT" >&2
    exit 1
fi

if [[ -z "${EPUB:-}" ]]; then
    EPUB="$("$PY" - <<'PYEOF'
import yaml
with open("chapters.yaml", encoding="utf-8") as fh:
    cfg = yaml.safe_load(fh)
print(cfg.get("output", "dist/book.epub"))
PYEOF
)"
fi
if [[ "$EPUB" != /* ]]; then
    EPUB="$PROJECT/$EPUB"
fi

run() {
    echo "== $* =="
    "$@"
}

if [[ -n "$BOOK_PDF" ]]; then
    if [[ ! -f "$BOOK_PDF" ]]; then
        echo "BOOK_PDF not found: $BOOK_PDF" >&2
        exit 1
    fi
    PAGE_SPEC="$("$PY" - <<'PYEOF'
import yaml
with open("chapters.yaml", encoding="utf-8") as fh:
    cfg = yaml.safe_load(fh)
print(cfg["book"]["source"]["pages"])
PYEOF
)"
    run "$PY" "$ROOT/tools/render_pages.py" --pdf "$BOOK_PDF" --pages "$PAGE_SPEC" --out pages --dpi 300
    run "$PY" "$ROOT/tools/make_assets.py" --pdf "$BOOK_PDF" --chapters chapters.yaml --assets assets
else
    echo "== BOOK_PDF not set: reusing ocr/ and assets/ (page rendering skipped) =="
fi

run "$PY" "$ROOT/tools/build_ir.py" \
    --ocr ocr --chapters chapters.yaml --out ir --report reports/ir_build.json
run "$PY" "$ROOT/tools/validate_ir.py" \
    --ir ir --schema "$ROOT/schema/book-ir.schema.json" --out reports/qa_ir.json
run "$PY" "$ROOT/tools/render_xhtml.py" \
    --ir ir --out build/OEBPS --overrides overrides.json
run "$PY" "$ROOT/tools/pack_epub.py" --build build --out "$EPUB"
run "$PY" "$ROOT/tools/qa_epub.py" \
    --epub "$EPUB" --build build/OEBPS --out reports/qa_epub.json

if [[ -n "$REF_EPUB" ]]; then
    run "$PY" "$ROOT/tools/diff_text.py" --ref-epub "$REF_EPUB" --out reports/text_diff.json
fi

run "$PY" "$ROOT/tools/qa_combine.py"

echo "== sync preview_xhtml =="
rm -rf preview_xhtml
cp -R build/OEBPS preview_xhtml

echo "done: $EPUB"
echo "intermediate XHTML: $PROJECT/preview_xhtml/text/ (also build/OEBPS/text/)"
