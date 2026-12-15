# Fylgja

Fylgja v0.1 is a local-first desktop application for chat, local memory, a protected
Creator Vault, local GGUF model registration, and controlled development workflows.
The core has no mandatory network, cloud AI, hosted database, API key, or telemetry
dependency.

## Run from source

Requirements:

- Python 3.12
- Tkinter
- Linux X11 or a compatible desktop session

```bash
cd /root/fylgja
python3 -m fylgja.app
```

Tkinter is provided by the detected system Python. No third-party Python package is
required for the core or tests.

## Test

```bash
cd /root/fylgja
python3 -m unittest discover -s tests -v
```

## Desktop package

The versioned development archive is:

- `/root/fylgja/dist/artifacts/Fylgja-v0.1.0-linux-x86_64.tar.gz`
- `/root/fylgja/dist/artifacts/Fylgja-v0.1.0-linux-x86_64.tar.gz.sha256`

Run it with:

```bash
cd /root/fylgja
tar -xzf dist/artifacts/Fylgja-v0.1.0-linux-x86_64.tar.gz -C dist
./dist/Fylgja/Fylgja
```

This archive is a one-folder executable bundle, not a system installer or package
manager installation. User data is stored under the operating-system user data
directory, normally `~/.local/share/Fylgja`.
