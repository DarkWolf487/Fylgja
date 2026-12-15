# Test Report

Date: 2026-12-15

## Automated tests

Command:

```text
python3 -m unittest discover -s tests -v
```

Result after source recovery: 24 tests executed, 24 passed, 0 failed.

Coverage includes startup, migrations, restart persistence, chat no-model behavior,
memory update/search, Vault CRUD/import/authorization/symlinks/integrity/revisions/
lock expiry, model registry success/failure, execution capture/timeouts/path rules,
audit persistence, development approval/rejection/checkpoint/rollback, workspace
separation, and socket-disabled core operation.

The pre-recovery checkout failed before running test methods because
`fylgja.vault` was absent. The present result is from rerunning the suite after
restoring that package.

## Launch smoke tests

- `python3 -m fylgja.app` remained running through a 6-second timeout: PASS (exit
  124 is the expected timeout of the active GUI event loop).
- The rebuilt packaged executable remained running through a 6-second timeout:
  PASS (exit 124 is expected for the active GUI event loop).
- The rebuilt archive checksum verified; the PyInstaller cross-reference included
  `fylgja.vault`.

## Blocked/not tested

- Actual local GGUF loading/generation: BLOCKED, because no GGUF model or llama.cpp
  executable is installed.
- Android APK build/device test: BLOCKED, because Android SDK/NDK, Gradle, ADB,
  Android UI build tooling, and a device/emulator are unavailable.
