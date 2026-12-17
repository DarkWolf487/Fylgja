#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
python3 -m unittest discover -s tests -v
VERSION="$(python3 -c 'import tomllib; print(tomllib.load(open("pyproject.toml", "rb"))["project"]["version"])')"
BUILD_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/fylgja-package.XXXXXX")"
trap 'rm -rf "$BUILD_ROOT"' EXIT

python3 -m venv "$BUILD_ROOT/venv"
"$BUILD_ROOT/venv/bin/python" -m pip install \
  --disable-pip-version-check pyinstaller==6.22.3
"$BUILD_ROOT/venv/bin/pyinstaller" \
  --noconfirm \
  --clean \
  --windowed \
  --name Fylgja \
  --paths "$PWD" \
  --distpath "$BUILD_ROOT/dist" \
  --workpath "$BUILD_ROOT/work" \
  --specpath "$BUILD_ROOT/spec" \
  fylgja/app.py

mkdir -p dist/artifacts
tar -C "$BUILD_ROOT/dist" \
  -czf "dist/artifacts/Fylgja-v${VERSION}-linux-x86_64.tar.gz" Fylgja
sha256sum "dist/artifacts/Fylgja-v${VERSION}-linux-x86_64.tar.gz" \
  > "dist/artifacts/Fylgja-v${VERSION}-linux-x86_64.tar.gz.sha256"
