from dataclasses import asdict, dataclass, field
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
    model_context_size: int = 2048
    model_threads: int = 1
    model_gpu_layers: int = 0
    model_generation_limit: int = 256
    model_timeout_seconds: int = 120
    execution_timeout_seconds: int = 30
    vault_lock_timeout_seconds: int = 600
    log_level: str = "INFO"
    model_storage_dir: Path = field(
        default_factory=lambda: Path.home() / "fylgja" / "models"
    )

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


def default_model_storage_dir() -> Path:
    return Path.home() / "fylgja" / "models"


def load_config(data_dir: Path | None = None) -> AppConfig:
    root = data_dir or default_data_dir()
    root.mkdir(parents=True, exist_ok=True)
    config_path = root / "config.json"
    values: dict = {}
    if config_path.exists():
        values = json.loads(config_path.read_text(encoding="utf-8"))
        if not isinstance(values, dict):
            raise ValueError("Application configuration must contain a JSON object")
    default_models_dir = (
        root / "models" if data_dir is not None else default_model_storage_dir()
    )
    model_storage_dir = Path(
        values.get("model_storage_dir", default_models_dir)
    ).expanduser()
    if not model_storage_dir.is_absolute():
        raise ValueError("model_storage_dir must be an absolute path")
    runtime_values = {
        "model_context_size": int(values.get("model_context_size", 2048)),
        "model_threads": int(values.get("model_threads", 1)),
        "model_gpu_layers": int(values.get("model_gpu_layers", 0)),
        "model_generation_limit": int(values.get("model_generation_limit", 256)),
        "model_timeout_seconds": int(values.get("model_timeout_seconds", 120)),
    }
    if (
        runtime_values["model_context_size"] < 128
        or runtime_values["model_threads"] < 1
        or runtime_values["model_gpu_layers"] < 0
        or runtime_values["model_generation_limit"] < 1
        or runtime_values["model_timeout_seconds"] < 1
    ):
        raise ValueError("One or more local model runtime settings are out of range")

    result = AppConfig(
        data_dir=Path(values.get("data_dir", root)),
        vault_dir=Path(values.get("vault_dir", root / "vault")),
        workspace_dir=Path(values.get("workspace_dir", root / "development")),
        database_path=Path(values.get("database_path", root / "fylgja.db")),
        model_storage_dir=model_storage_dir,
        active_model_id=values.get("active_model_id"),
        llama_executable=values.get("llama_executable"),
        **runtime_values,
        execution_timeout_seconds=int(values.get("execution_timeout_seconds", 30)),
        vault_lock_timeout_seconds=int(values.get("vault_lock_timeout_seconds", 600)),
        log_level=str(values.get("log_level", "INFO")),
    )
    save_config(result)
    return result


def save_config(config: AppConfig) -> None:
    config.data_dir.mkdir(parents=True, exist_ok=True)
    config_path = config.data_dir / "config.json"
    try:
        values = json.loads(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        values = {}
    if not isinstance(values, dict):
        raise ValueError("Application configuration must contain a JSON object")
    values.update(config.to_dict())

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
