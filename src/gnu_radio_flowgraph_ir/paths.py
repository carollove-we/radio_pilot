"""Project-relative business paths; absolute paths exist at I/O boundaries."""

import os
from pathlib import Path


def project_root() -> Path:
    return Path(os.environ.get("GRA_ROOT", Path(__file__).resolve().parents[2])).resolve()


def absolute_path(value: str | Path, *, root: Path | None = None) -> Path:
    path = Path(value).expanduser()
    if ".." in path.parts:
        raise ValueError("business paths must not contain '..'")
    return path if path.is_absolute() else (root or project_root()) / path


def relative_path(value: str | Path) -> str:
    """External/legacy files keep their explicit location; never rewrite history."""
    path = absolute_path(value)
    return str(path.relative_to(project_root())) if path.is_relative_to(project_root()) else str(path)


def capture_path(value: str) -> Path:
    """Accept a relative capture name, plus old /tmp logical names for saved plans."""
    path = Path(value)
    if path.is_absolute() and Path("/tmp") in path.parents:
        path = path.relative_to("/tmp")
    if path.is_absolute() or ".." in path.parts or path == Path('.'):
        raise ValueError("simulation capture must be a relative file path")
    return path
