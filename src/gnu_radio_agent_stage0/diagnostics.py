from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True, order=True)
class Diagnostic:
    code: str
    message: str
    source: str
    path: str = "$"

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)
