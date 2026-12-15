from contextlib import contextmanager
import errno
import hashlib
import hmac
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import time
from typing import Iterator

from fylgja.audit import AuditService
from fylgja.platform import create_private_directory


_PBKDF2_ITERATIONS = 600_000
_HASH_NAME = "sha256"
_HASH_LENGTH = 32


class VaultError(Exception):
    pass


class CreatorVault:
    def __init__(
        self,
        connection: sqlite3.Connection,
        root: Path,
        audit: AuditService,
        lock_timeout_seconds: int = 600,
    ):
        self.connection = connection
        self.root = Path(root).expanduser().resolve(strict=False)
        self.audit = audit
        self.lock_timeout_seconds = max(1, int(lock_timeout_seconds))
        self._unlocked_until: float | None = None
        create_private_directory(self.root)

    @contextmanager
    def _root_fd(self) -> Iterator[int]:
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        flags |= getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(self.root, flags)
        except OSError as exc:
            raise VaultError("Creator Vault directory is unavailable") from exc
        try:
            if not stat.S_ISDIR(os.fstat(descriptor).st_mode):
                raise VaultError("Creator Vault root is not a directory")
            yield descriptor
        finally:
            os.close(descriptor)

    @staticmethod
    def _safe_name(name: str) -> str:
        if not isinstance(name, str) or not name or name in {".", ".."}:
            raise VaultError("Document name is empty or invalid")
        if "\x00" in name or "/" in name or "\\" in name:
            raise VaultError("Document name must be a single filename")
        if Path(name).name != name:
            raise VaultError("Document name must be a single filename")
        return name

    def _entry_stat(self, name: str) -> os.stat_result | None:
        try:
            with self._root_fd() as directory:
                return os.stat(name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            return None

    def _require_regular_file(self, name: str) -> os.stat_result:
        result = self._entry_stat(name)
        if result is None:
            raise VaultError(f"Vault document does not exist: {name}")
        if not stat.S_ISREG(result.st_mode):
            raise VaultError(
                "Vault documents must be regular files; symlinks are rejected"
            )
        return result

    def _read_bytes(self, name: str) -> bytes:
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            with self._root_fd() as directory:
                descriptor = os.open(name, flags, dir_fd=directory)
                try:
                    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                        raise VaultError("Vault documents must be regular files")
                    with os.fdopen(descriptor, "rb") as stream:
                        descriptor = -1
                        return stream.read()
                finally:
                    if descriptor >= 0:
                        os.close(descriptor)
        except OSError as exc:
            if isinstance(exc, FileNotFoundError):
                raise VaultError(f"Vault document does not exist: {name}") from exc
            if isinstance(exc, PermissionError):
                raise VaultError(f"Vault document cannot be read: {name}") from exc
            if exc.errno == errno.ELOOP:
                raise VaultError(
                    "Symlinks are not allowed in the Creator Vault"
                ) from exc
            raise VaultError(f"Vault document cannot be read: {name}") from exc

    def _atomic_write(self, name: str, content: str, *, replace: bool) -> None:
        temporary = f".fylgja-{secrets.token_hex(16)}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        flags |= getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            with self._root_fd() as directory:
                descriptor = os.open(temporary, flags, 0o600, dir_fd=directory)
                try:
                    with os.fdopen(
                        descriptor, "w", encoding="utf-8", newline=""
                    ) as stream:
                        descriptor = -1
                        stream.write(content)
                        stream.flush()
                        os.fsync(stream.fileno())
                finally:
                    if descriptor >= 0:
                        os.close(descriptor)

                if replace:
                    os.replace(
                        temporary,
                        name,
                        src_dir_fd=directory,
                        dst_dir_fd=directory,
                    )
                else:
                    os.link(
                        temporary,
                        name,
                        src_dir_fd=directory,
                        dst_dir_fd=directory,
                        follow_symlinks=False,
                    )
                    os.unlink(temporary, dir_fd=directory)
                if os.name == "posix":
                    os.chmod(name, 0o600, dir_fd=directory, follow_symlinks=False)
                os.fsync(directory)
        except FileExistsError as exc:
            raise VaultError(f"Vault document already exists: {name}") from exc
        except OSError as exc:
            raise VaultError(f"Vault document could not be saved: {name}") from exc
        finally:
            try:
                with self._root_fd() as directory:
                    os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass

    def _auth_row(self) -> sqlite3.Row | None:
        return self.connection.execute(
            "SELECT salt, password_hash, configured_at FROM vault_auth WHERE id = 1"
        ).fetchone()

    @property
    def state(self) -> str:
        if self._is_unlocked():
            return "UNLOCKED"
        return "LOCKED"

    def _is_unlocked(self) -> bool:
        if self._unlocked_until is None:
            return False
        if time.monotonic() >= self._unlocked_until:
            self._unlocked_until = None
            return False
        return True

    def _require_unlocked(self) -> None:
        if not self._is_unlocked():
            raise VaultError("Creator Vault is locked")
        self._unlocked_until = time.monotonic() + self.lock_timeout_seconds

    def setup_passphrase(self, passphrase: str) -> None:
        if self._auth_row() is not None:
            raise VaultError("Creator Vault passphrase is already configured")
        if not isinstance(passphrase, str) or len(passphrase) < 12:
            raise VaultError("Passphrase must contain at least 12 characters")
        salt = secrets.token_bytes(32)
        password_hash = hashlib.pbkdf2_hmac(
            _HASH_NAME,
            passphrase.encode("utf-8"),
            salt,
            _PBKDF2_ITERATIONS,
            dklen=_HASH_LENGTH,
        )
        with self.connection:
            self.connection.execute(
                """INSERT INTO vault_auth(id, salt, password_hash, configured_at)
                   VALUES (1, ?, ?, datetime('now'))""",
                (salt.hex(), password_hash.hex()),
            )
        self._unlocked_until = time.monotonic() + self.lock_timeout_seconds
        self.audit.record("vault", "creator", "setup_passphrase", "vault", "ok")

    def unlock(self, passphrase: str) -> bool:
        row = self._auth_row()
        if row is None or not isinstance(passphrase, str):
            self._unlocked_until = None
            self.audit.record("vault", "creator", "unlock", "vault", "failure")
            return False
        try:
            salt = bytes.fromhex(row["salt"])
            expected = bytes.fromhex(row["password_hash"])
        except (TypeError, ValueError) as exc:
            raise VaultError("Creator Vault authentication data is invalid") from exc
        actual = hashlib.pbkdf2_hmac(
            _HASH_NAME,
            passphrase.encode("utf-8"),
            salt,
            _PBKDF2_ITERATIONS,
            dklen=len(expected),
        )
        if not hmac.compare_digest(actual, expected):
            self._unlocked_until = None
            self.audit.record("vault", "creator", "unlock", "vault", "failure")
            return False
        self._unlocked_until = time.monotonic() + self.lock_timeout_seconds
        self.audit.record("vault", "creator", "unlock", "vault", "ok")
        return True

    def lock(self) -> None:
        was_unlocked = self._is_unlocked()
        self._unlocked_until = None
        if was_unlocked:
            self.audit.record("vault", "creator", "lock", "vault", "ok")

    @staticmethod
    def _digest(content: bytes) -> str:
        return hashlib.sha256(content).hexdigest()

    def _assert_document_integrity(self, name: str, content: bytes) -> None:
        row = self.connection.execute(
            """SELECT sha256 FROM vault_revisions
               WHERE document_id = ? AND current = 1
               ORDER BY revision DESC LIMIT 1""",
            (name,),
        ).fetchone()
        if row is None or not hmac.compare_digest(self._digest(content), row["sha256"]):
            raise VaultError(f"Vault document integrity check failed: {name}")

    def _record_revision(self, name: str, content: bytes, governing: bool) -> None:
        self.connection.execute(
            "UPDATE vault_revisions SET current = 0 "
            "WHERE document_id = ? AND current = 1",
            (name,),
        )
        row = self.connection.execute(
            "SELECT COALESCE(MAX(revision), 0) AS revision "
            "FROM vault_revisions WHERE document_id = ?",
            (name,),
        ).fetchone()
        revision = int(row["revision"]) + 1
        self.connection.execute(
            """INSERT INTO vault_revisions
               (document_id, revision, sha256, modified_at, governing, current)
               VALUES (?, ?, ?, ?, ?, 1)""",
            (
                name,
                revision,
                self._digest(content),
                time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                int(governing),
            ),
        )

    def list_documents(self) -> list[str]:
        documents: list[str] = []
        with self._root_fd() as directory:
            for name in os.listdir(directory):
                try:
                    entry = os.stat(name, dir_fd=directory, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISREG(entry.st_mode):
                    documents.append(name)
        return sorted(documents, key=str.casefold)

    def create_document(
        self,
        name: str,
        content: str = "",
        governing: bool = False,
    ) -> str:
        self._require_unlocked()
        safe_name = self._safe_name(name)
        if not isinstance(content, str):
            raise VaultError("Vault documents must contain text")
        if self._entry_stat(safe_name) is not None:
            raise VaultError(f"Vault document already exists: {safe_name}")
        encoded = content.encode("utf-8")
        self._atomic_write(safe_name, content, replace=False)
        try:
            with self.connection:
                self._record_revision(safe_name, encoded, governing)
                self.audit.record(
                    "vault", "creator", "create_document", safe_name, "ok",
                    {"governing": bool(governing)},
                )
        except Exception:
            with self._root_fd() as directory:
                os.unlink(safe_name, dir_fd=directory)
            raise
        return safe_name

    def import_document(self, source: Path, name: str | None = None) -> str:
        self._require_unlocked()
        source_path = Path(source).expanduser()
        if not source_path.is_file():
            raise VaultError("Import source is not a regular file")
        try:
            content = source_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise VaultError("Import source must be readable UTF-8 text") from exc
        target_name = name if name is not None else source_path.name
        created = self.create_document(target_name, content)
        self.audit.record(
            "vault", "creator", "import_document", created, "ok",
            {"source_name": source_path.name},
        )
        return created

    def read_document(self, name: str) -> str:
        self._require_unlocked()
        safe_name = self._safe_name(name)
        try:
            content = self._read_bytes(safe_name)
            self._assert_document_integrity(safe_name, content)
            text = content.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise VaultError(
                f"Vault document is not valid UTF-8 text: {safe_name}"
            ) from exc
        except VaultError:
            self.audit.record(
                "vault", "creator", "read_document", safe_name, "failure"
            )
            raise
        self.audit.record("vault", "creator", "read_document", safe_name, "ok")
        return text

    def save_document(self, name: str, content: str) -> None:
        self._require_unlocked()
        safe_name = self._safe_name(name)
        if not isinstance(content, str):
            raise VaultError("Vault documents must contain text")
        self._require_regular_file(safe_name)
        previous = self._read_bytes(safe_name)
        self._assert_document_integrity(safe_name, previous)
        governing = self.is_governing(safe_name)
        encoded = content.encode("utf-8")
        self._atomic_write(safe_name, content, replace=True)
        try:
            with self.connection:
                self._record_revision(safe_name, encoded, governing)
                self.audit.record("vault", "creator", "save_document", safe_name, "ok")
        except Exception:
            self._atomic_write(safe_name, previous.decode("utf-8"), replace=True)
            raise

    def rename_document(self, old_name: str, new_name: str) -> str:
        self._require_unlocked()
        source = self._safe_name(old_name)
        destination = self._safe_name(new_name)
        if source == destination:
            return destination
        self._require_regular_file(source)
        if self._entry_stat(destination) is not None:
            raise VaultError(f"Vault document already exists: {destination}")
        content = self._read_bytes(source)
        self._assert_document_integrity(source, content)
        governing = self.is_governing(source)
        try:
            with self._root_fd() as directory:
                os.rename(
                    source,
                    destination,
                    src_dir_fd=directory,
                    dst_dir_fd=directory,
                )
            with self.connection:
                self._record_revision(destination, content, governing)
                self.connection.execute(
                    "UPDATE vault_revisions SET current = 0 "
                    "WHERE document_id = ? AND current = 1",
                    (source,),
                )
                self.audit.record(
                    "vault", "creator", "rename_document", source, "ok",
                    {"new_name": destination},
                )
        except Exception:
            if (
                self._entry_stat(destination) is not None
                and self._entry_stat(source) is None
            ):
                with self._root_fd() as directory:
                    os.rename(
                        destination,
                        source,
                        src_dir_fd=directory,
                        dst_dir_fd=directory,
                    )
            raise
        return destination

    def delete_document(self, name: str) -> None:
        self._require_unlocked()
        safe_name = self._safe_name(name)
        self._require_regular_file(safe_name)
        content = self._read_bytes(safe_name)
        with self._root_fd() as directory:
            os.unlink(safe_name, dir_fd=directory)
        try:
            with self.connection:
                self.connection.execute(
                    "UPDATE vault_revisions SET current = 0 "
                    "WHERE document_id = ? AND current = 1",
                    (safe_name,),
                )
                self.audit.record(
                    "vault", "creator", "delete_document", safe_name, "ok",
                    {"sha256": self._digest(content)},
                )
        except Exception:
            self._atomic_write(safe_name, content.decode("utf-8"), replace=False)
            raise

    def is_governing(self, name: str) -> bool:
        safe_name = self._safe_name(name)
        row = self.connection.execute(
            """SELECT governing FROM vault_revisions
               WHERE document_id = ? AND current = 1
               ORDER BY revision DESC LIMIT 1""",
            (safe_name,),
        ).fetchone()
        return bool(row and row["governing"])

    def set_governing(self, name: str, governing: bool) -> None:
        self._require_unlocked()
        safe_name = self._safe_name(name)
        self._require_regular_file(safe_name)
        content = self._read_bytes(safe_name)
        self._assert_document_integrity(safe_name, content)
        if self.is_governing(safe_name) == bool(governing):
            return
        with self.connection:
            self._record_revision(safe_name, content, bool(governing))
            self.audit.record(
                "vault", "creator", "set_governing", safe_name, "ok",
                {"governing": bool(governing)},
            )

    def verify_integrity(self) -> tuple[bool, list[str]]:
        failures: list[str] = []
        current = list(
            self.connection.execute(
                """SELECT document_id, sha256 FROM vault_revisions
                   WHERE current = 1 ORDER BY document_id"""
            )
        )
        tracked = {row["document_id"] for row in current}
        for row in current:
            name = row["document_id"]
            try:
                safe_name = self._safe_name(name)
                content = self._read_bytes(safe_name)
                if not hmac.compare_digest(self._digest(content), row["sha256"]):
                    failures.append(name)
            except (VaultError, OSError):
                failures.append(name)

        try:
            for name in self.list_documents():
                if name not in tracked:
                    failures.append(f"{name}: missing revision metadata")
        except VaultError:
            failures.append("Vault directory unavailable")
        self.audit.record(
            "vault",
            "system",
            "verify_integrity",
            str(self.root),
            "ok" if not failures else "failure",
            {"failure_count": len(failures), "failures": failures},
        )
        return not failures, failures
