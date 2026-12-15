# FYLGJA M0 Implementation Plan

## Inspection findings

- Repository state: no repository or project checkout exists under `/root`; `/root/copilot-worktrees` is empty.
- Existing source/test baseline: no project manifests or Python tests were found. There is no existing test suite to run.
- OS: Ubuntu 24.04.5 LTS, x86_64.
- Python: 3.12.3.
- SQLite: Python sqlite3 is available; SQLite 3.45.1; FTS5 is available.
- Git: 2.56.1.
- Compiler/build tools: GCC/G++ 13.3 are available; CMake and Ninja are not.
- GUI environment: X11 display `:99` is available. Tkinter is installed and creates a test window successfully.
- GUI dependencies: PyQt, PySide, and Kivy are not installed.
- Test tools: pytest is not installed. Python unittest is available in the standard library.
- Packaging tools: `dpkg-deb` is available; PyInstaller, Briefcase, AppImage tooling, fakeroot, and desktop-file tooling are not.
- Local inference: no GGUF files and no `llama-cli`, `llama-server`, or `llama_cpp` Python package are available.
- Java: Temurin/OpenJDK 27.0.1.1 is available. Android SDK, ADB, Gradle, and Flutter are not available, and `ANDROID_HOME`/`ANDROID_SDK_ROOT` are unset.
- Resources: approximately 19 GB free disk and 2.9 GB memory.
- Docker: Docker is installed, but the daemon has not been checked or started.

## 1. Architecture

Use a small modular Python application:

```text
fylgja/
  app.py                 # composition/root startup
  core/                  # application services and event types
  gui/                   # Tkinter desktop adapter
  chat/                  # chat service
  memory/                # SQLite repositories and FTS retrieval
  models/                # model registry and inference adapters
  vault/                 # authorized vault operations and integrity
  development/           # jobs, staged workspaces, patches, checkpoints
  execution/             # constrained command/test runner
  governance/            # provenance and approval policy
  audit/                 # structured local event log
  platform/              # desktop and future Android adapters
  config/                # local configuration
```

The core will use small interfaces and SQLite-backed repositories. It will not import Tkinter or platform-specific inference code. A later Android UI and native model adapter can implement the same service contracts without replacing core data or chat logic.

## 2. GUI decision

Use **Tkinter** for the desktop MVP.

Reasons:
- It is already installed and is able to create a window in the detected environment.
- It is included with Python and has no mandatory runtime network dependency.
- It is sufficient for chat, lists, editors, dialogs, tabs, status views, and file pickers.
- It avoids an unnecessary dependency/C++ build for the desktop MVP.

Tradeoffs:
- Tkinter drag-and-drop support is not dependable without an extra Tk extension.
- Tkinter does not provide a direct Android deployment path.
- The visual polish and widget set are more limited than Qt or web-style frameworks.

The MVP will provide file-picker model import and document operations. Drag-and-drop will be included only if a supported Tk extension is available; otherwise the normal file picker remains fully functional. The GUI will never be the Vault authorization boundary or the sole source of execution safety.

Android will receive a separate UI/native adapter later. No attempt will be made to force Tkinter onto Android.

## 3. Database design

Use SQLite through the Python standard library. SQLite is local, dependency-free, portable, and already has FTS5 support.

The schema will include explicit migrations, foreign keys, transactions, and these areas:
- conversations and messages
- memories
- model registry
- development jobs
- patches/change records
- test/execution records
- audit events
- Vault revision metadata

Conversations and memory text will be indexed with FTS5 where supported, with a graceful fallback only if FTS5 is unavailable on a future platform. The database location and backups will be under the platform-specific writable user-data directory.

## 4. Creator Vault security boundary

The Vault will be a real application subsystem, not an ordinary writable model data directory.

