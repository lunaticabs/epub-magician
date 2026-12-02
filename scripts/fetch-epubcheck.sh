#!/usr/bin/env bash
# Download epubcheck into tools/epubcheck/.  qa_epub.py picks it up there.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEST="$ROOT/tools/epubcheck"
VERSION="${EPUBCHECK_VERSION:-5.4.0}"

if [[ -f "$DEST/epubcheck.jar" ]]; then
    echo "epubcheck already present: $DEST/epubcheck.jar"
    exit 0
fi

command -v java >/dev/null 2>&1 || echo "warning: java not found on PATH" >&2
command -v curl >/dev/null 2>&1 || { echo "curl is required" >&2; exit 1; }
command -v unzip >/dev/null 2>&1 || { echo "unzip is required" >&2; exit 1; }

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

URL="https://github.com/w3c/epubcheck/releases/download/v${VERSION}/epubcheck-${VERSION}.zip"
echo "downloading $URL"
curl -fL --retry 3 -o "$TMP/epubcheck.zip" "$URL"
unzip -q "$TMP/epubcheck.zip" -d "$TMP"
mkdir -p "$DEST"
cp -R "$TMP/epubcheck-${VERSION}/." "$DEST/"
echo "installed epubcheck $VERSION -> $DEST"
