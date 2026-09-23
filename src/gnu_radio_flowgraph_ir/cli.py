from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .recorder import FlowgraphIrRecorder


DEFAULT_INDEX = Path(".cache/gnu-radio-blocks/index.json")
DEFAULT_ENVIRONMENT = Path(".cache/gnu-radio-environment/snapshot.json")
DEFAULT_STATE_DIR = Path(".cache/gnu-radio-agent")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gra-flowgraph-ir",
        description="Record a formal flowgraph IR with catalog-backed reference checks",
    )
    parser.add_argument("--document", required=True, help="flowgraph-ir/v1 JSON object")
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=DEFAULT_STATE_DIR,
        help="task-scoped directory containing current and historical agent artifacts",
    )
    parser.add_argument("--index", type=Path, default=DEFAULT_INDEX)
    parser.add_argument("--environment", type=Path, default=DEFAULT_ENVIRONMENT)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--review", type=Path)
    parser.add_argument("--history-dir", type=Path)
    return parser


def _read_object(path: Path) -> dict:
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return document


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        output = args.output or args.state_dir / "flowgraph-ir.json"
        review_path = args.review or args.state_dir / "dsp-review.json"
        history_dir = args.history_dir or args.state_dir / "flowgraphs"
        document = json.loads(args.document)
        index = _read_object(args.index)
        environment = _read_object(args.environment)
        lineage = document.get("lineage")
        current_flowgraph = _read_object(output) if output.exists() else None
        if (
            current_flowgraph is not None
            and lineage is None
            and FlowgraphIrRecorder.content_id(document, "flowgraph-ir")
            != current_flowgraph.get("artifact", {}).get("ir_id")
        ):
            raise ValueError(
                "replacing the current flowgraph requires lineage to its parent and review"
            )
        parent_flowgraph = current_flowgraph if lineage is not None else None
        source_review = _read_object(review_path) if lineage is not None else None
        artifact = FlowgraphIrRecorder().record(
            document,
            index,
            environment,
            parent_flowgraph=parent_flowgraph,
            source_review=source_review,
        )
        history_dir.mkdir(parents=True, exist_ok=True)
        if current_flowgraph is not None:
            current_artifact = current_flowgraph.get("artifact")
            current_id = current_artifact.get("ir_id") if isinstance(current_artifact, dict) else None
            if not isinstance(current_id, str) or not current_id:
                raise ValueError("current flowgraph artifact.ir_id is missing")
            current_history = history_dir / f"{current_id}.json"
            if not current_history.exists():
                current_history.write_text(
                    json.dumps(current_flowgraph, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
        versioned_output = history_dir / f"{artifact['artifact']['ir_id']}.json"
        serialized = json.dumps(artifact, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        versioned_output.write_text(serialized, encoding="utf-8")
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(serialized, encoding="utf-8")
        json.dump(
            {
                **artifact,
                "state_dir": str(args.state_dir),
                "output": str(output),
                "versioned_output": str(versioned_output),
            },
            sys.stdout,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        sys.stdout.write("\n")
        return 0
    except (OSError, ValueError, json.JSONDecodeError) as error:
        json.dump({"error": type(error).__name__, "message": str(error)}, sys.stderr, ensure_ascii=False)
        sys.stderr.write("\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
