"""Task-local current-IR identity and serialization of state transitions.

Historical artifacts are evidence, not authorization to operate on a task's
current design.  The active pointer is advanced only by the IR recorder CLI.
"""

from __future__ import annotations

import fcntl
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

# Public re-exports retained for existing callers.
from gnu_radio_artifacts.storage import write_immutable, write_pointer  # noqa: F401
from gnu_radio_validation import depend, read_json

ACTIVE_IR_VERSION = "active-ir/v1"
# Only current pointers are invalidated; immutable history is never removed.
DEPENDENTS = {
    "task": ("original_review", "clearance"),
    "original_review": ("clearance",),
    "clearance": ("core",),
    "core": ("core_review", "experiment"),
    "core_review": ("experiment",),
    "experiment": ("experiment_review",),
    "experiment_review": ("analysis",),
    "analysis": ("hardware_preflight",),
    "hardware_preflight": ("hardware_approval",),
}
POINTERS = {
    "original_review": "dsp-review.json", "clearance": "reviewer-clearance.json",
    "core": "dsp-core.json", "core_review": "dsp-core-review.json",
    "experiment": "dsp-experiment.json", "experiment_review": "dsp-experiment-review.json",
    "analysis": "dsp-analysis.json", "hardware_preflight": "hardware-preflight.json",
    "hardware_approval": "hardware-approval.json",
}
CURRENT_POINTERS = tuple(POINTERS.values())


def invalidate_after(state_dir: Path, changed: str) -> None:
    """Caller holds the task lock. Traverse the one authoritative dependency map."""
    pending = list(DEPENDENTS.get(changed, ()))
    seen = set()
    while pending:
        key = pending.pop()
        if key in seen:
            continue
        seen.add(key)
        (state_dir / POINTERS[key]).unlink(missing_ok=True)
        pending.extend(DEPENDENTS.get(key, ()))



def _read_object(path: Path) -> dict[str, Any]:
    value = read_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"expected JSON object: {path}")
    return value


@contextmanager
def task_state_lock(state_dir: Path, *, blocking: bool = True) -> Iterator[None]:
    """Serialize CLI state transitions, including long-running execute stages."""
    state_dir.mkdir(parents=True, exist_ok=True)
    with (state_dir / ".task-state.lock").open("a+b") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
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
        invalidate_after(state_dir, "task")
    return active
