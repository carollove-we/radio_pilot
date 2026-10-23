"""Atomic publication of mutable pointers and immutable content."""

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from gnu_radio_validation import read_json


def write_pointer(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=".current-ir-", delete=False
    ) as stream:
        staged = Path(stream.name)
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def write_immutable(path: Path, value: dict[str, Any]) -> None:
    """Publish content once, rejecting a different value at the same identity."""
    if path.exists():
        if read_json(path) != value:
            raise ValueError(f"refusing to overwrite a different artifact: {path}")
        return
    write_pointer(path, value)
