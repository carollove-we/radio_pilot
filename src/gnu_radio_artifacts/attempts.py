"""Immutable execution attempts with a small current-report pointer.

Legacy stages without attempt_id remain readable. A failed attempt is never
removed or overwritten when an operator explicitly retries the same design.
"""

import re
import uuid
from pathlib import Path

from . import read_object
from .storage import write_immutable, write_pointer


def new_attempt(stage: Path) -> tuple[str, Path]:
    identity = "attempt-" + uuid.uuid4().hex
    directory = stage / "attempts" / identity
    directory.parent.mkdir(parents=True, exist_ok=True)
    return identity, directory


def attempt_directory(stage: Path, report: dict) -> Path:
    identity = report.get("attempt_id")
    if identity is None:
        return stage
    if not isinstance(identity, str) or not re.fullmatch(
        r"attempt-[0-9a-f]{32}", identity
    ):
        raise ValueError("invalid execution attempt ID")
    directory = stage / "attempts" / identity
    if directory.is_symlink() or directory.parent.is_symlink():
        raise ValueError("execution attempt may not be a symlink")
    if read_object(directory / "report.json") != report:
        raise ValueError("current report differs from immutable attempt")
    return directory


def publish_attempt(stage: Path, report: dict) -> None:
    attempt_directory(stage, report)
    archive_legacy_report(stage)
    write_pointer(stage / "report.json", report)


def archive_legacy_report(stage: Path) -> None:
    path = stage / "report.json"
    if path.is_file():
        report = read_object(path)
        if "attempt_id" not in report:
            from . import content_id

            write_immutable(
                stage / "legacy-reports" / f"{content_id('report', report)}.json",
                report,
            )


def clear_report(stage: Path) -> None:
    """Forget current authorization while retaining every attempt's evidence."""
    archive_legacy_report(stage)
    (stage / "report.json").unlink(missing_ok=True)
