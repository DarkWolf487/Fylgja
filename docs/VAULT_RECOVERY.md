# Creator Vault Source Recovery

## Repository findings

The current repository has only the `main` branch and four commits including the
initial commit. No commit tree or reachable Git object contains `fylgja/vault/` or
`fylgja/vault.py`; the only Vault-related tracked paths are documentation and
references from the application, GUI, and tests.

The `.gitignore` pattern `vault/` also matched the Python package directory
`fylgja/vault/`. It is now scoped to `/vault/`, preserving the root-level runtime
directory ignore while allowing the application package to be tracked.

There is no PyInstaller `build/` directory, analysis `.toc` file, or warning report
in the checkout. `Fylgja.spec` and a Linux executable archive are present. The
archive contains a compiled executable and runtime libraries, not a directly
recoverable Python source tree. No decompiled or extracted bytecode was copied into
the application. After restoring the source, the Linux archive was rebuilt with the
repository-pinned PyInstaller 6.22.3 in a disposable build copy; its module
cross-reference includes `fylgja.vault`.

## Restored interface and security properties

`fylgja.vault.CreatorVault` implements the API used by `ApplicationContext`, the
Tkinter GUI, and `tests/test_mvp.py`. It stores salted PBKDF2-HMAC-SHA256 password
verifiers rather than passphrases; enforces lock state in service methods; applies
owner-only POSIX permissions; rejects traversal and symlinks; tracks SHA-256
document revisions; audits Vault operations; and supports create/import/read/save/
rename/delete/governance/integrity verification.

The application composition root rejects configurations where the Vault overlaps
the development workspace or production root. Governing documents are not created
automatically; the Creator must create or import their own content.

The Vault is local plaintext storage protected by application authorization and
filesystem permissions. It does not claim protection from an OS administrator or
another principal with equivalent machine access.
