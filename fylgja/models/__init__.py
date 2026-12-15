import hashlib
import os
from pathlib import Path
import signal
import shutil
import sqlite3
import struct
import subprocess
import threading
import time
from datetime import datetime, timezone
from typing import BinaryIO

from fylgja.audit import AuditService


_GGUF_MAGIC = b"GGUF"
_GGUF_HEADER_SIZE = 24
_GGUF_MAX_METADATA = 1_000_000
_GGUF_MAX_STRING = 16 * 1024 * 1024
_GGUF_TYPES = {
    0: ("<B", 1),
    1: ("<b", 1),
    2: ("<H", 2),
    3: ("<h", 2),
    4: ("<I", 4),
    5: ("<i", 4),
    6: ("<f", 4),
    7: ("<?", 1),
    10: ("<Q", 8),
    11: ("<q", 8),
    12: ("<d", 8),
}
_GGUF_EXTRACTED_KEYS = {
    "general.architecture",
    "general.name",
    "general.file_type",
    "general.parameter_count",
}
_GGUF_EXPECTED_TYPES = {
    "general.architecture": {8},
    "general.name": {8},
    "general.file_type": {0, 1, 2, 3, 4, 5, 10, 11},
    "general.parameter_count": {0, 1, 2, 3, 4, 5, 10, 11},
}


class ModelAdapterError(Exception):
    pass


class _GGUFReader:
    def __init__(self, stream: BinaryIO, file_size: int):
        self.stream = stream
        self.file_size = file_size

    def read_exact(self, size: int) -> bytes:
        if size < 0 or self.stream.tell() + size > self.file_size:
            raise ModelAdapterError("GGUF metadata is truncated or invalid")
        value = self.stream.read(size)
        if len(value) != size:
            raise ModelAdapterError("GGUF metadata is truncated or invalid")
        return value

    def unpack(self, fmt: str):
        size = struct.calcsize(fmt)
        return struct.unpack(fmt, self.read_exact(size))[0]

    def read_string(self) -> str:
        length = self.unpack("<Q")
        if length > _GGUF_MAX_STRING:
            raise ModelAdapterError("GGUF metadata string is unreasonably large")
        try:
            return self.read_exact(length).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ModelAdapterError("GGUF metadata contains invalid UTF-8") from exc

    def read_value(self, value_type: int, *, extract: bool = False):
        if value_type == 8:
            value = self.read_string()
            return value if extract else None
        if value_type == 9:
            element_type = self.unpack("<I")
            count = self.unpack("<Q")
            if count > _GGUF_MAX_METADATA:
                raise ModelAdapterError("GGUF metadata array is unreasonably large")
            if element_type == 9:
                raise ModelAdapterError("Nested GGUF metadata arrays are unsupported")
            values = []
            for _ in range(count):
                value = self.read_value(element_type, extract=extract)
                if extract:
                    values.append(value)
            return values if extract else None
        scalar = _GGUF_TYPES.get(value_type)
        if scalar is None:
            raise ModelAdapterError(f"Unsupported GGUF metadata type: {value_type}")
        fmt, size = scalar
        value = self.unpack(fmt)
        return value if extract else None


def read_gguf_metadata(path: Path) -> dict:
    try:
        file_size = path.stat().st_size
        with path.open("rb") as stream:
            reader = _GGUFReader(stream, file_size)
            if reader.read_exact(4) != _GGUF_MAGIC:
                raise ModelAdapterError("Invalid GGUF magic header")
            version = reader.unpack("<I")
            if version not in {1, 2, 3}:
                raise ModelAdapterError(f"Unsupported GGUF version: {version}")
            reader.unpack("<Q")
            metadata_count = reader.unpack("<Q")
            if metadata_count > _GGUF_MAX_METADATA:
                raise ModelAdapterError("GGUF metadata entry count is unreasonably large")
            metadata = {"gguf_version": version}
            for _ in range(metadata_count):
                key = reader.read_string()
                value_type = reader.unpack("<I")
                if (
                    key in _GGUF_EXPECTED_TYPES
                    and value_type not in _GGUF_EXPECTED_TYPES[key]
                ):
                    raise ModelAdapterError(
                        f"GGUF metadata type is invalid for {key}"
                    )
                value = reader.read_value(
                    value_type,
                    extract=key in _GGUF_EXTRACTED_KEYS,
                )
                if key in _GGUF_EXTRACTED_KEYS:
                    metadata[key.removeprefix("general.")] = value
            return metadata
    except ModelAdapterError:
        raise
    except OSError as exc:
        raise ModelAdapterError(f"GGUF model cannot be read: {path.name}") from exc
    except (OverflowError, struct.error) as exc:
        raise ModelAdapterError("GGUF metadata is malformed") from exc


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

    def stop_active(self) -> None:
        self.unload()

    def clear_runtime_settings(self) -> None:
        pass


