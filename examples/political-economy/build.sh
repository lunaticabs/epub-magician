#!/usr/bin/env bash
# Build the 政治经济学概论 example.
#
# The committed input is ocr/ (PaddleOCR-VL page JSON), chapters.yaml and
# overrides.json; no PDF is needed.  To regenerate page PNGs and the cover from
# a local PDF, pass it explicitly:
#
#   BOOK_PDF=/path/to/source.pdf ./build.sh
set -euo pipefail
cd "$(dirname "$0")"
exec ../../build.sh .
