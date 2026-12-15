# Verification Matrix

| Requirement | Implementation | Automated test | Status | Notes |
|---|---|---|---|---|
| Desktop GUI starts | `fylgja/gui/main_window.py` | Source/package launch smoke | PASS | Both stayed active through 6-second timeout |
| SQLite/database startup | `fylgja/database.py` | StartupDatabaseTests | PASS | Migration v1 and integrity check |
| Restart persistence | `fylgja/memory/__init__.py` | test_startup_and_restart | PASS | Closed and reopened database |
| Conversation persistence | memory/chat modules | test_startup_and_restart, test_conversation | PASS | |
| Local memory/search | `fylgja/memory/__init__.py` | MemoryChatTests | PASS | FTS5 plus substring fallback |
| Vault CRUD/import/rename/delete | `fylgja/vault/__init__.py` | VaultTests | PASS | Revision history is retained |
| Vault authorization | Vault PBKDF2 verifier and lock state | VaultTests | PASS | 600,000 PBKDF2-HMAC-SHA256 iterations |
| Integrity/unexpected modification | Vault revision metadata | test_integrity_unexpected_modification | PASS | Tampered documents fail closed on read/save |
| Traversal/symlink rejection | Vault and development path checks | VaultTests, DevelopmentTests | PASS | `dir_fd` operations and no-follow opens |
| Vault/workspace separation | `fylgja/core/context.py` | VaultIsolationTests | PASS | Overlapping configuration rejected |
| Audit persistence | `fylgja/audit/__init__.py` | AuditOfflineTests | PASS | |
| GGUF import validation | `fylgja/models/__init__.py` | ModelRegistryTests | PASS | Absolute path, header, metadata, size/hash, duplicate checks |
| Model registry reset | `ModelRegistry.reset`, `ApplicationContext.reset_model_registry` | ModelRegistryTests | PASS | Removes model rows only; preserves files and protected data |
| Inference process timeout/cancellation | `LlamaCppAdapter` | ModelRegistryTests | PASS | Tested with local test executable |
| Loaded GGUF generation | llama.cpp adapter | None | BLOCKED | No real model/runtime available |
| No-model chat | chat service | test_conversation_persistence_and_no_model | PASS | Actionable no-model error |
| Development staged workspace | `fylgja/development/__init__.py` | DevelopmentTests | PASS | |
| Execution output/status/timeout | `fylgja/execution/__init__.py` | ExecutionTests | PASS | Constrained workspace, not hardened sandbox |
| Diff/approval/rejection | development service | DevelopmentTests | PASS | |
| Checkpoint/rollback | development service | test_failed_validation_rolls_back | PASS | |
| Offline core operations | core modules | socket-disabled test | PASS | No mandatory network dependency |
| Desktop package | PyInstaller bundle/archive | Rebuilt package launch smoke | PASS | Checksum verifies; Vault and model modules included |
| Android APK | Not implemented | None | BLOCKED | Toolchain absent |

Automated suite result after recovery: **24 tests passed, 0 failed**.
