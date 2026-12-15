# Security Model

## Boundaries

Creator Vault operations require an unlocked in-process Creator session. Generated
code has no Vault write API and staged workspaces are separate from Vault storage.
Execution is constrained by working directory, command allowlists for dangerous
executables, protected-path rejection, timeout, process-group termination, file-size
limits, and environment scrubbing.

This implementation is a constrained workspace, not a hardened hostile-code
sandbox. It does not provide kernel/container isolation. Generated code runs under
the same OS identity as Fylgja and could access OS-readable files unless a future
platform isolation layer prevents it.

## Creator authorization

The local passphrase is hashed with a random salt and PBKDF2-SHA256 (600,000
iterations). The hash, not the plaintext passphrase, is stored in SQLite. The session
automatically relocks after the configured inactivity timeout and on application close.

The passphrase prevents casual application-level operations while locked, but it does
not make files inaccessible to the OS administrator, root, or another principal with
equivalent machine control.

## Vault storage

Vault documents are plaintext as required for initial import/edit support. POSIX
permissions restrict the Vault directory and files to the owner where supported.
Symlinks and path traversal are rejected. Integrity is maintained with SHA-256 hashes
and recorded revisions.

## Code execution

The runner rejects shell executables, privilege-related executables, protected Vault
or production paths in arguments, parent traversal, and absolute paths outside the
allowed working directory. It captures output, status, duration, and audit records.
It does not permit privilege escalation.
