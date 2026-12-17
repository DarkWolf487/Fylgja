from pathlib import Path
import os
import sys

from fylgja.config import AppConfig, clear_model_settings, load_config, save_config
from fylgja.database import connect, migrate
from fylgja.audit import AuditService
from fylgja.vault import CreatorVault
from fylgja.memory import MemoryService
from fylgja.models import LlamaCppAdapter, ModelRegistry
from fylgja.models.storage import ModelStorage
from fylgja.chat import ChatService
from fylgja.execution import ExecutionRunner
from fylgja.development import DevelopmentEngine


def _paths_overlap(first: Path, second: Path) -> bool:
    first = first.expanduser().resolve(strict=False)
    second = second.expanduser().resolve(strict=False)
    return first.is_relative_to(second) or second.is_relative_to(first)


class ApplicationContext:
    def __init__(self, data_dir: Path | None = None):
        self._closed = False
        self.config: AppConfig = load_config(data_dir)
        self.config.data_dir.mkdir(parents=True, exist_ok=True)

        if getattr(sys, "frozen", False):
            production_root = self.config.data_dir / "packaged-production"
        else:
            production_root = Path(os.environ.get(
                "FYLGJA_PRODUCTION_ROOT",
                Path(__file__).resolve().parents[2],
            ))
        for label, path in (
            ("development workspace", self.config.workspace_dir),
            ("production root", production_root),
        ):
            if _paths_overlap(self.config.vault_dir, path):
                raise ValueError(
                    "Creator Vault and "
                    f"{label} must be separate, non-overlapping directories"
                )
        protected_paths = [
            self.config.vault_dir,
            self.config.workspace_dir,
            production_root,
        ]
        model_storage = self.config.model_storage_dir.expanduser().resolve(
            strict=False
        )
        if any(_paths_overlap(model_storage, path) for path in protected_paths):
            raise ValueError(
                "Model storage must not overlap the Creator Vault, "
                "development workspace, or production source"
            )
        self.config.model_storage_dir = model_storage

        self.config.vault_dir.mkdir(parents=True, exist_ok=True)
        self.config.workspace_dir.mkdir(parents=True, exist_ok=True)
        model_storage.mkdir(parents=True, exist_ok=True)
        if getattr(sys, "frozen", False):
            production_root.mkdir(parents=True, exist_ok=True)
        self.connection = connect(self.config.database_path)
        self.migrations = migrate(self.connection)
        self.audit = AuditService(self.connection)
        self.model_storage = ModelStorage(
            model_storage,
            self.audit,
            tuple(protected_paths),
        )
        self.vault = CreatorVault(
            self.connection,
            self.config.vault_dir,
            self.audit,
            self.config.vault_lock_timeout_seconds,
        )
        self.memory = MemoryService(self.connection)
        adapter = LlamaCppAdapter(
            self.config.llama_executable,
            timeout_seconds=self.config.model_timeout_seconds,
            context_size=self.config.model_context_size,
            threads=self.config.model_threads,
            gpu_layers=self.config.model_gpu_layers,
            generation_limit=self.config.model_generation_limit,
        )
        self.models = ModelRegistry(self.connection, self.audit, adapter)
        self.chat = ChatService(
            self.connection,
            self.memory,
            self.models,
            self.config.active_model_id,
        )
        self.runner = ExecutionRunner(
            self.connection,
            self.audit,
            self.config.execution_timeout_seconds,
            protected_paths,
        )
        self.development = DevelopmentEngine(
            self.connection,
            self.audit,
            self.runner,
            self.config.workspace_dir,
            production_root,
        )
        vault_ok, vault_failures = self.vault.verify_integrity()
        self.audit.record(
            "application",
            "system",
            "startup",
            str(self.config.data_dir),
            "ok",
            {
                "migrations": self.migrations,
                "vault_integrity": vault_ok,
                "vault_failures": vault_failures,
                "vault_state": self.vault.state,
            },
        )

    def close(self) -> None:
        if self._closed:
            return
        self.vault.lock()
        self.audit.record(
            "application",
            "system",
            "shutdown",
            str(self.config.data_dir),
            "ok",
        )
        self.connection.close()
        self._closed = True

    def reset_model_registry(self) -> int:
        removed = self.models.reset()
        try:
            clear_model_settings(self.config)
        except Exception as exc:
            self.chat.set_active_model(None)
            raise RuntimeError(
                "Model registrations were cleared, but model settings could not "
                "be persisted"
            ) from exc
        self.chat.set_active_model(None)
        return removed

    def set_model_storage_dir(self, directory: Path) -> Path:
        previous = self.config.model_storage_dir
        resolved = self.model_storage.set_directory(directory)
        try:
            self.config.model_storage_dir = resolved
            save_config(self.config)
        except Exception:
            self.config.model_storage_dir = previous
            self.model_storage.set_directory(previous)
            raise
        self.audit.record(
            "model",
            "creator",
            "set_storage_directory",
            str(resolved),
            "ok",
        )
        return resolved

    def set_model_runtime_settings(
        self,
        *,
        context_size: int,
        threads: int,
        gpu_layers: int,
        generation_limit: int,
        timeout_seconds: int,
    ) -> None:
        adapter = self.models.adapter
        if not isinstance(adapter, LlamaCppAdapter):
            raise RuntimeError("The configured model backend cannot be reconfigured")
        previous = {
            "model_context_size": self.config.model_context_size,
            "model_threads": self.config.model_threads,
            "model_gpu_layers": self.config.model_gpu_layers,
            "model_generation_limit": self.config.model_generation_limit,
            "model_timeout_seconds": self.config.model_timeout_seconds,
        }
        adapter.configure(
            context_size=context_size,
            threads=threads,
            gpu_layers=gpu_layers,
            generation_limit=generation_limit,
            timeout_seconds=timeout_seconds,
        )
        self.config.model_context_size = context_size
        self.config.model_threads = threads
        self.config.model_gpu_layers = gpu_layers
        self.config.model_generation_limit = generation_limit
        self.config.model_timeout_seconds = timeout_seconds
        try:
            save_config(self.config)
        except Exception:
            self.config.model_context_size = previous["model_context_size"]
            self.config.model_threads = previous["model_threads"]
            self.config.model_gpu_layers = previous["model_gpu_layers"]
            self.config.model_generation_limit = previous["model_generation_limit"]
            self.config.model_timeout_seconds = previous["model_timeout_seconds"]
            adapter.configure(
                context_size=previous["model_context_size"],
                threads=previous["model_threads"],
                gpu_layers=previous["model_gpu_layers"],
                generation_limit=previous["model_generation_limit"],
                timeout_seconds=previous["model_timeout_seconds"],
            )
            raise
        self.audit.record(
            "model",
            "creator",
            "set_runtime_settings",
            "llama.cpp",
            "ok",
            {
                "context_size": context_size,
                "threads": threads,
                "gpu_layers": gpu_layers,
                "generation_limit": generation_limit,
                "timeout_seconds": timeout_seconds,
            },
        )

    def set_model_runtime_executable(self, executable: str | None) -> None:
        adapter = self.models.adapter
        if not isinstance(adapter, LlamaCppAdapter):
            raise RuntimeError("The configured model backend cannot be reconfigured")
        previous = self.config.llama_executable
        value = executable.strip() if executable else ""
        self.config.llama_executable = value or None
        adapter.configure_executable(self.config.llama_executable)
        try:
            save_config(self.config)
        except Exception:
            self.config.llama_executable = previous
            adapter.configure_executable(previous)
            raise
        self.audit.record(
            "model",
            "creator",
            "set_runtime_executable",
            self.config.llama_executable or "PATH",
            "ok",
        )

    def status(self) -> dict:
        vault_ok, vault_failures = self.vault.verify_integrity()
        active = None
        if self.models.active_model_id:
            row = self.models.get(self.models.active_model_id)
            if row:
                active = row["display_name"]
        return {
            "vault": self.vault.state,
            "vault_integrity": vault_ok,
            "vault_failures": vault_failures,
            "database": "READY",
            "model": active or "NONE",
            "development": "READY",
            "status": "READY" if vault_ok else "DEGRADED",
        }
