from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from gnu_radio_environment.snapshots import load_snapshot

from gnu_radio_artifacts import read_document
from gnu_radio_artifacts.attempts import execution_lease

from .current import advance_active_ir, read_active_ir, require_task_epoch, revision_basis, task_state_lock, write_pointer
from .paths import relative_path
from .recorder import FlowgraphIrRecorder
from .validator import FlowgraphReferenceValidator, ParameterResolutionError

DEFAULT_INDEX = Path(".cache/gnu-radio-blocks/index.json")
DEFAULT_ENVIRONMENT = Path(".cache/gnu-radio-environment/snapshot.json")
DEFAULT_STATE_DIR = Path(".cache/gnu-radio-agent")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gra-flowgraph-ir",
        description="Record a formal flowgraph IR with catalog-backed reference checks",
    )
    parser.add_argument("--document", required=True, help="flowgraph-ir/v1 JSON object or - for stdin")
    parser.add_argument("--receipt", action="store_true", help="Return only the recorded artifact references")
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
    parser.add_argument("--expected-epoch", type=int)
    return parser


def _read_object(path: Path) -> dict:
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return document


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        with execution_lease(args.state_dir), task_state_lock(args.state_dir):
            return _record(args)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        details = {"error": type(error).__name__, "message": str(error),
                   **getattr(error, "details", {})}
        if isinstance(error, ParameterResolutionError):
            details["route"] = "blocked"
        json.dump(details, sys.stderr, ensure_ascii=False)
        sys.stderr.write("\n")
        return 2


