from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .workflow import DspExperimentWorkflow


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gra-dsp-experiment")
    parser.add_argument("action", choices=("submit", "context", "review", "generate",
                                           "compile", "compile-get", "run", "run-get",
                                           "finalize", "report", "analysis-get"))
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--index", type=Path, default=Path(".cache/gnu-radio-blocks/index.json"))
    parser.add_argument("--environment", type=Path, default=Path(".cache/gnu-radio-environment/snapshot.json"))
    parser.add_argument("--timeout", type=int, default=30)
    parser.add_argument("--document")
    args = parser.parse_args(argv)
    try:
        workflow = DspExperimentWorkflow(args.state_dir, args.task_id, args.index,
                                         args.environment, args.timeout)
        if args.action in {"submit", "review", "report"}:
            if not args.document:
                raise ValueError("--document is required for submit/review/report")
            document = json.loads(args.document)
            if not isinstance(document, dict):
                raise ValueError("document must be a JSON object")
            result = {"submit": workflow.submit, "review": workflow.review,
                      "report": workflow.report}[args.action](document)
        else:
            result = {
                "context": workflow.context, "generate": workflow.generate,
                "compile": workflow.compile, "compile-get": workflow.compile_get,
                "run": workflow.run, "run-get": workflow.run_get,
                "finalize": workflow.finalize,
                "analysis-get": workflow.analysis_get,
            }[args.action]()
        json.dump(result, sys.stdout, indent=2, sort_keys=True, ensure_ascii=False)
        sys.stdout.write("\n")
        return 0
    except (OSError, ValueError, RuntimeError, KeyError, ImportError,
            TypeError, json.JSONDecodeError) as error:
        json.dump({"error": type(error).__name__, "message": str(error)}, sys.stderr,
                  ensure_ascii=False)
        sys.stderr.write("\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
