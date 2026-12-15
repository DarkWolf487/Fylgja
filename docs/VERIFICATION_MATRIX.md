# Verification Matrix

| Requirement | Implementation | Automated test | Status | Notes |
|---|---|---|---|---|
| Desktop GUI starts | `fylgja/gui/main_window.py` | Manual source/package launch | PASS | 8-second launch smoke passed |
| SQLite/database startup | `fylgja/database.py` | StartupDatabaseTests | PASS | Migration v1 and integrity check |
| Restart persistence | `fylgja/memory/__init__.py` | test_startup_and_restart | PASS | Closed and reopened database |
| Conversation persistence | memory/chat modules | test_startup_and_restart, test_conversation | PASS | |
| Local memory/search | `fylgja/memory/__init__.py` | MemoryChatTests | PASS | FTS5 plus substring fallback |
| Vault CRUD/import/rename/delete | `fylgja/vault/__init__.py` | VaultTests | PASS | |
| Vault authorization | vault passphrase PBKDF2 | VaultTests | PASS | OS/root limitation documented |
| Integrity/unexpected modification | vault revision metadata | test_integrity_unexpected_modification | PASS | |
| Traversal/symlink rejection | vault and development path checks | VaultTests, DevelopmentTests | PASS | |
| Audit persistence | `fylgja/audit/__init__.py` | AuditOfflineTests | PASS | |
| Model registry .gguf | `fylgja/models/__init__.py` | ModelRegistryTests | PASS | |
| Unsupported/missing models | model registry | ModelRegistryTests | PASS | |
| Loaded GGUF generation | llama.cpp adapter | None | BLOCKED | Runtime and model unavailable |
| No-model chat | chat service | test_conversation_persistence_and_no_model | PASS | Actionable no-model error |
| Development staged workspace | `fylgja/development/__init__.py` | DevelopmentTests | PASS | |
| Execution output/status/timeout | `fylgja/execution/__init__.py` | ExecutionTests | PASS | Constrained workspace, not hardened sandbox |
| Diff/approval/rejection | development service | DevelopmentTests | PASS | |
| Checkpoint/rollback | development service | test_failed_validation_rolls_back | PASS | |
| Offline core operations | core modules | socket-disabled test | PASS | No mandatory network dependency |
| Desktop package | PyInstaller bundle/archive | Packaged launch smoke | PASS | 13 MB archive; checksum created |
| Android APK | Not implemented | None | BLOCKED | Toolchain absent |