def _record(args: argparse.Namespace) -> int:
    try:
        require_task_epoch(args.state_dir, args.expected_epoch)
        output = args.output or args.state_dir / "flowgraph-ir.json"
        if output.resolve() != (args.state_dir / "flowgraph-ir.json").resolve():
            raise ValueError("task IR output must be its task-local current flowgraph pointer")
        review_path = args.review or args.state_dir / "dsp-review.json"
        history_dir = args.history_dir or args.state_dir / "flowgraphs"
        document = read_document(args.document)
        index = _read_object(args.index)
        identity = document.get("provenance", {}).get("environment_snapshot_id")
        if not isinstance(identity, str) or not identity:
            raise ValueError("IR requires an environment_snapshot_id")
        environment = load_snapshot(args.environment, identity)
        lineage = document.get("lineage")
        current_flowgraph = _read_object(output) if output.exists() else None
        previous_active = read_active_ir(args.state_dir)
        def semantic_id(value):
            return FlowgraphIrRecorder.content_id({k: v for k, v in value.items() if k != "lineage"}, "flowgraph-ir")
        unchanged = current_flowgraph is not None and (
            FlowgraphIrRecorder.content_id(document, "flowgraph-ir") == current_flowgraph["artifact"]["ir_id"]
            or (lineage is None and semantic_id(document) == semantic_id(current_flowgraph))
        )
        if unchanged:
            FlowgraphReferenceValidator().validate(document, index, environment)
            lineage = None
        basis = revision_basis(args.state_dir)
        if lineage is not None and (current_flowgraph is None or
                lineage.get("parent_flowgraph_ir_id") != basis["parent_flowgraph_ir_id"] or
                ("source_review_id" in lineage and lineage["source_review_id"] != basis["source_review_id"])):
            error = ValueError("revision basis is no longer current; reload before submitting")
            error.details = {"code": "REVISION_BASIS_CHANGED", "revision_basis": basis,
                             "read_with": {"task_id": args.state_dir.name, "scope": "task"}}
            raise error
        snapshot_rebase = current_flowgraph is not None and current_flowgraph["provenance"] != document.get("provenance")
        if (not unchanged and not snapshot_rebase and current_flowgraph is not None and lineage is None and
                FlowgraphIrRecorder.content_id(document, "flowgraph-ir") != current_flowgraph["artifact"]["ir_id"]):
            lineage = document["lineage"] = {"parent_flowgraph_ir_id": basis["parent_flowgraph_ir_id"]}
        parent_flowgraph = current_flowgraph if lineage is not None else None
        source_review = _read_object(review_path) if lineage and "source_review_id" in lineage else None
        source_failure = None
        if lineage is not None and lineage.get("source_failure") is not None:
            declared = lineage["source_failure"]
            kind, artifact_id = declared["kind"], declared["artifact_id"]
            from gnu_radio_compile import GrcCompiler
            from gnu_radio_dsp_experiment import DspExperimentWorkflow

            task_id = args.state_dir.name
            if kind == "experiment_review":
                workflow = DspExperimentWorkflow(args.state_dir, task_id,
                                                 args.index, args.environment)
                review = workflow.experiment_review_artifact()
                if review["document"]["verdict"] != "revise_planner":
                    raise ValueError("experiment review is not a Planner revision finding")
                verified_id = review["review_id"]
                verified_ir_id = review["document"]["flowgraph_ir_id"]
                finding_codes = [item["code"] for item in review["document"]["findings"]]
            elif kind == "dsp_simulation":
                workflow = DspExperimentWorkflow(args.state_dir, task_id,
                                                 args.index, args.environment)
                report = workflow.run_get()
                if report["outcome"] == "passed":
                    raise ValueError("passing DSP simulation cannot trigger Planner revision")
                verified_id = report["report_id"]
                verified_ir_id = workflow.experiment()["document"]["flowgraph_ir_id"]
            elif kind == "original_compile":
                report = GrcCompiler(args.state_dir, task_id, args.index,
                                     args.environment).get()
                if report["outcome"] == "compiled":
                    raise ValueError("successful original compilation cannot trigger Planner revision")
                verified_id = report["report_id"]
                verified_ir_id = report["flowgraph_ir_id"]
            elif kind == "execution_failure":
                workflow = DspExperimentWorkflow(args.state_dir, task_id, args.index, args.environment)
                analysis = workflow.analysis_get()["document"]
                if analysis["route"] != "revise_planner" or not analysis.get("failure_id"):
                    raise ValueError("execution failure needs a verified Planner revision analysis")
                verified_id = analysis["failure_id"]
                verified_ir_id = analysis["flowgraph_ir_id"]
            else:
                raise ValueError(f"unsupported failure evidence: {kind}")
            if verified_id != artifact_id:
                raise ValueError("lineage source failure ID differs from verified report")
            source_failure = {"kind": kind, "artifact_id": verified_id,
                              "flowgraph_ir_id": verified_ir_id}
            if kind in {"experiment_review"}:
                source_failure["finding_codes"] = finding_codes
        artifact = current_flowgraph if unchanged else FlowgraphIrRecorder().record(
            document,
            index,
            environment,
            parent_flowgraph=parent_flowgraph,
            source_review=source_review,
            source_failure=source_failure,
        )
        hw_advisories = []
        if args.receipt:
            from gnu_radio_review.hardware import (
                classify_hardware_issues,
                hardware_review_advisories,
                hardware_review_issues,
            )

            hw_issues = hardware_review_issues(artifact, index, environment)
            if hw_issues:
                hw_status = classify_hardware_issues(hw_issues)
                summary = "; ".join(
                    f"{item['code']}: {item['evidence']}" for item in hw_issues
                )
                error = ValueError(
                    f"hardware validation rejected IR before recording: {summary}"
                )
                error.details = {
                    "code": (
                        "HARDWARE_BINDING_BLOCKED"
                        if hw_status == "blocked"
                        else "HARDWARE_CONFIGURATION_INVALID"
                    ),
                    "route": "blocked" if hw_status == "blocked" else "revise_planner",
                    "hardware_review_issues": hw_issues,
                }
                raise error
            hw_advisories = hardware_review_advisories(artifact, index, environment)
        ports = None if args.receipt else FlowgraphReferenceValidator().resolve_ports(artifact, index)
        history_dir.mkdir(parents=True, exist_ok=True)
        if current_flowgraph is not None:
            current_artifact = current_flowgraph.get("artifact")
            current_id = current_artifact.get("ir_id") if isinstance(current_artifact, dict) else None
            if not isinstance(current_id, str) or not current_id:
                raise ValueError("current flowgraph artifact.ir_id is missing")
            current_history = history_dir / f"{current_id}.json"
            if not current_history.exists():
                write_pointer(current_history, current_flowgraph)
        versioned_output = history_dir / f"{artifact['artifact']['ir_id']}.json"
        if versioned_output.is_file():
            prior = _read_object(versioned_output)
            if (prior.get("artifact", {}).get("ir_id") != artifact["artifact"]["ir_id"] or
                FlowgraphIrRecorder.content_id(prior, "flowgraph-ir") != artifact["artifact"]["ir_id"] or
                {key: value for key, value in prior.items() if key != "artifact"} !=
                {key: value for key, value in artifact.items() if key != "artifact"}):
                raise ValueError("existing flowgraph history conflicts with current IR")
            artifact = prior
        else:
            write_pointer(versioned_output, artifact)
        changed = (current_flowgraph is None or
                   current_flowgraph.get("artifact", {}).get("ir_id") != artifact["artifact"]["ir_id"])
        write_pointer(output, artifact)
        active = advance_active_ir(args.state_dir, artifact["artifact"]["ir_id"],
                                   changed=changed, previous=previous_active)
        if (args.state_dir / "design.json").exists():
            for old in history_dir.glob("*.json"):
                if old != versioned_output:
                    old.unlink()
        if args.receipt:
            task_id = args.state_dir.name
            print(json.dumps({
                "artifact": {"ir_id": artifact["artifact"]["ir_id"]},
                "active_ir": active,
                "changed": changed,
                "next_stage": {"stage": "original_review", "subagent_type": "dsp-reviewer"},
                "read_with": {"task_id": task_id, "scope": "task"},
                **({"hardware_advisories": hw_advisories} if hw_advisories else {}),
            }, ensure_ascii=False))
            return 0
        json.dump(
            {
                **artifact,
                "active_ir": active,
                "resolved_ports": ports,
                "state_dir": relative_path(args.state_dir),
                "output": relative_path(output),
                "versioned_output": relative_path(versioned_output),
            },
            sys.stdout,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        sys.stdout.write("\n")
        return 0
    except (OSError, ValueError, json.JSONDecodeError) as error:
        json.dump({"error": type(error).__name__, "message": str(error), **getattr(error, "details", {})}, sys.stderr, ensure_ascii=False)
        sys.stderr.write("\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
