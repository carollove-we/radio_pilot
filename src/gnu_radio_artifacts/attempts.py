"""Immutable execution attempts with a small current-report pointer.

Legacy stages without attempt_id remain readable. A failed attempt is never
removed or overwritten when an operator explicitly retries the same design.
"""

from contextlib import contextmanager

import re
import uuid
import os
from datetime import datetime, timezone
from pathlib import Path

from . import read_object
from .storage import write_immutable, write_pointer


def new_attempt(stage: Path) -> tuple[str, Path]:
    identity = "attempt-" + uuid.uuid4().hex
    directory = stage / "attempts" / identity
    directory.parent.mkdir(parents=True, exist_ok=True)
    write_pointer(
        directory.parent / f"{identity}.lifecycle.json",
        {
            "attempt_id": identity,
            "status": "started",
            "pid": os.getpid(),
            "started_at": datetime.now(timezone.utc).isoformat(),
            "process_start": Path(f"/proc/{os.getpid()}/stat")
            .read_text()
            .rsplit(")", 1)[1]
            .split()[19],
        },
    )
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
    marker = stage / "attempts" / f"{report['attempt_id']}.lifecycle.json"
    if marker.exists():
        value = read_object(marker)
        write_pointer(
            marker, {**value, "status": "finished", "report_id": report["report_id"]}
        )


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


def attempt_status(marker: Path) -> dict:
    value = read_object(marker)
    if value.get("status") != "started":
        return value
    if (marker.parent / value["attempt_id"] / "report.json").is_file():
        return {
            **value,
            "status": "recorded_unpublished",
            "reason": "Immutable report exists, current publication incomplete",
        }
    try:
        alive = (
            Path(f"/proc/{value['pid']}/stat").read_text().rsplit(")", 1)[1].split()[19]
            == value["process_start"]
        )
    except (OSError, KeyError, IndexError):
        alive = False
    # An unfinished process never establishes execution success.
    return {
        **value,
        "status": "running" if alive else "interrupted",
        "reason": "Attempt has no published final report",
    }


def process_result(command, *args, **kwargs):
    """Normalize launch failures for existing report publishers at every entry."""
    import subprocess

    try:
        return command(*args, **kwargs)
    except (OSError, subprocess.SubprocessError) as error:
        return {
            "exit_code": None,
            "timed_out": False,
            "stdout": "",
            "stderr": f"{type(error).__name__}: {error}",
            "log_truncated": False,
            "failure_kind": "startup_failed",
        }


@contextmanager
def execution_lease(state):
    """Cross-process nonblocking ownership for actual execution and recovery."""
    import fcntl

    state = Path(state)
    state.mkdir(parents=True, exist_ok=True)
    with (state / ".execution.lock").open("a+b") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


def execution_exclusive(function):
    from functools import wraps

    @wraps(function)
    def call(owner, *args, **kwargs):
        state = getattr(owner, "state", None) or owner.state_dir
        with execution_lease(state):
            return function(owner, *args, **kwargs)

    return call


@contextmanager
def attempt_workspace(destination, *, prefix):
    """Retain diagnostics if an attempt fails before its report is published."""
    import tempfile

    marker = destination.parent / f"{destination.name}.lifecycle.json"
    try:
        with tempfile.TemporaryDirectory(
            prefix=prefix, dir=destination.parent
        ) as directory:
            yield Path(directory)
    except BaseException as error:
        value = read_object(marker)
        write_pointer(
            marker,
            {
                **value,
                "status": "failed" if isinstance(error, Exception) else "cancelled",
                "reason": f"{type(error).__name__}: {error}",
                "finished_at": datetime.now(timezone.utc).isoformat(),
            },
        )
        raise


def mark_cancelled_attempts(state, owned_processes):
    """A supervisor may mark only attempts owned by its captured descendants."""
    for marker in Path(state).glob("**/attempts/attempt-*.lifecycle.json"):
        if marker.is_symlink():
            continue
        value = read_object(marker)
        owner = owned_processes.get(value.get("pid"))
        if (
            value.get("status") == "started"
            and owner
            and str(owner[1]) == value.get("process_start")
        ):
            write_pointer(
                marker,
                {
                    **value,
                    "status": "cancelled",
                    "reason": "OpenCode cancelled the owning tool process",
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                },
            )
