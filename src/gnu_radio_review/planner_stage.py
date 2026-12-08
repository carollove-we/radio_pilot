"""Read-only scheduling hints and tool prerequisites, never review authorization.

The OpenCode host reads this before model requests and tool execution. Existing
tools remain responsible for validating approvals, hashes and current identities.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from gnu_radio_artifacts import content_id
from gnu_radio_artifacts.attempts import ExecutionCancelled
from gnu_radio_flowgraph_ir.current import (
    POINTERS,
    read_active_ir,
    revision_basis,
    task_binding,
    task_state_lock,
)

from .stages import STAGES, assignment

PLANNING_INSTRUCTION = (
    "No active IR has been recorded. This may be an ordinary conversation; respond to "
    "the user's actual intent and do not require a design. For a requested flowgraph, "
    "start planning from trusted TaskSpec: scan the "
    "environment, describe selected blocks, clarify requirements and emit a complete IR. "
    "Diagnostic delegation remains available before design. "
    "Record any missing hardware binding evidence before approving a hardware design."
)


def stage_context(state_dir: Path, *, verify_evidence=False) -> dict:
    from gnu_radio_artifacts.attempts import attempt_status, execution_lease
    from gnu_radio_dsp_experiment.cases import read_current_experiment

    try:
        with execution_lease(state_dir):
            execution_status = "idle"
    except BlockingIOError:
        execution_status = "running"
    attempts = []
    experiment_doc = read_current_experiment(state_dir)
    current_experiment_id = (experiment_doc or {}).get("artifact", {}).get("experiment_id")
    if isinstance(current_experiment_id, str) and re.fullmatch(
        r"dsp-experiment-[0-9a-f]{16}", current_experiment_id
    ):
        base = state_dir / "dsp-experiments" / current_experiment_id
        for marker in base.glob("*/attempts/*.lifecycle.json"):
            try:
                attempts.append(attempt_status(marker))
            except (OSError, ValueError, KeyError) as error:
                attempts.append({"status": "unavailable", "path": str(marker), "reason": str(error)})
    spec_path = state_dir / "task-spec.json"
    task_spec_id = json.loads(spec_path.read_text())["task_spec_id"] if spec_path.exists() else None
    active = read_active_ir(state_dir)
    if active is None:
        return {
            "execution_status": execution_status,
            "execution_attempts": attempts,
            "current_experiment_id": current_experiment_id,
            "stage": "planning",
            "task_spec_id": task_spec_id,
            "task_binding": task_binding(state_dir),
            "artifact_refs": {"task_spec_id": task_spec_id},
            "recommended_next_step": "planning",
            "approval_status": {},
            "blocked_reason": None,
            "active_ir": None,
            "revision_basis": revision_basis(state_dir),
            "recorded": [],
            "instruction": PLANNING_INSTRUCTION,
        }
    retained = (
        current_experiment_id
        if experiment_doc and experiment_doc["document"].get("flowgraph_ir_id") != active["flowgraph_ir_id"]
        else None
    )
    values = {
        key: experiment_doc if key == "experiment" else json.loads((state_dir / filename).read_text())
        for key, filename in POINTERS.items()
        if (state_dir / filename).is_file()
        and (experiment_doc or key not in {"experiment", "experiment_review", "analysis"})
    }

    from .stages import current_artifacts
    values = current_artifacts(values, active["flowgraph_ir_id"])

    def verdict(key):
        value = values.get(key, {})
        return value.get("document", value).get("verdict")

    phase, agent = "original_review", "dsp-reviewer"
    feedback = None
    if (
        verdict("original_review") in {"revise", "blocked"}
        and "clearance" not in values
    ):
        phase, agent = (
            (
                "blocked"
                if verdict("original_review") == "blocked"
                else "revise_planner"
            ),
            None,
        )
        feedback = values["original_review"]
    elif "clearance" in values:
        if (
            "experiment" not in values
            or verdict("experiment_review") == "revise_analyst"
        ):
            phase = "experiment_design"
            agent = STAGES[phase][0]
            feedback = values.get("experiment_review")
        elif "experiment_review" not in values:
            phase = "experiment_review"
            agent = STAGES[phase][0]
        elif verdict("experiment_review") in {"blocked", "revise_planner"}:
            phase, agent = verdict("experiment_review"), None
            feedback = values["experiment_review"]
        else:
            analysis = values.get("analysis", {}).get("document", {})
            phase = "experiment_execution"
            agent = STAGES[phase][0]
            if analysis.get("route") in {"release", "blocked", "revise_planner"}:
                phase, agent = analysis["route"], None
                feedback = values["analysis"]
            elif analysis.get("route") == "revise_analyst":
                phase = "experiment_design"
                agent = STAGES[phase][0]
                feedback = values["analysis"]
    # At delegation boundaries, reconcile read receipts against current content.
    # Old/partial approvals return to their own review phase; lightweight stage
    # hints and ordinary tool calls do not rebuild experiment evidence.
    if verify_evidence:
        from .reader import load_reader

        for review_scope, pointer, id_key, positive, review_tool in (
            (
                "original",
                "original_review",
                "review_id",
                "plausible",
                "gnu-radio-dsp-review_submit",
            ),
            (
                "experiment",
                "experiment_review",
                "review_id",
                "approved",
                "gnu-radio-dsp-experiment_review",
            ),
        ):
            value = values.get(pointer, {})
            review_id = value.get(id_key, value.get("artifact", {}).get(id_key))
            if verdict(pointer) == positive and review_id:
                if review_scope == "experiment":
                    from gnu_radio_dsp_experiment.workflow import DspExperimentWorkflow
                    reader = DspExperimentWorkflow(state_dir, state_dir.name,
                        Path(".cache/gnu-radio-blocks/index.json"), Path(".cache/gnu-radio-environment/snapshot.json")).evidence_reader(review_scope)
                else:
                    from gnu_radio_dsp_experiment.verification import (
                        OriginalApprovalReader,
                    )
                    live = load_reader(
                        state_dir,
                        review_scope,
                        Path(".cache/gnu-radio-blocks/index.json"),
                        Path(".cache/gnu-radio-environment/snapshot.json"),
                    )
                    reader = OriginalApprovalReader(state_dir, live)
                if not reader.covered(review_id):
                    phase, agent = pointer, STAGES[pointer][0]
                    feedback = {
                        "reason": "Current approval needs a complete-evidence independent re-review"
                    }
                    break
    references = {"flowgraph_ir_id": active["flowgraph_ir_id"]}
    spec_path = state_dir / "task-spec.json"
    if spec_path.exists():
        references["task_spec_id"] = json.loads(spec_path.read_text())["task_spec_id"]
    for pointer, field in (
        ("original_review", "review_id"),
        ("experiment", "experiment_id"),
        ("experiment_review", "review_id"),
        ("analysis", "analysis_id"),
    ):
        value = values.get(pointer, {})
        identity = value.get(field, value.get("artifact", {}).get(field))
        if identity:
            references[
                "original_review_id"
                if pointer == "original_review"
                else "experiment_review_id"
                if pointer == "experiment_review"
                else field
            ] = identity
    if phase == "blocked":
        from .workflow_control import recovery_phase
        recovered = recovery_phase(state_dir)
        if recovered in STAGES:
            phase, agent = recovered, STAGES[recovered][0]
    basis = revision_basis(state_dir)
    review = values.get("experiment_review", {})
    experiment = values.get("experiment", {})
    if phase == "revise_planner" and verdict("experiment_review") == "revise_planner":
        doc = review.get("document", {})
        review_id = review.get("review_id")
        artifact = experiment.get("artifact", {})
        codes = sorted({item["code"] for item in doc.get("findings", [])})
        if (codes and review_id == content_id("dsp-experiment-review", doc)
                and artifact.get("experiment_id") == doc.get("experiment_id")
                and artifact.get("task_binding") == task_binding(state_dir)):
            basis["lineage"] = {
                "parent_flowgraph_ir_id": active["flowgraph_ir_id"],
                "source_failure": {"kind": "experiment_review", "artifact_id": review_id},
            }
            basis["available_finding_codes"] = codes
    from gnu_radio_dsp_experiment.failures import current_failure
    from gnu_radio_dsp_experiment.failures import feedback as failure_feedback
    failure = current_failure(state_dir) if "experiment_review" in values else None
    if phase == "release" and failure:
        phase, agent = "experiment_execution", STAGES["experiment_execution"][0]
    definition = assignment(phase) if agent else None
    handoff = (
        {
            "artifact_task_id": state_dir.name,
            "stage": phase,
            "context_id": None,
            "artifact_refs": references,
            "goal": "Complete the assigned stage.",
        }
        if agent
        else None
    )
    return {
        "task_binding": task_binding(state_dir),
        "execution_status": execution_status,
        "execution_attempts": attempts,
        "execution_failure": failure_feedback(state_dir, failure) if failure else None,
        "stage": "original_review" if "clearance" not in values else "downstream",
        "phase": phase,
        "task_spec_id": task_spec_id,
        "active_ir": active,
        "revision_basis": basis,
        "recorded": list(values),
        "artifact_refs": references,
        "assignment": definition,
        "handoff": handoff,
        "feedback": feedback.get("document", feedback) if feedback else None,
        "recommended_next_step": phase,
        "current_experiment_id": current_experiment_id,
        "retained_experiment_id": retained,
        "approval_status": {key: verdict(key) for key in ("original_review", "experiment_review")},
        "blocked_reason": feedback.get("document", feedback) if phase == "blocked" and feedback else None,
        "instruction": (
            f"Recommended stage={phase}; suggested role={agent or 'Planner'}; refs={json.dumps(references, separators=(',', ':'))}. "
            "Delegate with the native task tool using subagent_type and a short goal; the host injects context_id automatically (do not call context_read with scope=original or experiment from Planner). "
            "Reuse the current IR; do not regenerate without a proven fault or changed request. "
            "Missing downstream artifacts are expected. Persisted results govern routing. "
        ),
    }


def advisory_stage_context(state_dir: Path) -> dict:
    """Return prompt context without waiting for a workflow writer."""
    try:
        with task_state_lock(state_dir, blocking=False):
            return stage_context(state_dir)
    except BlockingIOError:
        return {
            "instruction": (
                "The design state is temporarily locked by another operation. "
                "You can respond to the conversation and query or stop a delivered run. "
                "Formal changes still require current workflow evidence."
            )
        }


def require_tool_prerequisites(state_dir: Path, tool: str, subagent: str | None = None):
    review = tool.startswith("gnu-radio-dsp-review_")
    experiment = tool.startswith("gnu-radio-dsp-experiment_")
    runtime = tool.startswith("gnu-radio-compile_")
    delegate = False  # Delegation is advice; submitted artifacts retain their own gates.
    if not (review or experiment or runtime or delegate):
        return
    active = read_active_ir(state_dir)
    if active is None:
        raise ValueError(
            f"{tool} is unavailable during planning; record a complete IR first"
        )

    def require(filename: str, instruction: str):
        if not (state_dir / filename).is_file():
            raise ValueError(f"{tool} is unavailable: {instruction}")

    if (
        experiment
        or runtime
        or (delegate and subagent == "simulation-analyst")
    ):
        require(
            POINTERS["clearance"], "obtain current original Reviewer clearance first"
        )
    if not experiment:
        return
    action = tool.removeprefix("gnu-radio-dsp-experiment_")
    from gnu_radio_dsp_experiment.failures import (
        require_execution,
        require_experiment_change,
    )
    if action in {"generate", "execute", "compile", "run", "finalize"}:
        require_execution(state_dir)
    if action == "submit":
        require_experiment_change(state_dir)
    if action not in {"submit", "review", "generate", "execute", "compile", "compile_get",
                       "run", "run_get", "finalize", "report", "analysis_get"}:
        raise ValueError("Unknown or removed experiment tool")
    if action in {
        "review",
        "generate",
        "execute",
        "compile",
        "compile_get",
        "run",
        "run_get",
        "finalize",
        "report",
    }:
        from gnu_radio_dsp_experiment.cases import read_current_experiment

        if read_current_experiment(state_dir) is None:
            raise ValueError(f"{tool} is unavailable: record a DSP experiment using simulation_plan.cases")
    if action in {"generate", "execute", "compile", "compile_get", "run", "run_get", "finalize"}:
        require(
            POINTERS["experiment_review"], "obtain independent experiment review first"
        )
        experiment_review = json.loads(
            (state_dir / POINTERS["experiment_review"]).read_text()
        )
        if experiment_review["document"]["verdict"] != "approved":
            raise ValueError(
                f"{tool} is unavailable: experiment review must be approved"
            )
    if action in {"compile_get", "run", "run_get", "finalize"}:
        artifact = json.loads((state_dir / POINTERS["experiment"]).read_text())
        experiment_id = artifact["artifact"]["experiment_id"]
        if not isinstance(experiment_id, str) or not re.fullmatch(
            r"dsp-experiment-[0-9a-f]{16}", experiment_id
        ):
            raise ValueError("invalid current experiment ID")
        approved = artifact["artifact"].get("approved_method") or {}
        if approved.get("mode") == "reuse":
            experiment_id = approved["simulation_experiment_id"]
            if not isinstance(experiment_id, str) or not re.fullmatch(r"dsp-experiment-[0-9a-f]{16}", experiment_id):
                raise ValueError("invalid reused simulation experiment ID")
        base = Path("dsp-experiments") / experiment_id
        require(str(base / "compilation/report.json"), "compile the current experiment first")
        if action in {"run_get", "finalize"}:
            require(
                str(base / "simulation/report.json"), "run the current experiment first"
            )
    if action == "analysis_get":
        require(POINTERS["analysis"], "wait for a persisted Analyst report first")


def persisted_result(
    state_dir: Path,
    stage: str,
    reviewer_session: str | None = None,
    *,
    index=Path(".cache/gnu-radio-blocks/index.json"),
    environment=Path(".cache/gnu-radio-environment/snapshot.json"),
) -> dict:
    """Verify persisted business artifacts; child prose never establishes success."""
    from gnu_radio_validation import read_json, validation_scope

    from .reader import load_reader
    from .task_spec import TaskSpecStore

    result = {
        "stage": stage,
        "status": "incomplete",
        "artifact_refs": {},
        "route": "blocked",
    }
    try:
        with validation_scope():
            role, scope, _, pointer, *_ = STAGES[stage]
            path = state_dir / POINTERS[pointer]
            if not path.exists():
                raise ValueError(f"Missing persisted {pointer}")
            value = read_json(path)
            if stage == "original_review":
                from .store import ReviewArtifactStore

                reader = load_reader(state_dir, scope, index, environment)
                c = reader.content
                found = ReviewArtifactStore(path, state_dir / "reviews").find_for_state(
                    c["review_state_id"],
                    c["flowgraph_ir_id"],
                    c["block_snapshot_id"],
                    c["environment_snapshot_id"],
                )
                if not found or found[0] != value:
                    raise ValueError("Original review is not current")
            else:
                from gnu_radio_dsp_experiment.workflow import DspExperimentWorkflow

                workflow = DspExperimentWorkflow(
                    state_dir,
                    TaskSpecStore().load(state_dir)["task_id"],
                    index,
                    environment,
                )
                value = {
                    "experiment_design": workflow.experiment,
                    "experiment_review": workflow.experiment_review_artifact,
                    "experiment_execution": workflow.analysis_get,
                }[stage]()
            metadata = value.get("artifact", value)
            refs = {k: v for k, v in metadata.items() if k.endswith("_id")}
            document = value.get("document", value)
            verdict = document.get("verdict")
            if role == "dsp-reviewer" and verdict in {"plausible", "approved"}:
                reader = load_reader(state_dir, scope, index, environment)
                if scope == "original":
                    from gnu_radio_dsp_experiment.verification import (
                        OriginalApprovalReader,
                    )
                    reader = OriginalApprovalReader(state_dir, reader)
                review_id = refs.get("review_id")
                proof = read_json(
                    state_dir / "review-evidence" / "approvals" / f"{review_id}.json"
                )
                if proof.get(
                    "reviewer_session_id"
                ) != reviewer_session or not reader.covered(review_id):
                    raise ValueError(
                        "Review lacks this independent session's complete evidence receipt"
                    )
            route = document.get("route", verdict)
            if stage == "experiment_design":
                route = "awaiting_experiment_review"
            result.update(status="recorded", artifact_refs=refs, route=route)
            next_stages = {
                ("original_review", "plausible"): {"stage": "experiment_design", "subagent_type": "simulation-analyst"},
                ("experiment_design", "awaiting_experiment_review"): {"stage": "experiment_review", "subagent_type": "dsp-reviewer"},
                ("experiment_review", "approved"): {"stage": "experiment_execution", "subagent_type": "simulation-analyst"},
                ("experiment_execution", "release"): {"stage": "release", "role": "gnu-radio-block-planner"},
            }
            if (stage, route) in next_stages:
                result["next_stage"] = next_stages[(stage, route)]
            decision = document.get("experiment_action", {}).get("decision")
            if stage == "original_review" and route == "plausible" and decision in {"reuse", "rerun_method"}:
                from gnu_radio_dsp_experiment.workflow import DspExperimentWorkflow
                workflow = DspExperimentWorkflow(
                    state_dir, TaskSpecStore().load(state_dir)["task_id"], index, environment
                )
                if decision == "rerun_method":
                    from gnu_radio_dsp_experiment.verification import rerun_delivery

                    rerun = rerun_delivery(state_dir, index, environment)
                    if not rerun or rerun.get("status") != "released":
                        result["method_rerun"] = rerun
                        result["next_stage"] = {
                            "stage": "experiment_design",
                            "subagent_type": "simulation-analyst",
                        }
                        failed_stage = (rerun or {}).get("failed_stage", "unknown")
                        reason = (rerun or {}).get("reason", "Derived method rerun did not pass.")
                        result["instruction"] = (
                            f"Host rerun_method fell back at stage={failed_stage}: {reason} "
                            "Prior pointers were rolled back cleanly without locking execution; "
                            "delegate experiment_design to Simulation Analyst to update the experiment/predictions "
                            "(or revise the EPB first if compilation/runtime failed)."
                        )
                        return result
                    experiment = workflow.experiment()
                    analysis = workflow.analysis_get()
                    result["artifact_refs"]["experiment_id"] = experiment["artifact"]["experiment_id"]
                    result["artifact_refs"]["analysis_id"] = analysis["analysis_id"]
                    result["method_rerun"] = experiment["artifact"].get("approved_method")
                    result["next_stage"] = {"stage": "release", "role": "gnu-radio-block-planner"}
                    result["instruction"] = (
                        "The current original review approved offline experiment rerun_method; the host "
                        "re-executed the approved hardware-free simulation with the updated EPB, all frozen "
                        "predictions passed, and current delivery was compiled. Report the review decision, "
                        "offline rerun results, and delivered artifacts to the user first and end this turn; "
                        "do NOT invoke gnu-radio-runner_run until the user explicitly requests execution in a follow-up message."
                    )
                else:
                    from gnu_radio_dsp_experiment.failures import current_failure
                    from gnu_radio_dsp_experiment.failures import (
                        feedback as failure_feedback,
                    )
                    failure = current_failure(state_dir)
                    if failure:
                        result["next_stage"] = {"stage": "experiment_execution", "subagent_type": "simulation-analyst"}
                        result["execution_failure"] = failure_feedback(state_dir, failure)
                        result["instruction"] = "Existing simulation evidence applies, but current delivery compilation failed. Read diagnostics and submit one attributed report; do not rerun simulation."
                        return result
                    experiment = workflow.experiment()
                    analysis = workflow.analysis_get()
                    result["artifact_refs"]["experiment_id"] = experiment["artifact"]["experiment_id"]
                    result["artifact_refs"]["analysis_id"] = analysis["analysis_id"]
                    result["next_stage"] = {"stage": "release", "role": "gnu-radio-block-planner"}
                    result["verification_reuse"] = experiment.get("verification_reuse")
                    result["instruction"] = (
                        "The current original review approved offline experiment reuse (zero simulation rerun). "
                        "Current delivery was recompiled; report reuse explicitly along with the delivered "
                        "artifacts to the user first and end this turn; do NOT invoke gnu-radio-runner_run "
                        "until the user explicitly requests execution in a follow-up message."
                    )
            if stage == "experiment_execution" and route == "release":
                result["instruction"] = (
                    "Offline experiment validation passed and current delivery was compiled. "
                    "Report the validation results and delivered artifacts to the user first and end this turn; "
                    "do NOT invoke gnu-radio-runner_run until the user explicitly requests execution in a follow-up message."
                )
            if stage == "experiment_execution" and route == "blocked":
                blockage = document.get("blockage", {})
                reason = blockage.get("reason") or document["summary"]
                result["blockage"] = {
                    "stage": document["stage"],
                    "reason_code": blockage.get("reason_code"),
                    "reason": " ".join(reason.split())[:600],
                }
                result["instruction"] = (
                    "Read gnu-radio-dsp-experiment_analysis_get and any referenced "
                    "failure evidence. Explain the failed stage, cause, impact and "
                    "recovery options in your final chat reply, then end the turn."
                )
            if result.get("next_stage", {}).get("stage") == "release":
                # analysis_get already verified these reports, IDs and delivery.
                simulation = workflow.run_get()
                from gnu_radio_compile.compiler import GrcCompiler

                compilation = GrcCompiler(state_dir, workflow.task_id, index, environment).get()
                checks = simulation["prediction_checks"]
                result["artifact_refs"].update(
                    simulation_report_id=simulation["report_id"],
                    original_compile_report_id=compilation["report_id"],
                )
                result["delivery"] = {
                    "simulation": simulation["outcome"],
                    "predictions_passed": sum(c["passed"] for c in checks),
                    "predictions_total": len(checks),
                    "outputs": [{"asset_id": o["asset_id"], "bytes": o["bytes"],
                                 **({"case_id": o["case_id"]} if "case_id" in o else {}),
                                 "sample_count": o.get("metrics", {}).get("sample_count"),
                                 "sha256": o["sha256"]} for o in simulation["outputs"]],
                    "compile": compilation["outcome"],
                    "python_path": compilation["python_path"],
                    "python_sha256": compilation["python_sha256"],
                    "grc_path": compilation["grc_path"],
                    "grc_sha256": compilation["grc_sha256"],
                    "remaining_uncertainty": (analysis["document"] if (result.get("verification_reuse") or result.get("method_rerun")) else document)["remaining_uncertainty"],
                }
    except ExecutionCancelled:
        raise
    except (OSError, ValueError, KeyError) as error:
        result["error"] = str(error)[:240]
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--tool")
    parser.add_argument("--subagent")
    parser.add_argument("--stage", choices=[*STAGES, "diagnostic"])
    parser.add_argument("--goal", default="Complete the assigned stage.")
    parser.add_argument("--result-stage", choices=STAGES)
    parser.add_argument("--reviewer-session")
    args = parser.parse_args(argv)
    try:
        if not args.tool and not args.result_stage:
            print(json.dumps(advisory_stage_context(args.state_dir)))
            return 0

        from contextlib import nullcontext

        from gnu_radio_artifacts.attempts import execution_lease

        lease = (
            execution_lease(args.state_dir)
            if args.result_stage == "original_review"
            else nullcontext()
        )
        with lease, task_state_lock(args.state_dir):
            if args.result_stage:
                print(
                    json.dumps(
                        persisted_result(
                            args.state_dir, args.result_stage, args.reviewer_session
                        ),
                        separators=(",", ":"),
                    )
                )
                return 0
            if args.tool:
                require_tool_prerequisites(args.state_dir, args.tool, args.subagent)
            context = stage_context(args.state_dir)
            if args.tool == "task":
                from .reader import page_reader

                chosen = args.stage or context.get("phase")
                if chosen not in STAGES or STAGES[chosen][0] != args.subagent:
                    if args.stage and args.stage != "diagnostic":
                        raise ValueError("Chosen stage does not belong to this role")
                    chosen = "diagnostic"
                definition = assignment(chosen) if chosen != "diagnostic" else {
                    "role": args.subagent, "reader_scope": "task", "submit_tool": None}
                index = Path(".cache/gnu-radio-blocks/index.json")
                environment = Path(".cache/gnu-radio-environment/snapshot.json")
                reader = page_reader(
                    args.state_dir, definition["reader_scope"], index, environment, stage=chosen
                )
                context.update(phase=chosen, assignment=definition, handoff={
                    "artifact_task_id": args.state_dir.name, "stage": chosen,
                    "context_id": reader.context_id,
                    "artifact_refs": context.get("artifact_refs", {}),
                    "goal": " ".join(args.goal.split())[:240],
                })
        print(json.dumps(context))
        return 0
    except ExecutionCancelled as error:
        details = getattr(error, "details", None)
        print(
            json.dumps(
                {"error": type(error).__name__, "message": str(error), **(details or {})},
                separators=(",", ":"),
            ),
            file=sys.stderr,
        )
        return 130
    except (OSError, ValueError, KeyError) as error:
        details = getattr(error, "details", None)
        print(
            json.dumps({"message": str(error), **details}, separators=(",", ":"))
            if details else str(error), file=sys.stderr
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
