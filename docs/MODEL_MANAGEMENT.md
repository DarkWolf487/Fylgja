# Local Model Management

## Architecture

- `fylgja/models/__init__.py` contains the model registry, GGUF metadata parsing,
  llama.cpp CLI detection, inference checks, process cancellation, and registry reset.
- `fylgja/models/storage.py` manages the model directory and explicit copy, move,
  register-in-place, and confirmed file deletion operations.
- `fylgja/gui/main_window.py` exposes model storage/import controls and runs potentially
  long file and inference operations in background workers.
- `fylgja/config/__init__.py` stores the model directory and inference options while
  preserving unknown user configuration keys.
- The existing `model_registry` table is unchanged; this feature applies no database
  migration.

The registry stores the canonical absolute path, file size, SHA-256 content ID,
display name, compatibility state, and timestamps. GGUF registration verifies the
magic, version, metadata header, and selected model metadata fields. Duplicate content
is rejected.

## Storage and import

The default storage directory is `~/fylgja/models/`, created automatically during
startup. The user can set a different absolute path in **Model Management**. Changing
the storage path does not move registered model files or change other settings.
Storage is prevented from overlapping the Creator Vault, development workspace, or
production source tree.

Every import asks the user to select one of:

- **Copy into storage**: copy the file with its exact filename and retain the original.
- **Move into storage**: transfer, verify the destination size and SHA-256, register
  the destination, and only then remove the source.
- **Register in place**: register the canonical source path without copying or moving.

Copying is chunked for large files and preserves filesystem metadata. Move uses an
exclusive same-filesystem hard-link transfer where possible and a verified copy for
cross-filesystem moves. Existing destination paths are never overwritten. A failed
registration removes only the newly created target, retaining the source.

Removing a registry entry does not delete the physical file. Physical deletion is a
separate confirmed action, refuses protected application paths, and verifies that the
file still matches its registered size and hash.

## Runtime and validation

The initial backend is local `llama.cpp` through `llama-cli`; `llama-server` is not
used by this one-shot adapter. Configure `llama_executable` in `config.json` or put
`llama-cli` on `PATH`. Fylgja detects supported command-line flags from the local
executable's `--help` output before invoking it.

The UI supports configurable context size, CPU thread count, GPU layer count,
generation limit, and timeout. Zero GPU layers selects CPU-only mode. Nonzero GPU
offloading requires a detected NVIDIA/AMD device and a compatible CLI option; actual
acceleration still depends on the local llama.cpp build.

Before activation, Fylgja checks the registered file's existence, readability, GGUF
metadata, size, hash, and backend compatibility, then runs a short inference test.
Empty output fails activation. Import, validation, load, and unload run on background
workers to keep the GUI responsive. stdout/stderr are captured, timeouts terminate
the child process, and context-related failures are reported. Successful inference
records duration and output-size metrics locally; prompt and response content are not
added to audit records.

## Empty registry and reset

With no registrations the UI displays **No models installed.** Chat sending is
disabled until a model passes its inference test. The Creator Vault, memory, settings,
and import controls remain available.

The explicitly confirmed **Reset registry** operation stops inference, removes model
rows, and clears active-model/runtime-executable settings. It does not delete physical
GGUF files, the model-storage directory, chat history, memory, Vault contents, or
other configuration values.

No model weights or llama.cpp runtime were available in the development environment.
The real-model load and inference path has not been tested; automated tests use
temporary GGUF fixtures and mocked local CLI executables.
