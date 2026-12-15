# Local Memory

Fylgja stores conversations, messages, memories, and audit records in SQLite. Memory
search uses SQLite FTS5 first and SQL substring search as a fallback.

No embedding model, hosted vector database, cloud API, or automatic model download is
used. Memory remains usable without a local inference model.

Memory activation can be updated; deactivated memories are excluded from normal
retrieval. Future embedding retrieval can be added beside FTS instead of replacing the
database.
