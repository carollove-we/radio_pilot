from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .context import ReviewContextBuilder
from .recorder import DspReviewRecorder


DEFAULT_CANDIDATE = Path(".cache/gnu-radio-agent/candidate-ir.json")
DEFAULT_INDEX = Path(".cache/gnu-radio-blocks/index.json")
DEFAULT_ENVIRONMENT = Path(".cache/gnu-radio-environment/snapshot.json")
DEFAULT_OUTPUT = Path(".cache/gnu-radio-agent/dsp-review.json")


def _add_evidence_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--candidate", type=Path, default=DEFAULT_CANDIDATE)
    parser.add_argument("--index", type=Path, default=DEFAULT_INDEX)
    parser.add_argument("--environment", type=Path, default=DEFAULT_ENVIRONMENT)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gra-review",
        description="Build DSP review context or record an advisory review",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    context = commands.add_parser("context", help="return immutable evidence for the reviewer")
    _add_evidence_arguments(context)

    submit = commands.add_parser("submit", help="record a provenance-bound advisory review")
    _add_evidence_arguments(submit)
    submit.add_argument("--document", required=True, help="dsp-review/v1 JSON object")
    submit.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    return parser


def _read(path: Path) -> dict[str, Any]:
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return document


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        candidate = _read(args.candidate)
        index = _read(args.index)
        environment = _read(args.environment)
        if args.command == "context":
            result = ReviewContextBuilder().build(candidate, index, environment)
        else:
            document = json.loads(args.document)
            result = DspReviewRecorder().record(document, candidate, index, environment)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(
                json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            result = {**result, "output": str(args.output)}
        json.dump(result, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
        sys.stdout.write("\n")
        return 0
    except (OSError, ValueError, json.JSONDecodeError) as error:
        json.dump({"error": type(error).__name__, "message": str(error)}, sys.stderr, ensure_ascii=False)
        sys.stderr.write("\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
