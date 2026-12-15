from pathlib import Path
import os
import sys

from fylgja.config import AppConfig, clear_model_settings, load_config
from fylgja.database import connect, migrate
from fylgja.audit import AuditService
from fylgja.vault import CreatorVault
from fylgja.memory import MemoryService
from fylgja.models import LlamaCppAdapter, ModelRegistry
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

        self.config.vault_dir.mkdir(parents=True, exist_ok=True)
        self.config.workspace_dir.mkdir(parents=True, exist_ok=True)
        if getattr(sys, "frozen", False):
            production_root.mkdir(parents=True, exist_ok=True)
        self.connection = connect(self.config.database_path)
        self.migrations = migrate(self.connection)
        self.audit = AuditService(self.connection)
        self.vault = CreatorVault(
            self.connection,
            self.config.vault_dir,
            self.audit,
            self.config.vault_lock_timeout_seconds,
        )
        self.memory = MemoryService(self.connection)
        adapter = LlamaCppAdapter(
            self.config.llama_executable,
            timeout_seconds=120,
        )
        self.models = ModelRegistry(self.connection, self.audit, adapter)
        self.chat = ChatService(
            self.connection,
            self.memory,
            self.models,
            self.config.active_model_id,
        )
        protected_paths = [
            self.config.vault_dir,
            production_root,
        ]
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

    def status(self) -> dict:
        vault_ok, vault_failures = self.vault.verify_integrity()
        active = None
        if self.config.active_model_id:
            row = self.models.get(self.config.active_model_id)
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
