from __future__ import annotations

import argparse
import json
import sys
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from gnu_radio_artifact_schema import validate_clearance_artifact
from gnu_radio_artifacts import read_document
from gnu_radio_artifacts.attempts import execution_lease
from gnu_radio_environment.snapshots import load_snapshot
from gnu_radio_flowgraph_ir.current import (
    invalidate_after,
    read_active_ir,
    task_state_lock,
)

from .clearance import ReviewerClearanceRecorder
from .context import ReviewContextBuilder
from .evidence import EvidenceReader
from .recorder import DspReviewRecorder
from .resolver import ReviewerClearanceResolver
from .store import ReviewArtifactStore
from .task_spec import TaskSpecStore

DEFAULT_INDEX = Path(".cache/gnu-radio-blocks/index.json")
DEFAULT_ENVIRONMENT = Path(".cache/gnu-radio-environment/snapshot.json")
DEFAULT_STATE_DIR = Path(".cache/gnu-radio-agent")


def _add_evidence_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)
    parser.add_argument("--flowgraph", type=Path)
    parser.add_argument("--index", type=Path, default=DEFAULT_INDEX)
    parser.add_argument("--environment", type=Path, default=DEFAULT_ENVIRONMENT)


def _add_storage_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--output", type=Path)
    parser.add_argument("--history-dir", type=Path)
    parser.add_argument("--clearance-output", type=Path)
    parser.add_argument("--clearance-history-dir", type=Path)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gra-review",
        description="Build DSP review context or record an advisory review",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    context = commands.add_parser("context", help="return immutable evidence for the reviewer")
    _add_evidence_arguments(context)
    _add_storage_arguments(context)

    status = commands.add_parser("status", help="tell the planner whether the current state needs review")
    _add_evidence_arguments(status)
    _add_storage_arguments(status)

    get = commands.add_parser("get", help="return the recorded review for the current flowgraph state")
    _add_evidence_arguments(get)
    _add_storage_arguments(get)

    compare = commands.add_parser("compare-environment", help="compare the current host to an Original Review snapshot")
    compare.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)
    compare.add_argument("--index", type=Path, default=DEFAULT_INDEX)
    compare.add_argument("--environment", type=Path, default=DEFAULT_ENVIRONMENT)
    compare.add_argument("--context-id", required=True)

    submit = commands.add_parser("submit", help="record a provenance-bound advisory review")
    _add_evidence_arguments(submit)
    _add_storage_arguments(submit)
    submit.add_argument("--document", required=True, help="dsp-review/v1 JSON object or - for stdin")
    submit.add_argument("--receipt", action="store_true", help="Return only the recorded review references")
    submit.add_argument("--reviewer-session")
    submit.add_argument("--evidence-receipt")

    resolve = commands.add_parser(
        "resolve",
        help="resolve a clearance through immutable history to its exact flowgraph IR",
    )
    resolve.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)
    resolve.add_argument("--clearance", type=Path)
    resolve.add_argument("--flowgraph-history-dir", type=Path)
    resolve.add_argument("--review-history-dir", type=Path)
    resolve.add_argument("--index", type=Path, default=DEFAULT_INDEX)
    resolve.add_argument("--environment", type=Path, default=DEFAULT_ENVIRONMENT)
    return parser


def _read(path: Path) -> dict[str, Any]:
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return document


def _receipt(review: dict[str, Any], path: Path) -> dict[str, Any]:
    artifact = review.get("artifact", {})
    return {
        "review_id": artifact.get("review_id"),
        "flowgraph_ir_id": review.get("flowgraph_ir_id"),
        "review_state_id": review.get("review_state_id"),
        "task_spec_id": review.get("task_spec_id"),
        "active_ir_epoch": review.get("active_ir_epoch"),
        "verdict": review.get("verdict"),
        "output": str(path),
    }