Planned controls:
- The Vault root is outside staged workspaces and resolved at startup.
- Files are constrained to direct children or explicitly resolved descendants of the Vault root.
- Symlinks are rejected for writes and symlink/parent resolution is checked before every operation.
- A Vault session is locked/unlocked by a local Creator passphrase.
- The passphrase hash will use salted PBKDF2-SHA256; no plaintext passphrase or equivalent credential will be stored.
- On-disk Vault documents remain plaintext because plaintext document support is required. Directory permissions will be restricted to the current user where supported, and files will be saved with owner-only permissions.
- Integrity metadata will use SHA-256 for each current Vault revision.
- Unexpected changes, missing files, or integrity mismatches will be visible and logged. Governing documents required for privileged operations will fail closed.
- Ordinary model/code services receive read only through an explicit Vault-reading interface and do not receive a write API.
- Generated code executes with the Vault path and dangerous command patterns excluded by application policy. The execution runner will explicitly reject writes outside its workspace, but this MVP will be documented as a **constrained workspace**, not a hardened OS/container sandbox.
- An OS administrator/root user or an attacker with equivalent machine control can read or replace local plaintext files. This is a limitation that the UI and security documentation will state clearly.
- The passphrase authorizes application actions; it does not provide cryptographic protection against OS-level inspection.

Automatic locking will occur on application close and after a reasonable inactivity timeout.

## 5. Model adapter design

Define a `ModelAdapter` contract with `load`, `unload`, `generate`, `health_check`, and `metadata`. The registry stores a model ID, display name, location, file type, size, SHA-256 hash, compatibility state, registration date, and last-used timestamp.

For v0.1, the initial runtime is a **local llama.cpp-compatible executable**:
- Register only `.gguf` files.
- Use a configurable executable path, such as `llama-server` or `llama-cli`, rather than downloading or bundling a runtime.
- Spawn a subprocess or connect to the local executable according to the selected adapter mode.
- Provide health/error reporting and enforce a generation timeout.
- No model is active until an existing GGUF file and compatible executable are configured.
- A missing executable or model is a recoverable degraded state, not a startup failure.

This is intentionally one format/runtime family. It does not promise arbitrary GGUF model compatibility; compatibility will be reported by an adapter health check.

After desktop verification, a native Android adapter may be added behind the same interface.

## 6. Development workspace design

A development job will create an isolated staged workspace under a configured writable workspace directory. It will contain candidate files only and never point at the running production tree.

Planned workflow:
1. Create job and audit record.
2. Create staged workspace.
3. Prepare candidate change.
4. Validate paths and file types.
5. Run static checks and relevant tests.
6. Capture a unified diff.
7. Present the diff and test results.
8. Require explicit Creator approval.
9. Create a recovery checkpoint.
10. Integrate only the approved patch.
11. Run post-integration tests and health checks.
12. Commit/record success or restore the checkpoint and retain diagnostics.

No approval means no integration. Rejection leaves production unchanged. Candidate code will execute only in the staged workspace. The execution runner will:
- capture stdout, stderr, exit status, and duration
- enforce a working directory
- reject absolute and resolved paths outside the workspace
- set a timeout
- terminate process trees
- block Vault, production-source, credentials, and privilege-escalation targets by policy
- record execution details and audit events

This is a constrained mechanism, not a claim of perfect hostile-code isolation.

## 7. Testing strategy

Use Python `unittest` in the initial dependency-free MVP, with pytest as an optional development dependency only after the project toolchain is initialized.

Test categories:
- startup/configuration/restarts
- migrations/foreign keys/persistence
- memory and FTS retrieval
- chat persistence and no-model behavior
- Vault create/import/edit/save/rename/delete/governance/integrity/path/symlink behavior
- model registry success and failure cases
- development workspace isolation/diff/approval/rejection/rollback
- execution stdout/stderr/status/timeouts/path enforcement
- audit persistence and secret exclusion
- offline startup and core operations
- Tkinter smoke tests for critical workflows where feasible

