# Test Report

Date: 2026-12-15

## Automated tests

Command:

```text
python3 -m unittest discover -s tests -v
```

Result after model registry repair: 37 tests executed, 37 passed, 0 failed.

Coverage includes startup, migrations, restart persistence, chat no-model behavior,
memory update/search, Vault CRUD/import/authorization/symlinks/integrity/revisions/
lock expiry, model registry success/failure, execution capture/timeouts/path rules,
audit persistence, development approval/rejection/checkpoint/rollback, workspace
separation, socket-disabled core operation, thread-local SQLite connections,
concurrent chat/message/audit writes, transaction rollback, worker-thread Vault
metadata, GUI worker error delivery, GGUF header/metadata/path/hash validation,
duplicate registration prevention, transactional registry reset, and inference
timeout/cancellation.

The pre-recovery checkout failed before running test methods because
`fylgja.vault` was absent; the package was restored before the threading repair.

## Launch smoke tests

- `python3 -m fylgja.app` remained running through a 6-second timeout: PASS (exit
  124 is the expected timeout of the active GUI event loop).
- The rebuilt packaged executable remained running through a 6-second timeout:
  PASS (exit 124 is expected for the active GUI event loop).
- The rebuilt archive checksum verified; the PyInstaller cross-reference included
  `fylgja.vault` and `fylgja.models`.
- A real Tk GUI chat worker persisted user and assistant messages and rendered the
  response through the main event loop: PASS. A deterministic local test adapter was
  used; actual llama.cpp inference was not required for the threading check.
- Tk model registry reset smoke: PASS. The model list refreshed, model settings
  cleared, and a GGUF file remained on disk.
- Rebuilt Linux package smoke: PASS. The executable remained active through a
  6-second timeout using isolated application data.

## Blocked/not tested

- Actual local GGUF loading/generation: BLOCKED, because no GGUF model or llama.cpp
  executable is installed.
- Drag-and-drop could not be exercised because the host does not provide the
  optional `tkdnd` Tcl/Tk package; file-browser importing is available.
- The existing user database already had zero model registrations and no configured
  model/runtime, so it was not mutated; reset behavior was tested on isolated data.
- Android APK build/device test: BLOCKED, because Android SDK/NDK, Gradle, ADB,
  Android UI build tooling, and a device/emulator are unavailable.