def _write_clearance(
    clearance: dict[str, Any],
    output: Path,
    history_dir: Path,
) -> tuple[Path, Path]:
    clearance_id = clearance["artifact"]["clearance_id"]
    history_dir.mkdir(parents=True, exist_ok=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    versioned_output = history_dir / f"{clearance_id}.json"
    if versioned_output.exists():
        stored = _read(versioned_output)
        validate_clearance_artifact(stored)
        if ReviewerClearanceRecorder.content_id(stored) != clearance_id:
            raise ValueError("clearance history differs from its content ID")
        clearance = stored
    previous = _read(output) if output.exists() else None
    from gnu_radio_artifacts.storage import write_immutable, write_pointer
    write_immutable(versioned_output, clearance)
    write_pointer(output, clearance)
    if previous != clearance:
        invalidate_after(output.parent, "clearance")
    return output, versioned_output


def _clearance_path(args: argparse.Namespace, review: dict[str, Any]) -> str | None:
    if review.get("verdict") != "plausible" or not args.clearance_output.exists():
        return None
    clearance = _read(args.clearance_output)
    validate_clearance_artifact(clearance)
    if clearance.get("artifact", {}).get(
        "clearance_id"
    ) != ReviewerClearanceRecorder.content_id(clearance):
        return None
    if (
        clearance.get("flowgraph_ir_id") == review.get("flowgraph_ir_id")
        and clearance.get("review_id") == review.get("artifact", {}).get("review_id")
        and clearance.get("review_state_id") == review.get("review_state_id")
        and clearance.get("task_spec_id") == review.get("task_spec_id")
        and clearance.get("active_ir_epoch") == review.get("active_ir_epoch")
    ):
        return str(args.clearance_output)
    return None


def _ensure_clearance(
    args: argparse.Namespace,
    flowgraph: dict[str, Any],
    review: dict[str, Any],
    index: dict[str, Any],
    environment: dict[str, Any],
    task_spec: dict[str, Any],
    active_ir: dict[str, Any],
) -> str | None:
    existing = _clearance_path(args, review)
    if existing is not None or review.get("verdict") != "plausible":
        return existing
    clearance = ReviewerClearanceRecorder().record(
        flowgraph, review, index, environment, task_spec, active_ir,
    )
    path, _history_path = _write_clearance(
        clearance,
        args.clearance_output,
        args.clearance_history_dir,
    )
    return str(path)


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "compare-environment":
            from .hardware import compare_environment

            result = compare_environment(args.state_dir, args.index, args.environment, args.context_id)
            print(json.dumps(result, ensure_ascii=False))
            return 0
        lease = execution_lease(args.state_dir) if args.command == "submit" else nullcontext()
        with lease, task_state_lock(args.state_dir):
            return _run(args)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        json.dump({"error": type(error).__name__, "message": str(error),
                   **getattr(error, "details", {})}, sys.stderr, ensure_ascii=False)
        sys.stderr.write("\n")
        return 2


def _run(args: argparse.Namespace) -> int:
    try:
        task_spec = TaskSpecStore().load(args.state_dir)
        active_ir = read_active_ir(args.state_dir)
        if active_ir is None:
            raise ValueError("review requires an active IR generation")
        if args.command == "resolve":
            args.clearance = args.clearance or args.state_dir / "reviewer-clearance.json"
            args.flowgraph_history_dir = (
                args.flowgraph_history_dir or args.state_dir / "flowgraphs"
            )
            args.review_history_dir = args.review_history_dir or args.state_dir / "reviews"
        else:
            args.flowgraph = args.flowgraph or args.state_dir / "flowgraph-ir.json"
            args.output = args.output or args.state_dir / "dsp-review.json"
            args.history_dir = args.history_dir or args.state_dir / "reviews"
            args.clearance_output = (
                args.clearance_output or args.state_dir / "reviewer-clearance.json"
            )
            args.clearance_history_dir = (
                args.clearance_history_dir or args.state_dir / "clearances"
            )
        index = _read(args.index)
        if args.command == "resolve":
            clearance = _read(args.clearance)
            validate_clearance_artifact(clearance)
            result = ReviewerClearanceResolver().resolve_from_history(
                clearance,
                args.flowgraph_history_dir,
                args.review_history_dir,
                index,
                load_snapshot(args.environment, clearance["provenance"]["environment_snapshot_id"]),
            )
            json.dump(result, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
            sys.stdout.write("\n")
            return 0

        flowgraph = _read(args.flowgraph)
        environment = load_snapshot(args.environment, flowgraph.get("provenance", {}).get("environment_snapshot_id"))
        context = ReviewContextBuilder().build(
            flowgraph, index, environment, task_spec, active_ir,
        )
        from .workflow_control import recovery_evidence
        context.update(recovery_evidence(args.state_dir, "original"))
        from gnu_radio_dsp_experiment.verification import (
            original_approval_covered,
            review_candidate,
            validate_action,
        )
        review_candidate(args.state_dir, context, args.index, args.environment)
        reader = EvidenceReader(args.state_dir, "original", context, task_spec)
        proof = None
        submitted = None
        if args.command == "submit":
            document = read_document(args.document)
            approving = document.get("verdict") == "plausible"
            if approving:
                validate_action(args.state_dir, context, document.get("experiment_action", {}))
            if args.evidence_receipt:
                verified = reader.approve(args.reviewer_session, args.evidence_receipt)
                for field in ("task_spec_id", "active_ir_epoch", "review_state_id"):
                    if context.get(field) is not None:
                        document.setdefault(field, context[field])
                if approving:
                    proof = verified
            submitted = DspReviewRecorder().record(
                document, flowgraph, index, environment, task_spec, active_ir,
            )
            if approving and proof is None:
                proof = reader.approve(args.reviewer_session, args.evidence_receipt)
        store = ReviewArtifactStore(args.output, args.history_dir)
        existing = store.find_for_state(
            context["review_state_id"],
            context["flowgraph_ir_id"],
            context["block_snapshot_id"],
            context["environment_snapshot_id"],
        )
        reaffirmed = (proof is not None and existing is not None and
                      submitted["artifact"]["review_id"] == existing[0]["artifact"]["review_id"])
        if (existing is not None and existing[0]["verdict"] == "plausible"
                and (context["hardware_review_issues"] or
                     not (reaffirmed or original_approval_covered(args.state_dir, existing[0]["artifact"]["review_id"], reader)))):
            # Legacy approvals need complete current evidence before reuse.
            existing = None
        submit_snapshots = None
        if args.command == "submit":
            submit_snapshots = {
                p: p.read_bytes() if p.is_file() else None
                for p in (args.output, args.clearance_output)
            }
        if args.command == "context":
            result = {
                **context,
                "review_required": existing is None,
                "existing_review": _receipt(*existing) if existing else None,
            }
        elif args.command == "status":
            result = {
                "flowgraph_ir_id": context["flowgraph_ir_id"],
                "review_state_id": context["review_state_id"],
                "task_spec_id": context["task_spec_id"],
                "active_ir_epoch": context["active_ir_epoch"],
                "review_required": existing is None,
                "existing_review": _receipt(*existing) if existing else None,
            }
            if existing:
                result["clearance_output"] = _clearance_path(args, existing[0])
        elif args.command == "get":
            if existing is None:
                raise ValueError("the current flowgraph state has not been reviewed")
            review, path = existing
            result = {
                **review,
                "output": str(path),
                "clearance_output": _ensure_clearance(
                    args, flowgraph, review, index, environment, task_spec, active_ir,
                ),
            }
        elif (
            existing is not None
            and submitted["verdict"] == existing[0]["verdict"]
            and submitted.get("experiment_action") == existing[0].get("experiment_action")
        ):
            review, path = existing
            result = {
                **review,
                "output": str(path),
                "clearance_output": _ensure_clearance(
                    args, flowgraph, review, index, environment, task_spec, active_ir,
                ),
                "reused": True,
            }
        else:
            result = submitted
            previous_id = _read(args.output).get("artifact", {}).get("review_id") if args.output.exists() else None
            versioned_output = store.save(result)
            if previous_id != result["artifact"]["review_id"]:
                invalidate_after(args.state_dir, "original_review")
            clearance_output: str | None = None
            clearance_versioned_output: str | None = None
            if result["verdict"] == "plausible":
                clearance = ReviewerClearanceRecorder().record(
                    flowgraph, result, index, environment, task_spec, active_ir,
                )
                clearance_path, clearance_history_path = _write_clearance(
                    clearance,
                    args.clearance_output,
                    args.clearance_history_dir,
                )
                clearance_output = str(clearance_path)
                clearance_versioned_output = str(clearance_history_path)
            result = {
                **result,
                "output": str(args.output),
                "versioned_output": str(versioned_output),
                "clearance_output": clearance_output,
                "clearance_versioned_output": clearance_versioned_output,
                "reused": False,
            }
        if proof is not None:
            reader.bind(result["artifact"]["review_id"], proof)
        if args.command == "submit" and result.get("verdict") == "plausible":
            decision = result.get("experiment_action", {}).get("decision")
            if decision == "reuse":
                from gnu_radio_dsp_experiment.verification import refresh_delivery
                try:
                    delivery = refresh_delivery(args.state_dir, args.index, args.environment)
                except (OSError, ValueError):
                    if submit_snapshots is not None:
                        for path_item, raw in submit_snapshots.items():
                            if raw is None:
                                path_item.unlink(missing_ok=True)
                            else:
                                path_item.write_bytes(raw)
                    raise
                result["verification_reuse"] = delivery.get("verification_reuse") if delivery else None
                from gnu_radio_dsp_experiment.failures import current_failure, feedback
                failure = current_failure(args.state_dir)
                if failure:
                    result["execution_failure"] = feedback(args.state_dir, failure)
        if args.command == "submit" and args.receipt:
            result = {
                **_receipt(result, args.output),
                "clearance_output": result.get("clearance_output"),
                "reused": result.get("reused", False),
                **({"verification_reuse": result["verification_reuse"]} if result.get("verification_reuse") else {}),
                **({"execution_failure": result["execution_failure"]} if result.get("execution_failure") else {}),
                "read_with": {"task_id": args.state_dir.name, "scope": "task"},
            }
        json.dump(result, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
        sys.stdout.write("\n")
        return 0
    except (OSError, ValueError, json.JSONDecodeError) as error:
        json.dump({"error": type(error).__name__, "message": str(error),
                   **getattr(error, "details", {})}, sys.stderr, ensure_ascii=False)
        sys.stderr.write("\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
