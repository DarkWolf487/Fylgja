# Local Models

The model registry is optional. Fylgja starts with an empty registry, does not
download models, and keeps chat, memory, the Creator Vault, settings, and model
management available without inference.

## Storage and import

The default managed model directory is `~/fylgja/models/`. Startup creates it when
needed. Change it in **Model Management** or set `model_storage_dir` in
`config.json`. Changing this location does not move registered model files or alter
other settings.

Import accepts GGUF files using the file picker or, where Tcl/Tk provides the
optional `tkdnd` package, drag-and-drop. For each import, choose:

- **Copy into storage**: copy with the exact source filename; the original is kept.
- **Move into storage**: transfer and verify size and SHA-256 before removing the
  original. Cross-filesystem transfers use a verified copy first.
- **Register in place**: reference the original file without copying or moving it.

Existing destination filenames are never overwritten. Large files are copied in
chunks. Model metadata and SHA-256 are recorded when registration succeeds. Files
with duplicate content are rejected by the registry. A failed registration cleans
up only the newly created copy and keeps the original.

Removing a registry entry leaves its model file untouched. Deleting a physical model
file is a separate, explicitly confirmed action; Fylgja verifies its recorded
integrity and refuses paths inside protected application directories.

## Runtime and validation

The initial backend is a local `llama.cpp` `llama-cli` executable. Configure
`llama_executable` in `config.json` or put `llama-cli` on `PATH`. Fylgja inspects
the executable's `--help` output before using supported flags; `llama-server` is not
used by this one-shot CLI adapter.

Context size, CPU thread count, GPU layers, generation limit, and timeout are
configurable in Model Management. GPU detection checks for NVIDIA `nvidia-smi` and
the AMD ROCm device; zero GPU layers provides CPU-only operation. Nonzero GPU
offloading requires a detected GPU and a supported CLI flag. llama.cpp decides the
actual hardware backend and can still fail if it was built without that backend.

Loading verifies file existence, readability, GGUF header/metadata, size, hash, and
backend compatibility. It then runs a short inference test and rejects empty output.
The GUI runs import, validation, load, and unload tasks in background threads.
Generation captures stdout/stderr, enforces a timeout, terminates timed-out
processes, and reports CLI errors including context-related failures. Successful
inference records duration and output-size metrics locally; prompt text and model
output are not written to audit events.

No compatible runtime or model weights were present in the development environment.
The real GGUF load/inference path therefore remains unverified with actual weights.
Unit tests use temporary GGUF fixtures and mocked local CLI executables only.

The explicitly confirmed **Reset registry** action clears registrations and active
runtime configuration; it does not delete model files or unrelated application data.
See `MODEL_MANAGEMENT.md` for the existing reset boundary.
