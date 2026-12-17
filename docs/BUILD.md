# Build and Packaging

## Source launch and tests

```bash
python3 -m fylgja.app
python3 -m unittest discover -s tests -v
```

Core runtime uses the Python standard library and Tkinter. It does not need a model
file, remote inference, or network access.

## Linux desktop archive

Build with:

```bash
bash scripts/build_desktop.sh
```

The script runs the full test suite, creates a temporary build environment, installs
the pinned PyInstaller build tool, and builds an isolated one-folder executable. It
does not delete the repository's existing `build/` or `dist/` contents. The
versioned archive and SHA-256 sidecar are written under `dist/artifacts/`.

The v0.1.1 development artifact:

- `dist/artifacts/Fylgja-v0.1.1-linux-x86_64.tar.gz`
- SHA-256: `c3db0d97eca5570a2ef2e7b90476f47d8891245577e8dd14ca96c9358428d8bf`
- Size: 13,537,879 bytes

Verify and run:

```bash
sha256sum -c dist/artifacts/Fylgja-v0.1.1-linux-x86_64.tar.gz.sha256
tar -xzf dist/artifacts/Fylgja-v0.1.1-linux-x86_64.tar.gz
./Fylgja/Fylgja
```

The archive is a portable one-folder bundle, not a `.deb` or system installer. To
uninstall, remove the extracted application folder. This does not remove user data.
The SQLite database, configuration, Vault, logs, workspace, and model files remain in
writable user directories (normally `~/.local/share/Fylgja` and `~/fylgja/models/`).

The package contains no GGUF weights. Fresh-launch smoke testing verified that an
empty model registry starts, the database passes `PRAGMA integrity_check`, the Vault
directory remains empty, and the default model directory is created. Upgrade behavior
is designed around data being outside the bundle; no destructive migration or
overwrite of user data is performed by package extraction.

PyInstaller and its transitive packages are build-only. A later packaging run may
download those dependencies; installed Fylgja has no required cloud or network
service.
