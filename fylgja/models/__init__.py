import hashlib
import os
from pathlib import Path
import re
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
    def __init__(
        self,
        executable: str | None = None,
        timeout_seconds: int = 120,
        context_size: int = 2048,
        threads: int = 1,
        gpu_layers: int = 0,
        generation_limit: int = 256,
    ):
        self.executable = executable
        self.timeout_seconds = max(1, int(timeout_seconds))
        self.context_size = max(1, int(context_size))
        self.threads = max(1, int(threads))
        self.gpu_layers = max(0, int(gpu_layers))
        self.generation_limit = max(1, int(generation_limit))
        self.loaded_metadata: dict | None = None
        self.last_generation_metrics: dict = {}
        self._capabilities: dict | None = None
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
        self._capabilities = None

    def configure_executable(self, executable: str | None) -> None:
        self.executable = executable
        self._capabilities = None

    def configure(
        self,
        *,
        context_size: int,
        threads: int,
        gpu_layers: int,
        generation_limit: int,
        timeout_seconds: int,
    ) -> None:
        values = (context_size, threads, gpu_layers, generation_limit, timeout_seconds)
        if any(isinstance(value, bool) or not isinstance(value, int) for value in values):
            raise ValueError("Runtime settings must be integers")
        if context_size < 128 or threads < 1 or gpu_layers < 0:
            raise ValueError("Context, thread, or GPU layer setting is out of range")
        if generation_limit < 1 or timeout_seconds < 1:
            raise ValueError("Generation limit and timeout must be positive")
        self.context_size = context_size
        self.threads = threads
        self.gpu_layers = gpu_layers
        self.generation_limit = generation_limit
        self.timeout_seconds = timeout_seconds
        self._capabilities = None

    @staticmethod
    def detect_gpu() -> dict:
        nvidia_smi = shutil.which("nvidia-smi")
        if nvidia_smi:
            try:
                result = subprocess.run(
                    [nvidia_smi, "--query-gpu=name", "--format=csv,noheader"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                )
                names = [line.strip() for line in result.stdout.splitlines() if line.strip()]
                if result.returncode == 0 and names:
                    return {"available": True, "backend": "NVIDIA", "devices": names}
            except (OSError, subprocess.TimeoutExpired):
                pass
        if Path("/dev/kfd").exists():
            return {"available": True, "backend": "AMD ROCm", "devices": []}
        return {"available": False, "backend": "CPU", "devices": []}

    def detect_capabilities(self) -> dict:
        if self._capabilities is not None:
            return dict(self._capabilities)
        executable = self._resolved_executable()
        if not executable:
            return {
                "available": False,
                "executable": None,
                "reason": "No llama.cpp-compatible executable is configured",
                "arguments": {},
                "gpu": self.detect_gpu(),
            }
        if "llama-server" in Path(executable).name.lower():
            return {
                "available": False,
                "executable": executable,
                "reason": "llama-server is not supported; configure llama-cli",
                "arguments": {},
                "gpu": self.detect_gpu(),
            }
        if not Path(executable).is_file() or not os.access(executable, os.X_OK):
            return {
                "available": False,
                "executable": executable,
                "reason": f"llama-cli is not an executable file: {executable}",
                "arguments": {},
                "gpu": self.detect_gpu(),
            }
        try:
            result = subprocess.run(
                [executable, "--help"],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {
                "available": False,
                "executable": executable,
                "reason": "Timed out while detecting llama.cpp CLI arguments",
                "arguments": {},
                "gpu": self.detect_gpu(),
            }
        except OSError as exc:
            return {
                "available": False,
                "executable": executable,
                "reason": f"llama.cpp help could not be started: {exc}",
                "arguments": {},
                "gpu": self.detect_gpu(),
            }

        help_text = f"{result.stdout}\n{result.stderr}"
        arguments = {
            "model": "-m" if re.search(r"(?<!\w)-m(?:,|\s)", help_text) else None,
            "prompt": "-p" if re.search(r"(?<!\w)-p(?:,|\s)", help_text) else None,
            "tokens": (
                "-n"
                if re.search(r"(?<!\w)-n(?:,|\s)", help_text)
                else "--n-predict"
                if "--n-predict" in help_text
                else None
            ),
            "context": (
                "-c"
                if re.search(r"(?<!\w)-c(?:,|\s)", help_text)
                else "--ctx-size"
                if "--ctx-size" in help_text
                else None
            ),
            "threads": (
                "-t"
                if re.search(r"(?<!\w)-t(?:,|\s)", help_text)
                else "--threads"
                if "--threads" in help_text
                else None
            ),
            "gpu_layers": (
                "-ngl"
                if re.search(r"(?<!\w)-ngl(?:,|\s)", help_text)
                else "--n-gpu-layers"
                if "--n-gpu-layers" in help_text
                else None
            ),
            "simple_io": "--simple-io" in help_text,
            "no_display_prompt": "--no-display-prompt" in help_text,
        }
        missing = [
            label
            for label in ("model", "prompt", "tokens")
            if arguments[label] is None
        ]
        available = not missing
        reason = (
            "llama-cli is missing required model, prompt, or token-generation arguments"
            if missing
            else "Compatible"
        )
        self._capabilities = {
            "available": available,
            "executable": executable,
            "reason": reason,
            "return_code": result.returncode,
            "arguments": arguments,
            "gpu": self.detect_gpu(),
        }
        return dict(self._capabilities)

    def runtime_status(self) -> dict:
        return self.detect_capabilities()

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
        generation_limit: int | None = None,
    ) -> str:
        capabilities = self.detect_capabilities()
        if not capabilities["available"]:
            raise ModelAdapterError(capabilities["reason"])
        executable = capabilities["executable"]
        arguments = capabilities["arguments"]
        if self.gpu_layers and not arguments["gpu_layers"]:
            raise ModelAdapterError(
                "This llama.cpp executable does not support GPU layer offloading"
            )
        if self.gpu_layers and not capabilities["gpu"]["available"]:
            raise ModelAdapterError(
                "GPU layers are configured, but no supported GPU was detected"
            )
        model_path = Path(metadata["file_location"])
        if not model_path.is_file():
            raise ModelAdapterError("Registered model file is missing")
        if cancellation.is_set():
            raise ModelAdapterError("llama.cpp inference was cancelled")

        token_limit = generation_limit or self.generation_limit
        command = [
            executable,
            arguments["model"],
            str(model_path),
            arguments["prompt"],
            prompt,
            arguments["tokens"],
            str(token_limit),
        ]
        if arguments["context"]:
            command.extend((arguments["context"], str(self.context_size)))
        if arguments["threads"]:
            command.extend((arguments["threads"], str(self.threads)))
        if arguments["gpu_layers"]:
            command.extend((arguments["gpu_layers"], str(self.gpu_layers)))
        if arguments["simple_io"]:
            command.append("--simple-io")
        if arguments["no_display_prompt"]:
            command.append("--no-display-prompt")

        started = time.monotonic()
        with self._process_lock:
            cancellation_generation = self._cancellation_generation
        try:
            process = subprocess.Popen(
                command,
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
                details = stderr.strip()
                if "context" in details.casefold() or "n_ctx" in details.casefold():
                    raise ModelAdapterError(
                        f"llama.cpp context overflow or context configuration error: "
                        f"{details}"
                    )
                raise ModelAdapterError(
                    f"llama.cpp exited with {process.returncode}: {details}"
                )
            output = stdout.strip()
            self.last_generation_metrics = {
                "duration_seconds": round(time.monotonic() - started, 3),
                "token_limit": token_limit,
                "output_characters": len(output),
                "exit_code": process.returncode,
            }
            return output
        finally:
            with self._process_lock:
                self._active_processes.discard(process)

    def health_check(self, metadata: dict) -> tuple[bool, str]:
        capabilities = self.detect_capabilities()
        if not capabilities["available"]:
            return False, capabilities["reason"]
        model_path = Path(metadata["file_location"])
        if not model_path.is_file():
            return False, "Registered model file is missing"
        try:
            read_gguf_metadata(model_path)
        except ModelAdapterError as exc:
            return False, str(exc)
        if self.gpu_layers and not capabilities["gpu"]["available"]:
            return False, "GPU offloading is configured, but no supported GPU was detected"
        if self.gpu_layers and not capabilities["arguments"]["gpu_layers"]:
            return False, "llama.cpp does not support GPU layer offloading"
        if self.context_size != 2048 and not capabilities["arguments"]["context"]:
            return False, "llama.cpp does not support the configured context-size option"
        if self.threads != 1 and not capabilities["arguments"]["threads"]:
            return False, "llama.cpp does not support the configured thread-count option"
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

    @property
    def active_model_id(self) -> str | None:
        return self._loaded_model_id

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
        previous_model_id = self._loaded_model_id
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
        if previous_model_id and previous_model_id != model_id:
            self.unload()
        test_prompt = "Reply with a short greeting."
        try:
            self.adapter.load(metadata)
            generate_cancellable = getattr(
                self.adapter, "generate_cancellable", None
            )
            if generate_cancellable is None:
                test_output = self.adapter.generate(
                    test_prompt, metadata
                )
            else:
                test_output = generate_cancellable(
                    test_prompt,
                    metadata,
                    threading.Event(),
                    generation_limit=8,
                )
            if (
                not isinstance(test_output, str)
                or not test_output.strip()
                or test_output.strip() == test_prompt
            ):
                raise ModelAdapterError(
                    "Model loaded but produced no output during its inference test"
                )
        except Exception as exc:
            cleanup_error = None
            try:
                self.adapter.unload()
            except Exception as cleanup_exc:
                cleanup_error = cleanup_exc
            self.audit.record(
                "model",
                "creator",
                "load",
                model_id,
                "failed",
                {
                    "error": str(exc),
                    "cleanup_error": str(cleanup_error) if cleanup_error else None,
                },
            )
            restore_error = None
            if previous_model_id and previous_model_id != model_id:
                try:
                    self._load(previous_model_id)
                except Exception as restore_exc:
                    restore_error = restore_exc
            if cleanup_error or restore_error:
                raise ModelAdapterError(
                    f"Model inference test failed: {exc}; "
                    f"cleanup error: {cleanup_error or 'none'}; "
                    f"previous-model restore error: {restore_error or 'none'}"
                ) from exc
            if isinstance(exc, ModelAdapterError):
                raise
            raise ModelAdapterError(f"Model inference test failed: {exc}") from exc
        self._loaded_model_id = model_id
        self._metadata_cache[model_id] = dict(metadata)
        metrics = dict(getattr(self.adapter, "last_generation_metrics", {}))
        self.audit.record(
            "model",
            "creator",
            "inference_test",
            model_id,
            "ok",
            {"metrics": metrics},
        )
        now = datetime.now(timezone.utc).isoformat()
        with self.connection:
            self.connection.execute(
                "UPDATE model_registry SET compatibility = ?, last_used_at = ? "
                "WHERE model_id = ?",
                ("compatible", now, model_id),
            )
            self.audit.record("model", "creator", "load", model_id, "ok")
        return dict(metadata)

    def validate_inference(self, model_id: str) -> dict:
        previous_model_id = self._loaded_model_id
        if previous_model_id and previous_model_id != model_id:
            self.unload()
        try:
            metadata = self.load(model_id)
            result = {
                "ok": True,
                "model_id": model_id,
                "display_name": metadata["display_name"],
                "metrics": dict(
                    getattr(self.adapter, "last_generation_metrics", {})
                ),
            }
            self.audit.record(
                "model",
                "creator",
                "inference_test",
                model_id,
                "ok",
                {"metrics": result["metrics"]},
            )
            return result
        finally:
            if previous_model_id and previous_model_id != model_id:
                self.unload()
                self.load(previous_model_id)
            elif previous_model_id is None:
                self.unload()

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