Tests will use isolated temporary directories and SQLite databases. Existing production source or Vault content is not used as test state. Failures will be diagnosed from actual test output and fixed; tests will not be weakened to turn them green.

## 8. Desktop packaging

Use a staged Python application package first, then evaluate PyInstaller for the Ubuntu desktop artifact. Any PyInstaller bundle will remain uninstalled until successful launch and smoke testing.

Packaging requirements:
- Pin Python dependencies and create a lock or reproducible constraints file.
- Package only application resources and never mutable data.
- Store database, configuration, audit logs, workspace, and Vault data under the platform user-data directory.
- Preserve model file locations by reference rather than copying them.
- Produce versioned artifact/checksum/build report.
- Provide a Linux uninstall/install mechanism appropriate to the produced format. The first viable format is expected to be a `.deb` or an archive, chosen after packaging feasibility is tested.

No package will claim a GUI or runtime dependency is offline unless launch and core workflows are tested with network access disabled.

## 9. Android strategy

Android is deferred until desktop verification is complete.

Required Android prerequisites are not present:
- Android SDK/NDK
- Gradle
- ADB
- Java/SDK configuration
- an Android GUI/build tool
- a physical or virtual Android target

Before Android implementation, produce `docs/ANDROID_FEASIBILITY.md`. Reusable components will be core services, SQLite schema/migrations, chat/memory repositories, Vault policy/metadata, model registry, governance, audit, and configuration. Android-specific work will include UI, permissions/storage, file import, lifecycle, local process/native inference, and packaging.

An APK will not be claimed until Gradle/Buildozer or another selected toolchain is available and the artifact is built. Device compatibility will not be claimed without device testing.

## 10. Required dependencies

Initial runtime dependencies:
- Python 3.12 standard library
- Tkinter (already available)
- SQLite/FTS5 (already available)

Development dependencies may include:
- pytest (test runner, optional if unittest is sufficient)
- PyInstaller (desktop bundling, only after desktop verification)
- a llama.cpp executable (optional runtime, manually supplied)

No model, GUI, test, or packaging dependency will be downloaded before the implementation phase begins. No runtime cloud dependency or API client is planned. Dependency additions require a local-runtime/network-impact and licensing review.

## 11. Identified risks

1. Tkinter is not Android-packable and drag-and-drop support is uncertain.
2. No local GGUF model or inference runtime is available, so local model inference cannot be tested in M0.
3. The execution boundary cannot claim hardened sandboxing without OS/container isolation and testing.
4. A passphrase lock cannot protect against an OS administrator, root, or machine-controller access.
5. Packaging tools and a suitable desktop bundler are not installed.
6. A 19 GB disk may be insufficient for large models; model files should remain outside the app package and preferably at their original locations.
7. Python GUI behavior under the virtual X11 environment may require a smoke-test process strategy.
8. Android SDK and build/device tooling are entirely absent.

## 12. Implementation milestones

| Milestone | Outcome |
|---|---|
| M1 | Repository skeleton, configuration, launchable Tkinter shell |
| M2 | SQLite migrations and repositories |
| M3 | Audit subsystem |
| M4 | Creator Vault and integrity |
| M5 | Memories, conversations, FTS retrieval |
| M6 | Model registry |
| M7 | llama.cpp-compatible local adapter |
| M8 | Chat with no-model and adapter-error states |
| M9 | Development staged workspaces |
| M10 | Constrained execution/test runner |
| M11 | Reviewable diff and approval/rejection |
| M12 | Checkpoint and rollback |
| M13 | Offline/full suite verification |
| M14 | Desktop package build |
| M15 | Packaged launch smoke test |
| M16 | Android feasibility document |
| M17 | Android build only if genuine toolchain becomes available |

## M0 acceptance

M0 is complete only as an inspection and planning checkpoint:
- actual environment findings are recorded above
- no dependencies were installed
- no source or existing user code was modified
- no repository exists and no baseline test suite exists
- implementation will not begin until Creator approval
