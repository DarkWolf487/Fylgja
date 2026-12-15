from datetime import datetime, timezone
import json
import os
from pathlib import Path
import resource
import sqlite3
import subprocess
import time

from fylgja.audit import AuditService


class ExecutionError(Exception):
    pass


class ExecutionRunner:
    def __init__(
        self,
        connection: sqlite3.Connection,
        audit: AuditService,
        default_timeout_seconds: int = 30,
        protected_paths: list[Path] | None = None,
    ):
        self.connection = connection
        self.audit = audit
        self.default_timeout_seconds = default_timeout_seconds
        self.protected_paths = [
            path.expanduser().resolve(strict=False)
            for path in (protected_paths or [])
        ]

    def _is_within(self, path: Path, allowed: Path) -> bool:
        try:
            path.relative_to(allowed)
            return True
        except ValueError:
            return False

    def execute(
        self,
        command: list[str] | str,
        allowed_directory: Path,
        timeout_seconds: int | None = None,
        job_id: int | None = None,
    ) -> dict:
        if isinstance(command, str):
            args = command.split()
        else:
            args = list(command)
        if not args:
            raise ExecutionError("Command is empty")

        allowed = allowed_directory.expanduser().resolve(strict=True)
        if not allowed.is_dir():
            raise ExecutionError("Allowed working directory does not exist")

        dangerous_executables = {
            "sudo", "su", "doas", "pkexec", "mount", "umount",
            "shutdown", "reboot", "systemctl", "passwd",
            "sh", "bash", "dash", "zsh", "csh", "tcsh", "powershell",
            "pwsh", "cmd", "cmd.exe",
        }
        executable = Path(args[0]).name.lower()
        if executable in dangerous_executables:
            raise ExecutionError(
                f"Dangerous or privilege-related command blocked: {args[0]}"
            )

        rendered = " ".join(args)
        for protected in self.protected_paths:
            if str(protected) in rendered:
                raise ExecutionError("Protected path is not available to execution")

        for argument in args:
            if argument == args[0]:
                continue
            if ".." in Path(argument).parts:
                raise ExecutionError("Parent traversal is not allowed")
            candidate = Path(argument).expanduser()
            if candidate.is_absolute():
                resolved = candidate.resolve(strict=False)
                if not self._is_within(resolved, allowed):
                    raise ExecutionError(
                        "Absolute paths outside the allowed workspace are not allowed"
                    )

        timeout = timeout_seconds or self.default_timeout_seconds
        start = time.monotonic()
        stdout = ""
        stderr = ""
        exit_code: int | None = None
        result = "ok"
        try:
            environment = {
                key: value
                for key, value in os.environ.items()
                if key not in {
                    "FYLGJA_VAULT_PASSWORD",
                    "FYLGA_VAULT_PASSWORD",
                    "SUDO_ASKPASS",
                    "SUDO_USER",
                }
            }
            process = subprocess.Popen(
                args,
                cwd=allowed,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=environment,
                start_new_session=True,
                preexec_fn=self._child_limits if os.name == "posix" else None,
            )
            try:
                stdout, stderr = process.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, 9)
                stdout, stderr = process.communicate()
                exit_code = process.returncode
                result = "timeout"
            else:
                exit_code = process.returncode
                if exit_code != 0:
                    result = "failure"
        except FileNotFoundError as exc:
            stderr = str(exc)
            exit_code = 127
            result = "failure"
        except PermissionError as exc:
            stderr = str(exc)
            exit_code = 126
            result = "failure"

        duration = time.monotonic() - start
        with self.connection:
            cursor = self.connection.execute(
                """INSERT INTO execution_records
                   (job_id, command, working_directory, stdout, stderr,
                    exit_code, duration_seconds, result, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    job_id,
                    json.dumps(args),
                    str(allowed),
                    stdout,
                    stderr,
                    exit_code,
                    duration,
                    result,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            record_id = int(cursor.lastrowid)
        self.audit.record(
            "execution",
            "development-engine",
            "execute",
            str(allowed),
            result,
            {
                "command": args,
                "exit_code": exit_code,
                "duration_seconds": duration,
                "record_id": record_id,
            },
        )
        return {
            "ok": result == "ok",
            "result": result,
            "stdout": stdout,
            "stderr": stderr,
            "exit_code": exit_code,
            "duration_seconds": duration,
            "record_id": record_id,
        }

    @staticmethod
    def _child_limits() -> None:
        if hasattr(resource, "RLIMIT_NPROC"):
            resource.setrlimit(resource.RLIMIT_NPROC, (20, 20))
        if hasattr(resource, "RLIMIT_FSIZE"):
            resource.setrlimit(resource.RLIMIT_FSIZE, (100 * 1024 * 1024,
                                                       100 * 1024 * 1024))
