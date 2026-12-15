import hashlib
import os
from pathlib import Path
from datetime import datetime, timezone
import sqlite3
import subprocess

from fylgja.audit import AuditService


class ModelAdapterError(Exception):
    pass


class ModelAdapter:
    def load(self, metadata: dict) -> None:
        raise NotImplementedError

    def unload(self) -> None:
        raise NotImplementedError

    def generate(self, prompt: str, metadata: dict) -> str:
        raise NotImplementedError

    def health_check(self, metadata: dict) -> tuple[bool, str]:
        raise NotImplementedError

    def metadata(self) -> dict:
        raise NotImplementedError


class LlamaCppAdapter(ModelAdapter):
    def __init__(self, executable: str | None = None, timeout_seconds: int = 120):
        self.executable = executable
        self.timeout_seconds = timeout_seconds
        self.loaded_metadata: dict | None = None

    def _resolved_executable(self) -> str | None:
        executable = self.executable
        if executable:
            return str(Path(executable).expanduser())
        import shutil
        return shutil.which("llama-cli")

    def load(self, metadata: dict) -> None:
        ok, reason = self.health_check(metadata)
        if not ok:
            raise ModelAdapterError(reason)
        self.loaded_metadata = metadata

    def unload(self) -> None:
        self.loaded_metadata = None

    def generate(self, prompt: str, metadata: dict) -> str:
        executable = self._resolved_executable()
        if not executable:
            raise ModelAdapterError("No llama.cpp-compatible executable is configured")
        if "llama-server" in Path(executable).name.lower():
            raise ModelAdapterError(
                "llama-server is a server binary; v0.1 requires llama-cli"
            )
        model_path = Path(metadata["file_location"])
        if not model_path.is_file():
            raise ModelAdapterError("Registered model file is missing")
        result = subprocess.run(
            [executable, "-m", str(model_path), "-p", prompt, "-n", "256", "--simple-io"],
            capture_output=True,
            text=True,
            timeout=self.timeout_seconds,
            check=False,
        )
        if result.returncode != 0:
            raise ModelAdapterError(
                f"llama.cpp exited with {result.returncode}: {result.stderr.strip()}"
            )
        return result.stdout.strip()

    def health_check(self, metadata: dict) -> tuple[bool, str]:
        executable = self._resolved_executable()
        if not executable:
            return False, "No llama.cpp-compatible executable is configured"
        if "llama-server" in Path(executable).name.lower():
            return False, "llama-server detected; v0.1 requires llama-cli"
        if os.sep in executable and not Path(executable).is_file():
            return False, f"Executable not found: {executable}"
        model_path = Path(metadata["file_location"])
        if not model_path.is_file():
            return False, "Registered model file is missing"
        if model_path.suffix.lower() != ".gguf":
            return False, "Only .gguf model files are supported"
        return True, "Compatible"

    def metadata(self) -> dict:
        return dict(self.loaded_metadata or {})


class ModelRegistry:
    def __init__(
        self,
        connection: sqlite3.Connection,
        audit: AuditService,
        adapter: ModelAdapter,
    ):
        self.connection = connection
        self.audit = audit
        self.adapter = adapter
        self._loaded_model_id: str | None = None

    @staticmethod
    def sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def register(self, file_location: str, display_name: str | None = None) -> dict:
        path = Path(file_location).expanduser().resolve(strict=False)
        if not path.is_file():
            raise ModelAdapterError("Model file does not exist")
        if path.suffix.lower() != ".gguf":
            raise ModelAdapterError("Unsupported model file type; expected .gguf")
        size = path.stat().st_size
        sha256 = self.sha256(path)
        model_id = sha256
        metadata = {
            "model_id": model_id,
            "display_name": display_name or path.stem,
            "file_location": str(path),
            "file_type": "GGUF",
            "size_bytes": size,
            "sha256": sha256,
            "compatibility": "unverified",
        }
        ok, reason = self.adapter.health_check(metadata)
        metadata["compatibility"] = "compatible" if ok else "runtime-unavailable"
        now = datetime.now(timezone.utc).isoformat()
        with self.connection:
            self.connection.execute(
                """INSERT INTO model_registry
                   (model_id, display_name, file_location, file_type, size_bytes,
                    sha256, compatibility, registered_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(model_id) DO UPDATE SET
                   display_name=excluded.display_name,
                   file_location=excluded.file_location,
                   file_type=excluded.file_type,
                   size_bytes=excluded.size_bytes,
                   sha256=excluded.sha256,
                   compatibility=excluded.compatibility""",
                (
                    model_id,
                    metadata["display_name"],
                    metadata["file_location"],
                    metadata["file_type"],
                    size,
                    sha256,
                    metadata["compatibility"],
                    now,
                ),
            )
        self.audit.record(
            "model", "creator", "register", model_id, "ok",
            {"file_location": str(path), "compatibility": metadata["compatibility"]},
        )
        return metadata

    def list(self) -> list[sqlite3.Row]:
        return list(
            self.connection.execute(
                "SELECT * FROM model_registry ORDER BY registered_at DESC"
            )
        )

    def get(self, model_id: str) -> sqlite3.Row | None:
        return self.connection.execute(
            "SELECT * FROM model_registry WHERE model_id = ?", (model_id,)
        ).fetchone()

    def remove(self, model_id: str) -> None:
        with self.connection:
            self.connection.execute(
                "DELETE FROM model_registry WHERE model_id = ?", (model_id,)
            )
        self.audit.record("model", "creator", "remove", model_id, "ok")

    def load(self, model_id: str) -> dict:
        row = self.get(model_id)
        if row is None:
            raise ModelAdapterError("Model is not registered")
        metadata = dict(row)
        ok, reason = self.adapter.health_check(metadata)
        if not ok:
            raise ModelAdapterError(reason)
        self.adapter.load(metadata)
        self._loaded_model_id = model_id
        now = datetime.now(timezone.utc).isoformat()
        with self.connection:
            self.connection.execute(
                "UPDATE model_registry SET compatibility = ?, last_used_at = ? "
                "WHERE model_id = ?",
                ("compatible", now, model_id),
            )
        self.audit.record("model", "creator", "load", model_id, "ok")
        return metadata

    def unload(self) -> None:
        if self._loaded_model_id:
            model_id = self._loaded_model_id
            self.adapter.unload()
            self._loaded_model_id = None
            self.audit.record("model", "creator", "unload", model_id, "ok")

    def generate(self, model_id: str, prompt: str) -> dict:
        row = self.get(model_id)
        if row is None:
            return {"ok": False, "error": "Model is not registered"}
        metadata = dict(row)
        try:
            text = self.adapter.generate(prompt, metadata)
            return {"ok": True, "text": text}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
