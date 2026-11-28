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
# Invalidation removes pointers. Design/experiment replacement also prunes superseded artifacts.
DEPENDENTS = {
    "task": ("original_review", "clearance"),
    "original_review": ("clearance",),
    "clearance": ("hardware_preflight",),
    "experiment": ("experiment_review",),
    "experiment_review": ("analysis",),
    "analysis": ("hardware_preflight",),
    "hardware_preflight": ("hardware_approval",),
}
POINTERS = {
    "original_review": "dsp-review.json", "clearance": "reviewer-clearance.json",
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
    sources_path = state_dir / "review-evidence" / "sources.json"
    if sources_path.is_file():
        try:
            bound = _read_object(sources_path)
            scopes_to_clear = (
                ("original", "experiment")
                if changed == "task"
                else ("experiment",)
                if changed in {"original_review", "clearance", "experiment"}
                else ()
            )
            if any(bound.pop(s, None) is not None for s in scopes_to_clear):
                write_pointer(sources_path, bound)
        except (OSError, ValueError):
            pass



def _read_object(path: Path) -> dict[str, Any]:
    value = read_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"expected JSON object: {path}")
    return value


def task_binding(state_dir: Path) -> dict[str, Any] | None:
    """Persistent identity for a design; never reconstructed from content hashes."""
    path = Path(state_dir) / "task-epoch.json"
    depend(path)
    if not path.exists():
        if (Path(state_dir) / "design.json").exists():
            raise ValueError("design task epoch is missing")
        return None
    if path.is_symlink():
        raise ValueError("task epoch must not be a symlink")
    value = _read_object(path)
    if (value.get("task_id") != Path(state_dir).name or
            not isinstance(value.get("session_id"), str) or not value["session_id"] or
            type(value.get("epoch")) is not int or value["epoch"] < 0):
        raise ValueError("invalid task epoch identity")
    owner = _read_object(Path(state_dir) / "design.json")["conversation_id"]
    conversation = _read_object(Path(state_dir).parent / owner / "conversation.json")
    if conversation["source_session_id"] != value["session_id"]:
        raise ValueError("task epoch belongs to another session")
    return value


def require_task_epoch(state_dir: Path, expected_epoch: int | None) -> None:
    binding = task_binding(state_dir)
    if binding is not None and (type(expected_epoch) is not int or expected_epoch != binding["epoch"]):
        raise ValueError("stale expected_epoch; reload the current task context")


def advance_task_epoch(state_dir: Path) -> dict[str, Any]:
    """Caller holds task_state_lock. Only effective requirements/IR edits advance."""
    binding = task_binding(state_dir)
    if binding is None:
        raise ValueError("task epoch requires an independent design")
    binding = {**binding, "epoch": binding["epoch"] + 1}
    write_pointer(Path(state_dir) / "task-epoch.json", binding)
    return binding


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
    binding = task_binding(state_dir)
    if binding is not None and (active.get("task_binding") != binding or active["epoch"] != binding["epoch"]):
        raise ValueError("active IR task epoch is stale")
    return active


def revision_basis(state_dir: Path) -> dict[str, Any]:
    """Current edit provenance; reviewing a graph is not a prerequisite to edit it."""
    path = state_dir / "flowgraph-ir.json"
    if not path.exists():
        return {"mode": "initial", "parent_flowgraph_ir_id": None, "source_review_id": None}
    graph = _read_object(path)
    from .recorder import FlowgraphIrRecorder
    identity = graph["artifact"]["ir_id"]
    if FlowgraphIrRecorder.content_id(graph, "flowgraph-ir") != identity:
        raise ValueError("revision parent content differs from its ID")
    basis = {"mode": "edit", "parent_flowgraph_ir_id": identity, "source_review_id": None}
    review_path = state_dir / "dsp-review.json"
    if review_path.exists():
        review = _read_object(review_path)
        review_id = review.get("artifact", {}).get("review_id")
        if (review.get("flowgraph_ir_id") == identity
                and review_id == FlowgraphIrRecorder.content_id(review, "dsp-review")
                and review.get("task_binding") == task_binding(state_dir)):
            basis["source_review_id"] = review_id
    return basis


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
    binding = advance_task_epoch(state_dir) if task_binding(state_dir) is not None else None
    epoch = binding["epoch"] if binding else ((previous["epoch"] + 1) if previous is not None and changed else 1)
    active = {"schema_version": ACTIVE_IR_VERSION,
              "flowgraph_ir_id": ir_id, "epoch": epoch}
    if binding:
        active["task_binding"] = binding
    write_pointer(state_dir / "active-ir.json", active)
    if changed:
        invalidate_after(state_dir, "task")
    return active