class LlamaCppAdapter(ModelAdapter):
    def __init__(self, executable: str | None = None, timeout_seconds: int = 120):
        self.executable = executable
        self.timeout_seconds = max(1, int(timeout_seconds))
        self.loaded_metadata: dict | None = None
        self._process_lock = threading.RLock()
        self._active_processes: set[subprocess.Popen] = set()
        self._cancellation_generation = 0

    def _resolved_executable(self) -> str | None:
        executable = self.executable
        if executable:
            candidate = Path(executable).expanduser()
            if candidate.is_absolute() or os.sep in executable:
                return str(candidate.resolve(strict=False))
            return shutil.which(executable)
        return shutil.which("llama-cli")

    def load(self, metadata: dict) -> None:
        ok, reason = self.health_check(metadata)
        if not ok:
            raise ModelAdapterError(reason)
        self.loaded_metadata = dict(metadata)

    def unload(self) -> None:
        self.stop_active()
        self.loaded_metadata = None

    def clear_runtime_settings(self) -> None:
        self.executable = None

    @staticmethod
    def _terminate_process(process: subprocess.Popen) -> None:
        if process.poll() is not None:
            return
        try:
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGTERM)
            else:
                process.terminate()
        except ProcessLookupError:
            return
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            if os.name == "posix":
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    return
            else:
                process.kill()
            process.wait(timeout=5)

    def stop_active(self) -> None:
        with self._process_lock:
            self._cancellation_generation += 1
            processes = tuple(self._active_processes)
        for process in processes:
            self._terminate_process(process)

    def generate(self, prompt: str, metadata: dict) -> str:
        return self.generate_cancellable(prompt, metadata, threading.Event())

    def generate_cancellable(
        self,
        prompt: str,
        metadata: dict,
        cancellation: threading.Event,
    ) -> str:
        executable = self._resolved_executable()
        if not executable:
            raise ModelAdapterError("No llama.cpp-compatible executable is configured")
        if "llama-server" in Path(executable).name.lower():
            raise ModelAdapterError(
                "llama-server is a server binary; this adapter requires llama-cli"
            )
        model_path = Path(metadata["file_location"])
        if not model_path.is_file():
            raise ModelAdapterError("Registered model file is missing")
        if cancellation.is_set():
            raise ModelAdapterError("llama.cpp inference was cancelled")

        with self._process_lock:
            cancellation_generation = self._cancellation_generation
        try:
            process = subprocess.Popen(
                [
                    executable,
                    "-m",
                    str(model_path),
                    "-p",
                    prompt,
                    "-n",
                    "256",
                    "--simple-io",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=(os.name == "posix"),
            )
        except OSError as exc:
            raise ModelAdapterError(f"llama.cpp could not be started: {exc}") from exc

        with self._process_lock:
            self._active_processes.add(process)
            cancelled = (
                cancellation.is_set()
                or cancellation_generation != self._cancellation_generation
            )
        if cancelled:
            self._terminate_process(process)
        try:
            deadline = time.monotonic() + self.timeout_seconds
            stdout = stderr = ""
            while True:
                with self._process_lock:
                    cancelled = cancelled or cancellation.is_set() or (
                        cancellation_generation != self._cancellation_generation
                    )
                if cancelled:
                    self._terminate_process(process)
                    stdout, stderr = process.communicate()
                    raise ModelAdapterError("llama.cpp inference was cancelled")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._terminate_process(process)
                    process.communicate()
                    raise ModelAdapterError(
                        f"llama.cpp inference timed out after {self.timeout_seconds} seconds"
                    )
                try:
                    stdout, stderr = process.communicate(timeout=min(0.1, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
            with self._process_lock:
                cancelled = cancelled or cancellation.is_set() or (
                    cancellation_generation != self._cancellation_generation
                )
            if cancelled:
                raise ModelAdapterError("llama.cpp inference was cancelled")
            if process.returncode != 0:
                raise ModelAdapterError(
                    f"llama.cpp exited with {process.returncode}: {stderr.strip()}"
                )
            return stdout.strip()
        finally:
            with self._process_lock:
                self._active_processes.discard(process)

    def health_check(self, metadata: dict) -> tuple[bool, str]:
        executable = self._resolved_executable()
        if not executable:
            return False, "No llama.cpp-compatible executable is configured"
        if "llama-server" in Path(executable).name.lower():
            return False, "llama-server detected; this adapter requires llama-cli"
        if not Path(executable).is_file() or not os.access(executable, os.X_OK):
            return False, f"llama-cli is not an executable file: {executable}"
        model_path = Path(metadata["file_location"])
        if not model_path.is_file():
            return False, "Registered model file is missing"
        try:
            read_gguf_metadata(model_path)
        except ModelAdapterError as exc:
            return False, str(exc)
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
        self._metadata_cache: dict[str, dict] = {}
        self._generation_condition = threading.Condition(threading.RLock())
        self._active_generations = 0
        self._generation_cancellations: set[threading.Event] = set()
        self._resetting = False

    @staticmethod
    def sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def register(self, file_location: str, display_name: str | None = None) -> dict:
        with self._generation_condition:
            while self._resetting:
                self._generation_condition.wait()
            return self._register(file_location, display_name)

    def _register(self, file_location: str, display_name: str | None = None) -> dict:
        try:
            supplied_path = Path(file_location).expanduser()
            if not supplied_path.is_absolute():
                raise ModelAdapterError("Model path must be absolute")
            path = supplied_path.resolve(strict=True)
            if not path.is_file():
                raise ModelAdapterError("Model path must refer to a regular file")
            if path.suffix.casefold() != ".gguf":
                raise ModelAdapterError("Unsupported model file type; expected .gguf")
            with path.open("rb") as stream:
                if not os.access(path, os.R_OK):
                    raise ModelAdapterError("Model file is not readable")
                header = stream.read(_GGUF_HEADER_SIZE)
            if len(header) < _GGUF_HEADER_SIZE:
                raise ModelAdapterError("GGUF model is too small to contain a valid header")
            metadata_from_file = read_gguf_metadata(path)
        except ModelAdapterError:
            raise
        except (OSError, RuntimeError) as exc:
            raise ModelAdapterError(f"Model file cannot be accessed: {file_location}") from exc

        size = path.stat().st_size
        sha256 = self.sha256(path)
        model_id = sha256
        if self.get(model_id) is not None:
            raise ModelAdapterError("This GGUF model is already registered")
        inferred_name = metadata_from_file.get("name") or path.stem
        metadata = {
            "model_id": model_id,
            "display_name": display_name or inferred_name,
            "file_location": str(path),
            "file_type": "GGUF",
            "size_bytes": size,
            "sha256": sha256,
            "compatibility": "unverified",
            **metadata_from_file,
        }
        ok, reason = self.adapter.health_check(metadata)
        metadata["compatibility"] = "compatible" if ok else "runtime-unavailable"
        now = datetime.now(timezone.utc).isoformat()
        try:
            with self.connection:
                self.connection.execute(
                    """INSERT INTO model_registry
                       (model_id, display_name, file_location, file_type, size_bytes,
                        sha256, compatibility, registered_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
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
                    {
                        "file_location": str(path),
                        "compatibility": metadata["compatibility"],
                    },
                )
        except sqlite3.IntegrityError as exc:
            raise ModelAdapterError("This GGUF model is already registered") from exc
        self._metadata_cache[model_id] = metadata
        return dict(metadata)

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

    def validate(self, model_id: str) -> dict:
        row = self.get(model_id)
        if row is None:
            raise ModelAdapterError("Model is not registered")
        metadata = dict(row)
        path = Path(metadata["file_location"])
        try:
            if not path.is_absolute() or not path.is_file():
                raise ModelAdapterError(
                    "Registered model path is missing or not absolute"
                )
            if path.suffix.casefold() != ".gguf":
                raise ModelAdapterError("Registered model path is not a .gguf file")
            actual_size = path.stat().st_size
            if actual_size != metadata["size_bytes"]:
                raise ModelAdapterError("Registered model file size has changed")
            actual_hash = self.sha256(path)
            if actual_hash != metadata["sha256"]:
                raise ModelAdapterError("Registered model file hash has changed")
            extracted = read_gguf_metadata(path)
        except ModelAdapterError:
            raise
        except OSError as exc:
            raise ModelAdapterError("Registered model file cannot be accessed") from exc
        ok, reason = self.adapter.health_check({**metadata, **extracted})
        return {
            "ok": ok,
            "reason": reason,
            "size_bytes": actual_size,
            "sha256": actual_hash,
            **extracted,
        }

    def remove(self, model_id: str) -> None:
        with self._generation_condition:
            while self._resetting:
                self._generation_condition.wait()
            if self._loaded_model_id == model_id:
                self.unload()
            with self.connection:
                self.connection.execute(
                    "DELETE FROM model_registry WHERE model_id = ?", (model_id,)
                )
                self.audit.record("model", "creator", "remove", model_id, "ok")
            self._metadata_cache.pop(model_id, None)

    def load(self, model_id: str) -> dict:
        with self._generation_condition:
            while self._resetting:
                self._generation_condition.wait()
            return self._load(model_id)

    def _load(self, model_id: str) -> dict:
        row = self.get(model_id)
        if row is None:
            raise ModelAdapterError("Model is not registered")
        validation = self.validate(model_id)
        if not validation["ok"]:
            raise ModelAdapterError(validation["reason"])
        metadata = dict(self._metadata_cache.get(model_id) or dict(row))
        metadata.update(validation)
        ok, reason = self.adapter.health_check(metadata)
        if not ok:
            raise ModelAdapterError(reason)
        if self._loaded_model_id and self._loaded_model_id != model_id:
            self.unload()
        self.adapter.load(metadata)
        self._loaded_model_id = model_id
        self._metadata_cache[model_id] = dict(metadata)
        now = datetime.now(timezone.utc).isoformat()
        with self.connection:
            self.connection.execute(
                "UPDATE model_registry SET compatibility = ?, last_used_at = ? "
                "WHERE model_id = ?",
                ("compatible", now, model_id),
            )
            self.audit.record("model", "creator", "load", model_id, "ok")
        return dict(metadata)

    def unload(self) -> None:
        with self._generation_condition:
            while self._resetting:
                self._generation_condition.wait()
            self._resetting = True
        try:
            with self._generation_condition:
                for cancellation in self._generation_cancellations:
                    cancellation.set()
            self.adapter.stop_active()
            with self._generation_condition:
                while self._active_generations:
                    self._generation_condition.wait()
            model_id = self._loaded_model_id
            self.adapter.unload()
            self._loaded_model_id = None
            self._metadata_cache.clear()
            if model_id:
                self.audit.record("model", "creator", "unload", model_id, "ok")
        finally:
            with self._generation_condition:
                self._resetting = False
                self._generation_condition.notify_all()

    def reset(self) -> int:
        with self._generation_condition:
            while self._resetting:
                self._generation_condition.wait()
            self._resetting = True
        try:
            with self._generation_condition:
                for cancellation in self._generation_cancellations:
                    cancellation.set()
            self.adapter.stop_active()
            with self._generation_condition:
                while self._active_generations:
                    self._generation_condition.wait()
            self.adapter.unload()
            self.adapter.clear_runtime_settings()
            self._loaded_model_id = None
            with self.connection:
                count = int(
                    self.connection.execute(
                        "SELECT COUNT(*) FROM model_registry"
                    ).fetchone()[0]
                )
                self.connection.execute("DELETE FROM model_registry")
                self.audit.record(
                    "model", "creator", "reset_registry", "model_registry", "ok",
                    {"removed_registrations": count, "model_files_deleted": False},
                )
            self._metadata_cache.clear()
            return count
        finally:
            with self._generation_condition:
                self._resetting = False
                self._generation_condition.notify_all()

    def generate(self, model_id: str, prompt: str) -> dict:
        with self._generation_condition:
            while self._resetting:
                self._generation_condition.wait()
            if model_id != self._loaded_model_id:
                return {"ok": False, "error": "Requested model is not loaded"}
            self._active_generations += 1
            cancellation = threading.Event()
            self._generation_cancellations.add(cancellation)
        try:
            row = self.get(model_id)
            if row is None:
                return {"ok": False, "error": "Model is not registered"}
            metadata = self._metadata_cache.get(model_id) or dict(row)
            generate_cancellable = getattr(
                self.adapter, "generate_cancellable", None
            )
            if generate_cancellable is None:
                text = self.adapter.generate(prompt, metadata)
            else:
                text = generate_cancellable(prompt, metadata, cancellation)
            return {"ok": True, "text": text}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        finally:
            with self._generation_condition:
                self._active_generations -= 1
                self._generation_cancellations.discard(cancellation)
                self._generation_condition.notify_all()
