from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import tempfile


@dataclass
class AppConfig:
    data_dir: Path
    vault_dir: Path
    workspace_dir: Path
    database_path: Path
    active_model_id: str | None = None
    llama_executable: str | None = None
    execution_timeout_seconds: int = 30
    vault_lock_timeout_seconds: int = 600
    log_level: str = "INFO"

    def to_dict(self) -> dict:
        value = asdict(self)
        for key, item in value.items():
            if isinstance(item, Path):
                value[key] = str(item)
        return value


def default_data_dir() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    elif sys_platform_is_macos():
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return base / "Fylgja"


def sys_platform_is_macos() -> bool:
    return __import__("sys").platform == "darwin"


def load_config(data_dir: Path | None = None) -> AppConfig:
    root = data_dir or default_data_dir()
    root.mkdir(parents=True, exist_ok=True)
    config_path = root / "config.json"
    values: dict = {}
    if config_path.exists():
        values = json.loads(config_path.read_text(encoding="utf-8"))

    result = AppConfig(
        data_dir=Path(values.get("data_dir", root)),
        vault_dir=Path(values.get("vault_dir", root / "vault")),
        workspace_dir=Path(values.get("workspace_dir", root / "development")),
        database_path=Path(values.get("database_path", root / "fylgja.db")),
        active_model_id=values.get("active_model_id"),
        llama_executable=values.get("llama_executable"),
        execution_timeout_seconds=int(values.get("execution_timeout_seconds", 30)),
        vault_lock_timeout_seconds=int(values.get("vault_lock_timeout_seconds", 600)),
        log_level=str(values.get("log_level", "INFO")),
    )
    save_config(result)
    return result


def save_config(config: AppConfig) -> None:
    config.data_dir.mkdir(parents=True, exist_ok=True)
    config_path = config.data_dir / "config.json"
    config_path.write_text(json.dumps(config.to_dict(), indent=2), encoding="utf-8")


def clear_model_settings(config: AppConfig) -> None:
    config.data_dir.mkdir(parents=True, exist_ok=True)
    config_path = config.data_dir / "config.json"
    try:
        values = json.loads(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        values = config.to_dict()
    if not isinstance(values, dict):
        raise ValueError("Application configuration must contain a JSON object")
    values["active_model_id"] = None
    values["llama_executable"] = None

    mode = 0o600
    try:
        mode = config_path.stat().st_mode & 0o777
    except FileNotFoundError:
        pass

    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".config-",
        suffix=".tmp",
        dir=config.data_dir,
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(values, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary_name, mode)
        os.replace(temporary_name, config_path)
    finally:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass

    config.active_model_id = None
    config.llama_executable = None
