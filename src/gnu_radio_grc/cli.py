from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from gnu_radio_environment.snapshots import load_snapshot
from gnu_radio_review import ReviewerClearanceResolver

from .emitter import GrcEmitter


DEFAULT_INDEX = Path(".cache/gnu-radio-blocks/index.json")
DEFAULT_ENVIRONMENT = Path(".cache/gnu-radio-environment/snapshot.json")


def _read(path: Path) -> dict[str, Any]:
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return document


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="gra-grc", description="Generate .grc from an exact Reviewer-clearance IR"
    )
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--clearance", type=Path)
    parser.add_argument("--index", type=Path, default=DEFAULT_INDEX)
    parser.add_argument("--environment", type=Path, default=DEFAULT_ENVIRONMENT)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        state_dir = args.state_dir
        GrcEmitter._graph_id(args.task_id)
        if state_dir.name != args.task_id:
            raise ValueError("state directory name does not match conversation task ID")
        clearance = _read(args.clearance or state_dir / "reviewer-clearance.json")
        flowgraph_ir = ReviewerClearanceResolver().resolve_from_history(
            clearance,
            state_dir / "flowgraphs",
            state_dir / "reviews",
            _read(args.index),
            load_snapshot(args.environment, clearance.get("provenance", {}).get("environment_snapshot_id")),
        )
        output = args.output or (
            state_dir / "generated" / flowgraph_ir["artifact"]["ir_id"] / f"{args.task_id}.grc"
        )
        result = GrcEmitter.for_delivery(flowgraph_ir, output).emit(flowgraph_ir, args.task_id, output)
        result["clearance_id"] = clearance["artifact"]["clearance_id"]
        json.dump(result, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
        sys.stdout.write("\n")
        return 0
    except (OSError, ValueError, RuntimeError, KeyError, ImportError) as error:
        json.dump(
            {"error": type(error).__name__, "message": str(error)},
            sys.stderr,
            ensure_ascii=False,
        )
        sys.stderr.write("\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
