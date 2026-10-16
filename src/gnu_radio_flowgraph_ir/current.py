"""Task-local current-IR identity and serialization of state transitions.

Historical artifacts are evidence, not authorization to operate on a task's
current design.  The active pointer is advanced only by the IR recorder CLI.
"""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from gnu_radio_validation import depend, read_json

ACTIVE_IR_VERSION = "active-ir/v1"
CURRENT_POINTERS = (
    "dsp-review.json", "reviewer-clearance.json", "dsp-core.json",
    "dsp-core-review.json", "dsp-experiment.json",
    "dsp-experiment-review.json", "dsp-analysis.json",
    "hardware-preflight.json", "hardware-approval.json",
)


def _read_object(path: Path) -> dict[str, Any]:
    value = read_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"expected JSON object: {path}")
    return value


def write_pointer(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=".current-ir-", delete=False) as stream:
        staged = Path(stream.name)
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


@contextmanager
def task_state_lock(state_dir: Path) -> Iterator[None]:
    """Serialize CLI state transitions, including long-running execute stages."""
    state_dir.mkdir(parents=True, exist_ok=True)
    with (state_dir / ".task-state.lock").open("a+b") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


def read_active_ir(state_dir: Path) -> dict[str, Any] | None:
    """Return the active generation, validating the current IR pointer if present.

    Older diagnostic fixtures have no active generation; they remain readable,
    while newly recorded tasks always receive an active-ir.json pointer.
    """
    state_dir = Path(state_dir)
    active_path = state_dir / "active-ir.json"
    depend(active_path)
    current_path = state_dir / "flowgraph-ir.json"
    if not active_path.is_file():
        return None
    if active_path.is_symlink() or current_path.is_symlink():
        raise ValueError("active IR pointers must not be symlinks")
    active = _read_object(active_path)
    if (active.get("schema_version") != ACTIVE_IR_VERSION or
        not isinstance(active.get("flowgraph_ir_id"), str) or
        not isinstance(active.get("epoch"), int) or isinstance(active.get("epoch"), bool) or
        active["epoch"] < 1):
        raise ValueError("active IR pointer is invalid")
    if not current_path.is_file():
        raise ValueError("active IR has no current flowgraph pointer")
    current = _read_object(current_path)
    artifact = current.get("artifact")
    if not isinstance(artifact, dict) or artifact.get("ir_id") != active["flowgraph_ir_id"]:
        raise ValueError("active IR and current flowgraph pointer disagree")
    from .recorder import FlowgraphIrRecorder
    if FlowgraphIrRecorder.content_id(current, "flowgraph-ir") != active["flowgraph_ir_id"]:
        raise ValueError("active IR current flowgraph content differs from its ID")
    return active


def require_current_ir(state_dir: Path, ir_id: str) -> dict[str, Any] | None:
    """Reject a clearance/experiment whose IR is no longer task-current."""
    active = read_active_ir(state_dir)
    if active is not None:
        if active["flowgraph_ir_id"] != ir_id:
            raise ValueError("approved IR is stale: task has a different active IR")
        return active
    # Compatibility for pre-generation diagnostic fixtures.  A present pointer
    # is still authoritative even if it predates active-ir.json.
    current_path = Path(state_dir) / "flowgraph-ir.json"
    if current_path.is_file():
        current = _read_object(current_path)
        artifact = current.get("artifact")
        if not isinstance(artifact, dict) or artifact.get("ir_id") != ir_id:
            raise ValueError("approved IR is stale: current flowgraph differs")
    return None


def advance_active_ir(state_dir: Path, ir_id: str, *, changed: bool,
                      previous: dict[str, Any] | None) -> dict[str, Any]:
    """Advance generation and invalidate mutable downstream pointers on change.

    Caller must hold task_state_lock and atomically publish flowgraph-ir.json
    before calling this function. Historical review/experiment evidence remains.
    """
    state_dir = Path(state_dir)
    if previous is not None and not changed:
        if previous["flowgraph_ir_id"] != ir_id:
            raise ValueError("unchanged IR identity conflicts with active generation")
        return previous
    epoch = (previous["epoch"] + 1) if previous is not None and changed else 1
    active = {"schema_version": ACTIVE_IR_VERSION,
              "flowgraph_ir_id": ir_id, "epoch": epoch}
    write_pointer(state_dir / "active-ir.json", active)
    if changed:
        for name in CURRENT_POINTERS:
            (state_dir / name).unlink(missing_ok=True)
    return active
