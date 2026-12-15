# Local Model Management

## Current architecture

- `fylgja/models/__init__.py` contains `ModelRegistry`, `LlamaCppAdapter`, model
  metadata parsing, validation, process cancellation, and registry reset.
- `fylgja/gui/main_window.py` exposes local file selection, optional TkDND file
  dropping, load/unload, and an explicitly confirmed registry reset.
- `fylgja/config/__init__.py` persists model selection and the optional local
  `llama-cli` path alongside other application settings.
- `fylgja/database.py` creates the existing `model_registry` table. Reset does not
  run a migration or alter the database schema.

The registry stores the canonical absolute path, file size, SHA-256 content ID,
display name, compatibility state, and timestamps. GGUF import verifies the magic,
version, metadata header, and selected model metadata fields. The original model is
referenced in place and never copied or removed by import/reset.

This repair does not introduce or apply a database migration, so the existing schema
and persistent database require no backup or conversion step.

## Reset behavior

`ApplicationContext.reset_model_registry()` and the Models tab's **Reset registry**
action:

1. Stop active local inference processes and wait for the worker operation to finish.
2. Clear the model registry table transactionally, recording an audit event.
3. Clear cached registry metadata and adapter runtime configuration.
4. Clear only `active_model_id` and `llama_executable` in application configuration.
5. Clear chat's active model selection and refresh the GUI list.

Conversation, memory, Vault authentication/revisions, audit history, and other
configuration values are not deleted or rewritten by the registry SQL operation.
Physical GGUF files are deliberately left in place.

## Runtime requirements and limitations

Inference uses a local executable compatible with `llama-cli`, either configured
by its absolute path or found on `PATH`. No network service is used. Import and
validation do not guarantee that a given model can be inferred by every llama.cpp
build; the model must still load successfully in the supplied runtime.

Drag-and-drop is enabled when the host Tcl/Tk installation provides the optional
`tkdnd` package. When unavailable, the GUI reports that fact and the file-browser
import remains available. No Python package or external service is required.

The current environment contained no registered models and no configured runtime,
so no real-model inference result can be claimed. The registry reset was verified
against temporary test data rather than altering the user's application database.
