from pathlib import Path
import os


def create_private_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        os.chmod(path, 0o700)


def set_private_file(path: Path) -> None:
    if os.name == "posix":
        os.chmod(path, 0o600)
