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

from gnu_radio_flowgraph_ir.current import POINTERS, read_active_ir, task_state_lock

from .stages import STAGES, assignment

PLANNING_INSTRUCTION = (
    "No active IR has been recorded. Start planning from trusted TaskSpec: scan the "
    "environment, describe selected blocks, clarify requirements and emit a complete IR. "
    "Do not probe review/downstream tools or delegate before a valid emit. "
    "Missing required hardware is blocked."
)


def stage_context(state_dir: Path, *, verify_evidence=False) -> dict:
    active = read_active_ir(state_dir)
    if active is None:
        return {
            "stage": "planning",
            "active_ir": None,
            "recorded": [],
            "instruction": PLANNING_INSTRUCTION,
        }
    values = {
        key: json.loads((state_dir / filename).read_text())
        for key, filename in POINTERS.items()
        if (state_dir / filename).is_file()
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
        if "core" not in values or verdict("core_review") == "revise_analyst":
            phase = "core_selection"
            agent = STAGES[phase][0]
            feedback = values.get("core_review")
        elif "core_review" not in values:
            phase = "core_review"
            agent = STAGES[phase][0]
        elif verdict("core_review") in {"blocked", "revise_planner"}:
            phase, agent = verdict("core_review"), None
            feedback = values["core_review"]
        elif (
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
                "core",
                "core_review",
                "core_review_id",
                "approved",
                "gnu-radio-dsp-experiment_core_review",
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
                reader = load_reader(
                    state_dir,
                    review_scope,
                    Path(".cache/gnu-radio-blocks/index.json"),
                    Path(".cache/gnu-radio-environment/snapshot.json"),
                )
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
        ("core", "core_id"),
        ("core_review", "core_review_id"),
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
        "stage": "original_review" if "clearance" not in values else "downstream",
        "phase": phase,
        "active_ir": active,
        "recorded": list(values),
        "artifact_refs": references,
        "assignment": definition,
        "handoff": handoff,
        "feedback": feedback.get("document", feedback) if feedback else None,
        "instruction": f"Stage={phase}; delegate={agent or 'Planner'}; refs={json.dumps(references, separators=(',', ':'))}. Reuse the current IR; do not regenerate without a proven fault or changed request. Missing downstream artifacts are expected. Persisted results govern routing; execution approval is unchanged.",
    }


def require_tool_prerequisites(state_dir: Path, tool: str, subagent: str | None = None):
    review = tool.startswith("gnu-radio-dsp-review_")
    experiment = tool.startswith("gnu-radio-dsp-experiment_")
    runtime = tool.startswith(
        ("gnu-radio-compile_", "gnu-radio-simulation_", "gnu-radio-grc_")
    )
    delegate = tool == "task" and subagent in {"dsp-reviewer", "simulation-analyst"}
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

    if tool == "gnu-radio-dsp-review_get":
        require(POINTERS["original_review"], "obtain the original review first")
    if (
        experiment
        or runtime
        or tool == "gnu-radio-dsp-review_resolve"
        or (delegate and subagent == "simulation-analyst")
    ):
        require(
            POINTERS["clearance"], "obtain current original Reviewer clearance first"
        )
    if not experiment:
        return
    action = tool.removeprefix("gnu-radio-dsp-experiment_")
    if action == "core_review":
        require(POINTERS["core"], "record the DSP core selection first")
    if action == "submit":
        require(POINTERS["core"], "record the DSP core selection first")
        require(POINTERS["core_review"], "obtain independent core review first")
        core_review = json.loads((state_dir / POINTERS["core_review"]).read_text())
        if core_review["document"]["verdict"] != "approved":
            raise ValueError(f"{tool} is unavailable: core review must be approved")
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
        require(POINTERS["experiment"], "record a DSP experiment first")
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
        base = Path("dsp-experiments") / experiment_id
        require(
            str(base / "compilation/report.json"),
            "compile the current experiment first",
        )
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
                    "core_selection": workflow.core,
                    "core_review": workflow.core_review_artifact,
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
                review_id = refs.get("core_review_id", refs.get("review_id"))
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
            if stage == "core_selection":
                route = "awaiting_core_review"
            elif stage == "experiment_design":
                route = "awaiting_experiment_review"
            result.update(status="recorded", artifact_refs=refs, route=route)
            if stage == "experiment_execution" and route == "release":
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
                                 "sample_count": o.get("metrics", {}).get("sample_count"),
                                 "sha256": o["sha256"]} for o in simulation["outputs"]],
                    "compile": compilation["outcome"],
                    "python_path": compilation["python_path"],
                    "python_sha256": compilation["python_sha256"],
                    "grc_path": compilation["grc_path"],
                    "grc_sha256": compilation["grc_sha256"],
                    "remaining_uncertainty": document["remaining_uncertainty"],
                }
    except (OSError, ValueError, KeyError) as error:
        result["error"] = str(error)[:240]
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--tool")
    parser.add_argument("--subagent")
    parser.add_argument("--goal", default="Complete the assigned stage.")
    parser.add_argument("--result-stage", choices=STAGES)
    parser.add_argument("--reviewer-session")
    args = parser.parse_args(argv)
    try:
        with task_state_lock(args.state_dir):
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
            context = stage_context(args.state_dir, verify_evidence=args.tool == "task")
            if args.tool == "task" and context.get("handoff"):
                from .reader import page_reader

                reader = page_reader(
                    args.state_dir,
                    context["assignment"]["reader_scope"],
                    Path(".cache/gnu-radio-blocks/index.json"),
                    Path(".cache/gnu-radio-environment/snapshot.json"),
                    stage=context["phase"],
                )
                context["handoff"].update(
                    context_id=reader.context_id, goal=" ".join(args.goal.split())[:240]
                )
        print(json.dumps(context))
        return 0
    except (OSError, ValueError, KeyError) as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
