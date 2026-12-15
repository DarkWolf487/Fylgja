# Build and Packaging

## Source launch

```bash
cd /root/fylgja
python3 -m fylgja.app
```

## Tests

```bash
python3 -m unittest discover -s tests -v
```

## Desktop package

PyInstaller 6.22.3 was installed in the project `.venv` and produced the following
one-folder bundle:

- `dist/Fylgja/Fylgja`
- `dist/artifacts/Fylgja-v0.1.0-linux-x86_64.tar.gz`
- `dist/artifacts/Fylgja-v0.1.0-linux-x86_64.tar.gz.sha256`

Build again with:

```bash
cd /root/fylgja
python3 -m venv .venv
.venv/bin/python -m pip install pyinstaller==6.22.3
.venv/bin/pyinstaller --noconfirm --clean --windowed --name Fylgja fylgja/app.py
mkdir -p dist/artifacts
tar -C dist -czf dist/artifacts/Fylgja-v0.1.0-linux-x86_64.tar.gz Fylgja
sha256sum dist/artifacts/Fylgja-v0.1.0-linux-x86_64.tar.gz \
  > dist/artifacts/Fylgja-v0.1.0-linux-x86_64.tar.gz.sha256
```

The package does not include mutable database, logs, configuration, Vault documents,
or model files. Those remain in `~/.local/share/Fylgja` by default.
