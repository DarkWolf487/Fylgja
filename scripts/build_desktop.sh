#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
python3 -m unittest discover -s tests -v
rm -rf build dist
python3 -m venv .venv
.venv/bin/python -m pip install --disable-pip-version-check pyinstaller==6.22.3
.venv/bin/pyinstaller --noconfirm --clean --windowed --name Fylgja fylgja/app.py
mkdir -p dist/artifacts
tar -C dist -czf dist/artifacts/Fylgja-v0.1.0-linux-x86_64.tar.gz Fylgja
sha256sum dist/artifacts/Fylgja-v0.1.0-linux-x86_64.tar.gz \
  > dist/artifacts/Fylgja-v0.1.0-linux-x86_64.tar.gz.sha256
