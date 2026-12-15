from datetime import datetime, timezone
import difflib
import json
from pathlib import Path
import shutil
import sqlite3

from fylgja.audit import AuditService
from fylgja.execution import ExecutionRunner


class DevelopmentError(Exception):
    pass


class DevelopmentEngine:
    def __init__(
        self,
        connection: sqlite3.Connection,
        audit: AuditService,
        runner: ExecutionRunner,
        workspace_dir: Path,
        production_root: Path,
    ):
        self.connection = connection
        self.audit = audit
        self.runner = runner
        self.workspace_dir = workspace_dir
        self.production_root = production_root
        self.workspace_dir.mkdir(parents=True, exist_ok=True)
        self.production_root.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def create_job(self, request: str) -> dict:
        now = self._now()
        with self.connection:
            cursor = self.connection.execute(
                """INSERT INTO development_jobs
                   (request, status, workspace, created_at, updated_at, result)
                   VALUES (?, 'created', NULL, ?, ?, NULL)""",
                (request, now, now),
            )
            job_id = int(cursor.lastrowid)
        workspace = (self.workspace_dir / f"job-{job_id}" / "staging").resolve()
        workspace.mkdir(parents=True, exist_ok=True)
        with self.connection:
            self.connection.execute(
                "UPDATE development_jobs SET workspace = ?, updated_at = ? "
                "WHERE id = ?",
                (str(workspace), now, job_id),
            )
        (workspace / "REQUEST.txt").write_text(request, encoding="utf-8")
        self.audit.record(
            "development", "creator", "create_job", str(job_id), "ok",
            {"workspace": str(workspace)},
        )
        return self.get_job(job_id)

    def get_job(self, job_id: int) -> dict:
        row = self.connection.execute(
            "SELECT * FROM development_jobs WHERE id = ?", (job_id,)
        ).fetchone()
        if row is None:
            raise DevelopmentError("Development job not found")
        patches = list(
            self.connection.execute(
                "SELECT * FROM patches WHERE job_id = ? ORDER BY id",
                (job_id,),
            )
        )
        executions = list(
            self.connection.execute(
                "SELECT * FROM execution_records WHERE job_id = ? ORDER BY id",
                (job_id,),
            )
        )
        return {"job": row, "patches": patches, "executions": executions}

    def list_jobs(self) -> list[sqlite3.Row]:
        return list(
            self.connection.execute(
                "SELECT * FROM development_jobs ORDER BY id DESC"
            )
        )

    def _safe_relative_path(self, relative_path: str) -> tuple[Path, Path]:
        relative = Path(relative_path)
        if relative.is_absolute() or ".." in relative.parts:
            raise DevelopmentError("Candidate path must stay inside the staged workspace")
        if not relative.parts or str(relative) in {".", ".."}:
            raise DevelopmentError("Candidate path is empty")
        return relative, (self.production_root / relative).resolve(strict=False)

    def prepare_candidate(
        self, job_id: int, relative_path: str, content: str
    ) -> dict:
        job = self.connection.execute(
            "SELECT * FROM development_jobs WHERE id = ?", (job_id,)
        ).fetchone()
        if job is None:
            raise DevelopmentError("Development job not found")
        relative, production_file = self._safe_relative_path(relative_path)
        workspace = Path(job["workspace"]).resolve(strict=True)
        if not self._is_within(workspace, workspace):
            raise DevelopmentError("Invalid workspace")
        candidate = (workspace / relative).resolve(strict=False)
        if not candidate.resolve(strict=False).is_relative_to(workspace):
            raise DevelopmentError("Candidate path escapes staged workspace")
        if candidate.is_symlink():
            raise DevelopmentError("Symlinks are not allowed in candidate files")
        candidate.parent.mkdir(parents=True, exist_ok=True)
        candidate.write_text(content, encoding="utf-8")

        if production_file.is_file():
            original = production_file.read_text(encoding="utf-8")
        else:
            original = ""
        proposed = content
        diff = "".join(
            difflib.unified_diff(
                original.splitlines(keepends=True),
                proposed.splitlines(keepends=True),
                fromfile=f"a/{relative.as_posix()}",
                tofile=f"b/{relative.as_posix()}",
            )
        )
        affected = json.dumps([relative.as_posix()])
        now = self._now()
        with self.connection:
            cursor = self.connection.execute(
                """INSERT INTO patches
                   (job_id, affected_files, diff, approval_state,
                    integration_result, created_at)
                   VALUES (?, ?, ?, 'pending', NULL, ?)""",
                (job_id, affected, diff, now),
            )
            patch_id = int(cursor.lastrowid)
            self.connection.execute(
                "UPDATE development_jobs SET status = 'waiting_for_review', "
                "updated_at = ? WHERE id = ?",
                (now, job_id),
            )
        self.audit.record(
            "development", "development-engine", "prepare_candidate",
            str(patch_id), "ok", {"job_id": job_id, "affected": [relative.as_posix()]},
        )
        return self.get_patch(patch_id)

    def get_patch(self, patch_id: int) -> dict:
        row = self.connection.execute(
            "SELECT * FROM patches WHERE id = ?", (patch_id,)
        ).fetchone()
        if row is None:
            raise DevelopmentError("Patch not found")
        return dict(row)

    @staticmethod
    def _is_within(path: Path, allowed: Path) -> bool:
        try:
            path.resolve(strict=False).relative_to(allowed.resolve(strict=True))
            return True
        except ValueError:
            return False

    def approve_patch(self, patch_id: int) -> dict:
        patch = self.get_patch(patch_id)
        now = self._now()
        with self.connection:
            self.connection.execute(
                "UPDATE patches SET approval_state = 'approved' WHERE id = ?",
                (patch_id,),
            )
            self.connection.execute(
                "UPDATE development_jobs SET status = 'approved', updated_at = ? "
                "WHERE id = ?",
                (now, patch["job_id"]),
            )
        self.audit.record(
            "development", "creator", "approve_patch", str(patch_id), "ok"
        )
        return self.get_patch(patch_id)

    def reject_patch(self, patch_id: int) -> dict:
        patch = self.get_patch(patch_id)
        now = self._now()
        with self.connection:
            self.connection.execute(
                "UPDATE patches SET approval_state = 'rejected' WHERE id = ?",
                (patch_id,),
            )
            self.connection.execute(
                "UPDATE development_jobs SET status = 'rejected', updated_at = ? "
                "WHERE id = ?",
                (now, patch["job_id"]),
            )
        self.audit.record(
            "development", "creator", "reject_patch", str(patch_id), "ok"
        )
        return self.get_patch(patch_id)

    def execute_in_workspace(
        self, job_id: int, command: list[str] | str
    ) -> dict:
        job = self.connection.execute(
            "SELECT * FROM development_jobs WHERE id = ?", (job_id,)
        ).fetchone()
        if job is None:
            raise DevelopmentError("Development job not found")
        workspace = Path(job["workspace"]).resolve(strict=True)
        return self.runner.execute(command, workspace, job_id=job_id)

    def _create_checkpoint(self, patch_id: int) -> Path:
        patch = self.get_patch(patch_id)
        job = self.get_job(patch["job_id"])["job"]
        workspace = Path(job["workspace"]).resolve(strict=True)
        checkpoint_dir = workspace.parent / "checkpoint"
        checkpoint_dir.mkdir(parents=True, exist_ok=True)
        affected = json.loads(patch["affected_files"])
        manifest: dict[str, dict] = {}
        for relative_name in affected:
            relative = Path(relative_name)
            production_file = (self.production_root / relative).resolve(strict=False)
            if not production_file.is_relative_to(self.production_root.resolve()):
                raise DevelopmentError("Checkpoint path escapes production root")
            if production_file.is_symlink():
                raise DevelopmentError("Production file is unexpectedly a symlink")
            if production_file.is_file():
                snapshot = checkpoint_dir / relative
                snapshot.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(production_file, snapshot)
                manifest[relative_name] = {
                    "existed": True,
                    "snapshot": str(snapshot),
                }
            else:
                manifest[relative_name] = {"existed": False, "snapshot": None}
        manifest_path = checkpoint_dir / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        self.audit.record(
            "development", "development-engine", "create_checkpoint",
            str(patch_id), "ok", {"checkpoint": str(checkpoint_dir)},
        )
        return checkpoint_dir

    def integrate(
        self,
        patch_id: int,
        post_integration_command: list[str] | None = None,
    ) -> dict:
        patch = self.get_patch(patch_id)
        if patch["approval_state"] != "approved":
            raise DevelopmentError("Patch has not been explicitly approved")
        job = self.get_job(patch["job_id"])["job"]
        workspace = Path(job["workspace"]).resolve(strict=True)
        checkpoint = self._create_checkpoint(patch_id)

        affected = json.loads(patch["affected_files"])
        for relative_name in affected:
            relative = Path(relative_name)
            candidate = (workspace / relative).resolve(strict=False)
            if not candidate.is_relative_to(workspace):
                raise DevelopmentError("Candidate path escapes staged workspace")
            if not candidate.is_file():
                raise DevelopmentError(f"Candidate file missing: {relative_name}")
            destination = (self.production_root / relative).resolve(strict=False)
            if not destination.is_relative_to(self.production_root.resolve()):
                raise DevelopmentError("Integration path escapes production root")
            if destination.is_symlink():
                raise DevelopmentError("Destination is a symlink")
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(candidate, destination)

        now = self._now()
        validation: dict | None = None
        if post_integration_command:
            validation = self.runner.execute(
                post_integration_command,
                self.production_root.resolve(strict=True),
                job_id=patch["job_id"],
            )
            if not validation["ok"]:
                self._restore_checkpoint(patch_id, checkpoint)
                with self.connection:
                    self.connection.execute(
                        "UPDATE patches SET integration_result = 'rolled_back' "
                        "WHERE id = ?",
                        (patch_id,),
                    )
                    self.connection.execute(
                        "UPDATE development_jobs SET status = 'rolled_back', "
                        "updated_at = ? WHERE id = ?",
                        (now, patch["job_id"]),
                    )
                self.audit.record(
                    "development", "development-engine", "rollback",
                    str(patch_id), "failure",
                    {"validation": validation},
                )
                return {
                    "ok": False,
                    "rolled_back": True,
                    "validation": validation,
                    "checkpoint": str(checkpoint),
                }

        with self.connection:
            self.connection.execute(
                "UPDATE patches SET integration_result = 'integrated' "
                "WHERE id = ?",
                (patch_id,),
            )
            self.connection.execute(
                "UPDATE development_jobs SET status = 'integrated', updated_at = ? "
                "WHERE id = ?",
                (now, patch["job_id"]),
            )
        self.audit.record(
            "development", "development-engine", "integrate",
            str(patch_id), "ok", {"validation": validation},
        )
        return {
            "ok": True,
            "rolled_back": False,
            "validation": validation,
            "checkpoint": str(checkpoint),
        }

    def _restore_checkpoint(self, patch_id: int, checkpoint: Path) -> None:
        manifest_path = checkpoint / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for relative_name, state in manifest.items():
            relative = Path(relative_name)
            destination = (self.production_root / relative).resolve(strict=False)
            if not destination.is_relative_to(self.production_root.resolve()):
                raise DevelopmentError("Rollback path escapes production root")
            if state["existed"]:
                snapshot = Path(state["snapshot"])
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(snapshot, destination)
            elif destination.is_file():
                destination.unlink()
