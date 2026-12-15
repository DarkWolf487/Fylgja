# Test Report

Date: 2026-12-15

## Automated tests

Command:

```text
python3 -m unittest discover -s tests -v
```

Result after SQLite threading repair: 31 tests executed, 31 passed, 0 failed.

Coverage includes startup, migrations, restart persistence, chat no-model behavior,
memory update/search, Vault CRUD/import/authorization/symlinks/integrity/revisions/
lock expiry, model registry success/failure, execution capture/timeouts/path rules,
audit persistence, development approval/rejection/checkpoint/rollback, workspace
separation, socket-disabled core operation, thread-local SQLite connections,
concurrent chat/message/audit writes, transaction rollback, worker-thread Vault
metadata, and GUI worker error delivery.

The pre-recovery checkout failed before running test methods because
`fylgja.vault` was absent; the package was restored before the threading repair.

## Launch smoke tests

- `python3 -m fylgja.app` remained running through a 6-second timeout: PASS (exit
  124 is the expected timeout of the active GUI event loop).
- The rebuilt packaged executable remained running through a 6-second timeout:
  PASS (exit 124 is expected for the active GUI event loop).
- The rebuilt archive checksum verified; the PyInstaller cross-reference included
  `fylgja.vault`.
- A real Tk GUI chat worker persisted user and assistant messages and rendered the
  response through the main event loop: PASS. A deterministic local test adapter was
  used; actual llama.cpp inference was not required for the threading check.

## Blocked/not tested

- Actual local GGUF loading/generation: BLOCKED, because no GGUF model or llama.cpp
  executable is installed.
- Android APK build/device test: BLOCKED, because Android SDK/NDK, Gradle, ADB,
  Android UI build tooling, and a device/emulator are unavailable.
