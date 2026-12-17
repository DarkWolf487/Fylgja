# Test and Build Report

Date: 2026-12-17

## Automated suite

Command:

```text
python3 -m unittest discover -s tests -v
```

Final result: **54 tests executed, 54 passed, 0 failed, 0 skipped**.

The original 37 baseline tests remain and pass. Added coverage includes model storage
creation/configuration, copy/move/register flows, filename preservation, large-file copying, duplicate target/content handling, cross-filesystem move fallback,
explicit physical deletion, invalid GGUF cleanup, Vault/workspace path protection,
persistence of model settings and unrecognized user settings, inference load probing,
empty-output rejection, configurable llama.cpp arguments, context overflow reporting,
and responsive empty-registry GUI behavior.

The suite also retains existing Creator Vault authorization/integrity/preservation,
chat and memory persistence, registry reset, thread safety, execution, development,
and offline checks.

## Linux package

`bash scripts/build_desktop.sh` completed successfully:

- Artifact: `dist/artifacts/Fylgja-v0.1.1-linux-x86_64.tar.gz`
- SHA-256: `c3db0d97eca5570a2ef2e7b90476f47d8891245577e8dd14ca96c9358428d8bf`
- Size: 13,537,879 bytes
- Included GGUF weights: none

The extracted packaged executable remained responsive in a fresh isolated user-data
environment. Smoke assertions passed for database initialization/integrity, empty
model registry, empty Creator Vault, and automatic creation of `~/fylgja/models/`.
No existing user data was used or modified.

## Inference and remaining limitations

- Real model load/generation: **NOT TESTED**; no GGUF weights or llama.cpp executable
  were available.
- Local inference failure/timeout/empty output: tested with temporary fake CLI
  executables; these do not constitute real-model verification.
- Drag-and-drop: **NOT TESTED** because the environment lacks the optional Tcl/Tk
  `tkdnd` package. File-browser import is implemented.
- Android build/device testing: **NOT AVAILABLE**; no Android toolchain/device.
- Package format: portable one-folder archive; no `.deb`/system installer was built.

Build-only PyInstaller installation required package downloads. This is not a
runtime dependency; no cloud inference or model download is performed by Fylgja.
