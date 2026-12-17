import errno
import hashlib
import os
from pathlib import Path
import shutil
from typing import Callable

from fylgja.audit import AuditService


class ModelStorageError(Exception):
    pass


class ModelStorage:
    """Local GGUF file storage with explicit, non-overwriting import actions."""

    def __init__(
        self,
        directory: Path,
        audit: AuditService | None = None,
        protected_paths: tuple[Path, ...] = (),
    ):
        self.audit = audit
        self.protected_paths = tuple(
            path.expanduser().resolve(strict=False) for path in protected_paths
        )
        self.directory = Path()
        self.set_directory(directory)

    @staticmethod
    def _overlaps(first: Path, second: Path) -> bool:
        return first.is_relative_to(second) or second.is_relative_to(first)

    def set_directory(self, directory: Path) -> Path:
        supplied = Path(directory).expanduser()
        if not supplied.is_absolute():
            raise ModelStorageError("Model storage directory must be an absolute path")
        resolved = supplied.resolve(strict=False)
        if any(self._overlaps(resolved, path) for path in self.protected_paths):
            raise ModelStorageError(
                "Model storage must not overlap the Creator Vault, "
                "development workspace, or production source"
            )
        try:
            supplied.mkdir(parents=True, exist_ok=True)
            resolved = supplied.resolve(strict=True)
        except OSError as exc:
            raise ModelStorageError(
                f"Model storage directory cannot be created: {supplied}"
            ) from exc
        if not resolved.is_dir():
            raise ModelStorageError("Model storage location is not a directory")
        if any(self._overlaps(resolved, path) for path in self.protected_paths):
            raise ModelStorageError(
                "Model storage must not overlap the Creator Vault, "
                "development workspace, or production source"
            )
        self.directory = resolved
        return resolved

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _copy_without_overwrite(source: Path, destination: Path) -> None:
        created = False
        try:
            with source.open("rb") as source_stream, destination.open("xb") as target:
                created = True
                shutil.copyfileobj(source_stream, target, length=1024 * 1024)
                target.flush()
                os.fsync(target.fileno())
            shutil.copystat(source, destination)
        except OSError as exc:
            if created:
                destination.unlink(missing_ok=True)
            if isinstance(exc, FileExistsError):
                raise ModelStorageError(
                    f"A model named {destination.name!r} already exists in storage"
                ) from exc
            raise ModelStorageError(
                f"Model file could not be copied into storage: {exc}"
            ) from exc

    def import_model(
        self,
        source: str | Path,
        action: str,
        register: Callable[[str], dict],
    ) -> dict:
        if action not in {"copy", "move", "register"}:
            raise ModelStorageError(
                "Import action must be 'copy', 'move', or 'register'"
            )
        supplied = Path(source).expanduser()
        if not supplied.is_absolute():
            raise ModelStorageError("Model path must be absolute")
        try:
            source_path = supplied.resolve(strict=True)
            if supplied.is_symlink():
                raise ModelStorageError("Symbolic-link model files are not supported")
            if not source_path.is_file() or source_path.suffix.casefold() != ".gguf":
                raise ModelStorageError("Select a regular .gguf model file")
            with source_path.open("rb"):
                pass
        except ModelStorageError:
            raise
        except (OSError, RuntimeError) as exc:
            raise ModelStorageError(
                f"Model file cannot be accessed: {supplied}"
            ) from exc

        if action == "register":
            result = register(str(source_path))
            if self.audit:
                self.audit.record(
                    "model",
                    "creator",
                    "register_in_place",
                    result["model_id"],
                    "ok",
                    {"file_location": str(source_path)},
                )
            return result

        if self._overlaps(source_path, self.directory):
            raise ModelStorageError(
                "This model is already in storage; register it in place instead"
            )
        if any(source_path.is_relative_to(path) for path in self.protected_paths):
            raise ModelStorageError(
                "Models cannot be moved or copied out of protected application data"
            )

        destination = self.directory / supplied.name
        expected_hash = self._sha256(source_path)
        expected_size = source_path.stat().st_size
        created = False
        registered = False
        try:
            if action == "move":
                try:
                    os.link(source_path, destination)
                    created = True
                except FileExistsError as exc:
                    raise ModelStorageError(
                        f"A model named {destination.name!r} already exists in storage"
                    ) from exc
                except OSError as exc:
                    if exc.errno not in {
                        errno.EXDEV,
                        errno.EPERM,
                        errno.EACCES,
                        errno.ENOTSUP,
                        errno.EOPNOTSUPP,
                    }:
                        raise ModelStorageError(
                            f"Model could not be moved into storage: {exc}"
                        ) from exc
                    self._copy_without_overwrite(source_path, destination)
                    created = True
            else:
                self._copy_without_overwrite(source_path, destination)
                created = True

            if (
                destination.stat().st_size != expected_size
                or self._sha256(destination) != expected_hash
            ):
                raise ModelStorageError(
                    "Model transfer verification failed; the original was retained"
                )

            result = register(str(destination))
            registered = True

            if action == "move":
                if (
                    source_path.stat().st_size != expected_size
                    or self._sha256(source_path) != expected_hash
                    or self._sha256(destination) != expected_hash
                ):
                    raise ModelStorageError(
                        "The source changed during transfer; both copies were retained"
                    )
                source_path.unlink()

            if self.audit:
                self.audit.record(
                    "model",
                    "creator",
                    f"{action}_into_storage",
                    result["model_id"],
                    "ok",
                    {
                        "file_location": str(destination),
                        "source_retained": action == "copy",
                    },
                )
            return result
        except Exception:
            if created and not registered:
                destination.unlink(missing_ok=True)
            raise

    def delete_registered_file(self, model_id: str, registry) -> str:
        row = registry.get(model_id)
        if row is None:
            raise ModelStorageError("Model is not registered")
        supplied = Path(row["file_location"])
        try:
            if supplied.is_symlink():
                raise ModelStorageError(
                    "Refusing to delete a model path that became a symbolic link"
                )
            path = supplied.resolve(strict=True)
            if not path.is_file():
                raise ModelStorageError("Registered model path is not a regular file")
        except ModelStorageError:
            raise
        except OSError as exc:
            raise ModelStorageError("Registered model file is missing or inaccessible") from exc
        if any(path.is_relative_to(protected) for protected in self.protected_paths):
            raise ModelStorageError("Refusing to delete a protected application file")
        if (
            path.stat().st_size != row["size_bytes"]
            or self._sha256(path) != row["sha256"]
        ):
            raise ModelStorageError(
                "Model file changed since registration; it was not deleted"
            )

        registry.remove(model_id)
        try:
            path.unlink()
        except OSError as exc:
            raise ModelStorageError(
                "Registration was removed, but the model file could not be deleted: "
                f"{exc}"
            ) from exc
        if self.audit:
            self.audit.record(
                "model",
                "creator",
                "delete_file",
                model_id,
                "ok",
                {"file_location": str(path)},
            )
        return str(path)
