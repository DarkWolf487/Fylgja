# Local Models

The v0.1 registry supports GGUF files and a llama.cpp-compatible executable adapter.
No model is downloaded or copied automatically.

Registration is local-only. Select a `.gguf` file in the file browser or drop it
onto the Models tab when the host Tcl/Tk installation provides `tkdnd`.

Fylgja requires an absolute readable path, checks the GGUF magic/version and metadata
header, extracts selected `general.*` metadata, records file size and SHA-256, and
rejects duplicate content registrations. The model stays at its original path.

For loading and generation, configure `llama_executable` in `config.json` or put
`llama-cli` on `PATH`.

The initial adapter invokes `llama-cli` with `-m`, `-p`, `-n`, and `--simple-io`
arguments. It does not use `llama-server` as a one-shot inference executable.
A compatible executable and a supported model are required for inference. Registered
files are rechecked for size and hash before loading. Active inference processes are
terminated when unloading or resetting the registry.

The Models tab provides an explicitly confirmed **Reset registry** operation. It
removes model rows, clears cached model state, the active model and the configured
runtime path; it does **not** delete physical GGUF files or other application data.
See `MODEL_MANAGEMENT.md` for the reset and storage boundaries.
