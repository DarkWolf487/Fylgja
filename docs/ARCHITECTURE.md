# Architecture

Fylgja separates platform-independent application logic from Tkinter and local
process adapters.

Primary modules:

- `fylgja/core/context.py`: composition and startup
- `fylgja/config`: JSON configuration
- `fylgja/database.py`: SQLite schema and migrations
- `fylgja/audit`: structured local event persistence
- `fylgja/vault`: authorized Vault operations
- `fylgja/memory`: conversations, messages, memories, and search
- `fylgja/models`: GGUF registry and llama.cpp-compatible adapter
- `fylgja/chat`: conversation orchestration
- `fylgja/execution`: constrained process runner
- `fylgja/development`: staged jobs, patches, checkpoints, integration
- `fylgja/gui`: Tkinter desktop UI
- `fylgja/platform`: private directory/file permissions

SQLite is the first database. FTS5 is used for memory search when available, with
an SQL substring fallback. The model adapter contract is independent of the GUI and
database.

The desktop MVP uses Tkinter. Android needs a separate UI/native adapter and is not
implemented in this release.
