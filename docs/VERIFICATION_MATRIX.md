# Verification Matrix

| Requirement | Implementation | Automated test / manual check | Status | Notes |
|---|---|---|---|---|
| Startup with zero models | `ApplicationContext`, Model Management UI | `StartupDatabaseTests`, `ModelGuiTests` | PASS | No runtime or weights required |
| Create local model directory | config and `ModelStorage` | `test_default_storage_is_created_and_configurable_without_data_loss`, package smoke | PASS | App default `~/fylgja/models/`; test context uses isolated data directory |
| Configure model storage path | `ApplicationContext.set_model_storage_dir` | ModelStorageTests | PASS | Requires absolute path; protected paths rejected |
| Copy/move/register import actions | `fylgja/models/storage.py`, GUI | ModelStorageTests | PASS | Explicit choice; exact filename; no overwrite; verified move |
| Large files and filenames with spaces | `ModelStorage` chunked copy | `test_copy_preserves_filename_and_original_for_large_model` | PASS | 2 MiB fixture; streaming chunks |
| Duplicate and invalid GGUF handling | Registry and storage | `ModelRegistryTests`, ModelStorageTests | PASS | Failed copy cleanup retains original |
| Remove registry vs. physical deletion | Model Management GUI, storage service | ModelStorageTests | PASS | Separate actions; deletion confirmed and hash-checked |
| Creator Vault and Wishes preservation | Existing Vault + unchanged DB schema | Existing VaultTests; storage restart preservation test | PASS | No Vault data migration or generated contents |
| Chat, memory, and settings preservation | Existing DB and merged config writes | Model reset and storage persistence tests | PASS | User-defined unknown config keys retained |
| Empty registry GUI mode | Model Management and Chat UI | `test_empty_model_mode_keeps_non_inference_sections_available` | PASS | Inference actions disabled; Vault/memory/settings/import remain available |
| GUI work responsiveness | Model operation worker queue | `test_model_operations_run_off_the_gui_thread` | PASS | File/runtime work off Tk main thread |
| llama.cpp runtime detection and flags | `LlamaCppAdapter` | mocked executable capability/argument tests | PASS | Supported CLI flags detected via local `--help` |
| CPU/GPU runtime settings | config, adapter, UI | runtime settings and argument tests | PASS | Hardware acceleration not exercised on real GPU/model |
| Inference load and output validation | `ModelRegistry.load` | mocked probe success, empty output, timeout, context tests | PASS | No real GGUF weights available |
| Real GGUF inference | llama.cpp adapter | None | BLOCKED | No model weights or llama.cpp executable installed |
| stdout/stderr, timeout, context failures | `LlamaCppAdapter` | mocked CLI failure/timeout tests | PASS | Timeout terminates child process |
| Offline core functionality | core services | socket-disabled test | PASS | No required cloud/API dependency |
| Linux desktop package build | `scripts/build_desktop.sh` | actual PyInstaller build | PASS | v0.1.1 one-folder archive, no model weights |
| Packaged fresh launch | archive executable | isolated extracted-bundle smoke test | PASS | DB ready, Vault empty, registry empty, model dir created |
| Package upgrade with populated user data | user data stored outside app bundle | not run against populated installation | NOT TESTED | Package extraction does not write user-data directories |
| Android APK/device | Not implemented | No Android toolchain/device | BLOCKED | No APK or device compatibility claim |

Final automated run: **54 passed, 0 failed, 0 skipped**.

Artifact: `dist/artifacts/Fylgja-v0.1.1-linux-x86_64.tar.gz`

SHA-256: `c3db0d97eca5570a2ef2e7b90476f47d8891245577e8dd14ca96c9358428d8bf`
