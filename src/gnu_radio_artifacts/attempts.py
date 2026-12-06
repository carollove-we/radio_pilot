"""Execution attempts retained until their current design is replaced."""

from contextlib import contextmanager

import re
import uuid
import os
from datetime import datetime, timezone
from pathlib import Path

from . import read_object
from .storage import write_pointer


class ExecutionCancelled(Exception):
    """Raised when an execution attempt is cancelled or interrupted before completion."""

    def __init__(
        self,
        message: str,
        *,
        failure_kind: str = "cancelled",
        details: dict | None = None,
    ):
        super().__init__(message)
        self.failure_kind = (
            failure_kind if failure_kind in {"cancelled", "interrupted"} else "cancelled"
        )
        if details:
            self.details = dict(details)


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
    write_pointer(stage / "report.json", report)
    marker = stage / "attempts" / f"{report['attempt_id']}.lifecycle.json"
    if marker.exists():
        value = read_object(marker)
        write_pointer(
            marker, {**value, "status": "finished", "report_id": report["report_id"]}
        )


def clear_report(stage: Path) -> None:
    """Forget current authorization; keep this design's attempts for retries."""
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
def attempt_workspace(destination, *, prefix, state=None):
    """Retain diagnostics if an attempt fails before its report is published."""
    import tempfile
    import shutil
    import traceback

    marker = destination.parent / f"{destination.name}.lifecycle.json"
    directory = Path(tempfile.mkdtemp(prefix=prefix, dir=destination.parent))
    failed = False
    try:
        yield directory
    except BaseException as error:
        failed = True
        # Persist before unwinding. This directory is diagnostic evidence only;
        # no success/current report is published and it cannot authorize execution.
        preserved = destination
        persistence_error = None
        if directory.exists():
            try:
                os.replace(directory, destination)
            except OSError as failure:
                # Never delete diagnostic data if promotion itself fails.
                preserved = directory
                persistence_error = f"{type(failure).__name__}: {failure}"
        trace = preserved / ("traceback-" + uuid.uuid4().hex + ".log")
        trace.write_text(traceback.format_exc(), encoding="utf-8")
        value = read_object(marker)
        detail = {
            "attempt_id": destination.name,
            "diagnostic_directory": str(preserved),
            "traceback_path": str(trace),
            "logs": [
                str(p)
                for p in preserved.rglob("*.log")
                if p.is_file() and not p.is_symlink()
            ],
        }
        if persistence_error:
            detail["workspace_promotion_error"] = persistence_error
        existing_details = getattr(error, "details", {})
        status = (
            error.failure_kind
            if isinstance(error, ExecutionCancelled)
            else ("failed" if isinstance(error, Exception) else "cancelled")
        )
        diagnostic = {
            "status": status,
            "error": type(error).__name__,
            "message": str(error),
            **existing_details,
            **detail,
            "traceback": trace.read_text()[-16000:],
            "log_excerpts": {},
        }
        for path in detail["logs"]:
            with open(path, "rb") as stream:
                stream.seek(0, 2)
                stream.seek(max(0, stream.tell() - 8000))
                diagnostic["log_excerpts"][str(Path(path).relative_to(preserved))] = (
                    stream.read().decode("utf-8", "replace")
                )
        if state is not None:
            from gnu_radio_review.reads import save_item

            artifact = save_item(Path(state), diagnostic)
            detail.update(
                {
                    "failure_artifact_id": artifact,
                    "read_with": {
                        "task_id": Path(state).name,
                        "artifact_id": artifact,
                    },
                }
            )
        detail["diagnostic_excerpt"] = diagnostic["traceback"][-4000:]
        write_pointer(
            marker,
            {
                **value,
                "status": status,
                "reason": f"{type(error).__name__}: {error}",
                "finished_at": datetime.now(timezone.utc).isoformat(),
                **existing_details,
                **detail,
            },
        )
        error.details = {**existing_details, **detail}
        raise
    finally:
        if not failed and directory.exists():
            shutil.rmtree(directory)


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
