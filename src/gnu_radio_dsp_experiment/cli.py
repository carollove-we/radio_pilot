from __future__ import annotations

import argparse
import json
import sys
from contextlib import nullcontext
from pathlib import Path

from gnu_radio_artifacts import read_document
from gnu_radio_artifacts.attempts import ExecutionCancelled, execution_lease
from gnu_radio_flowgraph_ir.current import require_task_epoch, task_state_lock
from gnu_radio_review.reader import require_approval

from .workflow import DspExperimentWorkflow


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gra-dsp-experiment")
    parser.add_argument("action", choices=("submit", "context", "review", "generate",
                                           "compile", "compile-get", "run", "run-get",
                                           "finalize", "execute", "report", "analysis-get"))
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--index", type=Path, default=Path(".cache/gnu-radio-blocks/index.json"))
    parser.add_argument("--environment", type=Path, default=Path(".cache/gnu-radio-environment/snapshot.json"))
    parser.add_argument("--timeout", type=int, default=30)
    parser.add_argument("--retry", action="store_true", help="Explicitly retry a failed execution attempt")
    parser.add_argument("--document", help="JSON object or - for stdin")
    parser.add_argument("--expected-epoch", type=int)
    parser.add_argument("--expected-current-experiment-id")
    parser.add_argument("--expect-ir-id")
    parser.add_argument("--expect-experiment-id")
    parser.add_argument("--expect-review-id")
    parser.add_argument("--reviewer-session")
    parser.add_argument("--evidence-receipt")
    parser.add_argument("--reader-session")
    parser.add_argument("--reader-agent")
    args = parser.parse_args(argv)
    try:
        if args.action in {"generate", "compile", "run", "finalize", "execute"} and not all((
            args.expect_ir_id, args.expect_experiment_id, args.expect_review_id,
        )):
            raise ValueError("execution stages require expected IR, experiment, and review IDs")
        with execution_lease(args.state_dir) if args.action in {"submit", "execute", "generate", "compile", "run", "finalize"} else nullcontext(), task_state_lock(args.state_dir):
            if args.action in {"submit", "review", "report", "generate", "compile", "run", "finalize", "execute"}:
                require_task_epoch(args.state_dir, args.expected_epoch)
            workflow = DspExperimentWorkflow(
                args.state_dir, args.task_id, args.index, args.environment, args.timeout,
                expected_ir_id=args.expect_ir_id,
                expected_experiment_id=args.expect_experiment_id,
                expected_review_id=args.expect_review_id,
            )
            if args.action in {"submit"}:
                clearance = workflow.original()[1]
                require_approval(args.state_dir, "original", clearance["review_id"],
                                 args.index, args.environment)
            if args.action in {"submit", "review", "report"}:
                if not args.document:
                    raise ValueError("--document is required for submit/review/report")
                document = read_document(args.document)
                kwargs = {"reviewer_session": args.reviewer_session,
                          "evidence_receipt": args.evidence_receipt} if args.action in {"review"} else {}
                if args.action == "submit":
                    kwargs = {"expected_epoch": args.expected_epoch, "expected_experiment_id": args.expected_current_experiment_id or None}
                result = {"submit": workflow.submit, "review": workflow.review,
                          "report": workflow.report}[args.action](document, **kwargs)
            else:
                result = {
                    "context": workflow.context, "generate": workflow.generate,
                    "compile": workflow.compile, "compile-get": workflow.compile_get,
                    "run": workflow.run, "run-get": workflow.run_get,
                    "finalize": workflow.finalize, "execute": workflow.execute,
                    "analysis-get": workflow.analysis_get,
                }[args.action](**({"retry": args.retry} if args.action in {"compile", "run", "finalize", "execute"} else {}))
            if args.reader_session and args.action in {"compile-get", "run-get", "analysis-get"}:
                from gnu_radio_review.reads import read_report
                result = {"task_id": args.task_id, **read_report(args.state_dir, args.reader_session,
                          args.reader_agent, result)}
        json.dump(result, sys.stdout, separators=(",", ":"), sort_keys=True, ensure_ascii=False)
        sys.stdout.write("\n")
        return 0
    except ExecutionCancelled as error:
        json.dump({"error": type(error).__name__, "message": str(error),
                   **getattr(error, "details", {})}, sys.stderr,
                  ensure_ascii=False)
        sys.stderr.write("\n")
        return 130
    except (OSError, ValueError, RuntimeError, KeyError, ImportError,
            TypeError, json.JSONDecodeError) as error:
        json.dump({"error": type(error).__name__, "message": str(error),
                   **getattr(error, "details", {})}, sys.stderr,
                  ensure_ascii=False)
        sys.stderr.write("\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
