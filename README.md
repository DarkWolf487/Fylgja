# Fylgja

Fylgja v0.1.1 is a local-first desktop application for chat, local memory, a protected
Creator Vault, GGUF model registration, and controlled development workflows. It
starts and remains usable with no model or inference runtime installed. The core
requires no cloud AI, API key, network service, hosted database, or telemetry.

## Run from source

Requirements: Python 3.12, Tkinter, and a compatible Linux desktop session.

```bash
python3 -m fylgja.app
```

The default user data is stored under the platform's user-data directory (normally
`~/.local/share/Fylgja`). The default model directory is `~/fylgja/models/`; it is
created automatically and can be changed in Model Management. Import requires no
download: choose copy, move, or register-in-place for a local GGUF file.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

## Linux desktop archive

Build and test the versioned one-folder archive with:

```bash
bash scripts/build_desktop.sh
```

This downloads PyInstaller as a build-only tool. The application runtime remains
offline-capable and has no model-weight dependency.

Artifact:

- `dist/artifacts/Fylgja-v0.1.1-linux-x86_64.tar.gz`
- `dist/artifacts/Fylgja-v0.1.1-linux-x86_64.tar.gz.sha256`

Extract and launch:

```bash
tar -xzf dist/artifacts/Fylgja-v0.1.1-linux-x86_64.tar.gz
./Fylgja/Fylgja
```

The archive is not a system installer. Remove the extracted `Fylgja` directory to
uninstall; user data, Vault documents, model files, and settings are stored outside
the application bundle and are not removed.

## Local model documentation

See [`docs/LOCAL_MODELS.md`](docs/LOCAL_MODELS.md) and
[`docs/MODEL_MANAGEMENT.md`](docs/MODEL_MANAGEMENT.md) for storage, import, backend,
and inference-validation behavior.
