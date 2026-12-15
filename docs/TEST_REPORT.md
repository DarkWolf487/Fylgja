# Test Report

Date: 2026-12-15

## Automated tests

Command:

```text
python3 -m unittest discover -s tests -v
```

Result: 20 tests executed, 20 passed, 0 failed.

Coverage includes startup, migrations, restart persistence, chat no-model behavior,
memory update/search, Vault CRUD/import/authorization/symlinks/integrity, model
registry success/failure, execution capture/timeouts/path rules, audit persistence,
development approval/rejection/checkpoint/rollback, and socket-disabled core operation.

## Launch smoke tests

- Source Tkinter launch remained running under an 8-second timeout: PASS.
- Packaged `dist/Fylgja/Fylgja` launch remained running under an 8-second timeout:
  PASS.

## Blocked/not tested

- Actual local GGUF loading/generation: BLOCKED, because no GGUF model or llama.cpp
  executable is installed.
- Android APK build/device test: BLOCKED, because Android SDK/NDK, Gradle, ADB,
  Android UI build tooling, and a device/emulator are unavailable.
