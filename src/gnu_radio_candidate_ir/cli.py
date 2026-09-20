from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .recorder import CandidateIrRecorder


DEFAULT_INDEX = Path(".cache/gnu-radio-blocks/index.json")
DEFAULT_ENVIRONMENT = Path(".cache/gnu-radio-environment/snapshot.json")
DEFAULT_OUTPUT = Path(".cache/gnu-radio-agent/candidate-ir.json")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gra-candidate-ir",
        description="Record a candidate IR with block and environment provenance",
    )
    parser.add_argument("--document", required=True, help="candidate IR JSON object")
    parser.add_argument("--index", type=Path, default=DEFAULT_INDEX)
    parser.add_argument("--environment", type=Path, default=DEFAULT_ENVIRONMENT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        document = json.loads(args.document)
        index = json.loads(args.index.read_text(encoding="utf-8"))
        environment = json.loads(args.environment.read_text(encoding="utf-8"))
        artifact = CandidateIrRecorder().record(document, index, environment)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(artifact, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        json.dump({**artifact, "output": str(args.output)}, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
        sys.stdout.write("\n")
        return 0
    except (OSError, ValueError, json.JSONDecodeError) as error:
        json.dump({"error": type(error).__name__, "message": str(error)}, sys.stderr, ensure_ascii=False)
        sys.stderr.write("\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
