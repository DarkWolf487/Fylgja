from dataclasses import dataclass
from typing import Any


@dataclass
class OperationResult:
    ok: bool
    value: Any = None
    error: str | None = None
