"""Explicit requirement updates and bounded recovery, with no execution side effects."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

from gnu_radio_artifacts import content_id, read_object
from gnu_radio_artifacts.attempts import execution_lease
from gnu_radio_artifacts.storage import write_immutable, write_pointer
from gnu_radio_flowgraph_ir.current import (
    read_active_ir,
    require_task_epoch,
    task_binding,
    task_state_lock,
)
from gnu_radio_validation import file_digest

from .task_spec import TaskSpecStore


def block(state):
    from gnu_radio_dsp_experiment.cases import read_current_experiment

    experiment = read_current_experiment(state)
    for filename, key, stage in (
        ("dsp-analysis.json", "analysis_id", "experiment_execution"),
        ("dsp-experiment-review.json", "review_id", "experiment_review"),
        ("dsp-review.json", "review_id", "original_review"),
    ):
        if stage != "original_review" and experiment is None:
            continue
        path = state / filename
        if path.exists():
            value = read_object(path)
            doc = value.get("document", value)
            if doc.get("route", doc.get("verdict")) == "blocked":
                return value.get(key, value.get("artifact", {}).get(key)), doc, stage
    raise ValueError("No current blocked report")


def verify_block(state, block_id, document):
    """Readable history and a current blocker are separate requirements."""
    from gnu_radio_artifact_schema.validator import validate_document
    from gnu_radio_flowgraph_ir import FlowgraphIrRecorder

    if block_id.startswith("dsp-analysis-"):
        filename, schema = "dsp-analysis.json", "dsp-analysis-v1.schema.json"
        history = (
            state
            / "dsp-experiments"
            / document["experiment_id"]
            / "analyses"
            / f"{block_id}.json"
        )
        expected = content_id("dsp-analysis", document)
    elif block_id.startswith("dsp-experiment-review-"):
        filename, schema = (
            "dsp-experiment-review.json",
            "dsp-experiment-review-v1.schema.json",
        )
        history = (
            state
            / "dsp-experiments"
            / document["experiment_id"]
            / "reviews"
            / f"{block_id}.json"
        )
        expected = content_id("dsp-experiment-review", document)
    else:
        filename, schema = "dsp-review.json", "dsp-review-v1.schema.json"
        history = state / "reviews" / f"{block_id}.json"
        expected = FlowgraphIrRecorder.content_id(
            read_object(state / filename), "dsp-review"
        )
    draft = {
        k: v for k, v in document.items() if k not in {"artifact", "review_state_id"}
    }
    validate_document(draft, schema, "blocked report")
    if block_id != expected or read_object(history) != read_object(state / filename):
        raise ValueError("Blocked report differs from immutable history")
    versions = identity(state)
    # A reused experiment keeps its source IR/epoch. An attributed execution
    # failure separately proves which current task generation actually failed.
    current_fault = False
    if filename == "dsp-analysis.json" and document.get("failure_id"):
        from gnu_radio_dsp_experiment.failures import execution_binding

        from .reads import load_item
        failure = load_item(state, document["failure_id"])
        current_fault = (
            failure.get("kind") == "experiment-execution-failure/v1"
            and failure.get("binding") == execution_binding(state)
        )
    if (
        "epoch" in versions
        and filename == "dsp-review.json"
        and (
            document.get("task_binding") != task_binding(state)
            or document.get("active_ir_epoch") != versions["epoch"]
        )
    ):
        raise ValueError("Blocked report refers to a stale design epoch")
    if not current_fault and document.get("flowgraph_ir_id") != versions["flowgraph_ir_id"]:
        raise ValueError("Blocked report refers to a stale original design")
    if (
        "experiment_id" in document
        and document["experiment_id"] != versions["experiment_id"]
    ):
        raise ValueError("Blocked report refers to a stale experiment")
    if (
        document.get("task_spec_id", versions["task_spec_id"])
        != versions["task_spec_id"]
    ):
        raise ValueError("Blocked report refers to stale requirements")
    if versions["experiment_id"]:
        experiment = read_object(state / "dsp-experiment.json")
        basis = experiment["document"]["simulation_plan"]["input_basis"]
        if not current_fault and basis["task_spec_id"] != versions["task_spec_id"]:
            raise ValueError("Blocked experiment refers to stale requirements")
        if (
            "epoch" in versions
            and not current_fault
            and experiment["artifact"].get("task_binding") != task_binding(state)
        ):
            raise ValueError("Blocked experiment refers to a stale design epoch")


def identity(state):
    from gnu_radio_dsp_experiment.cases import read_current_experiment

    spec = TaskSpecStore().load(state)
    active = read_active_ir(state)
    binding = task_binding(state)
    experiment = read_current_experiment(state)
    return {
        **({"epoch": binding["epoch"]} if binding is not None else {}),
        "task_spec_id": spec["task_spec_id"],
        "flowgraph_ir_id": active["flowgraph_ir_id"] if active else None,
        "experiment_id": experiment["artifact"]["experiment_id"] if experiment else None,
    }


def _recovery_matches(state, value, *, blocker=None, scope=None):
    current = identity(state)
    recorded = value.get("versions")
    if recorded == current:
        return True
    if "epoch" not in current or recorded != {k: v for k, v in current.items() if k != "epoch"}:
        return False

    # Older records can be retained as evidence if a verified dependency pins
    # the generation. The experiment ID includes its task binding.
    binding = task_binding(state)
    if current["experiment_id"]:
        experiment = read_object(state / "dsp-experiment.json")["artifact"]
        return experiment.get("task_binding") == binding
    if blocker is not None:
        return blocker.get("task_binding") == binding

    # With one retained original review, a later approval may have replaced
    # the blocker. Preserve its proof only if the recorded context included
    # this recovery and the current epoch.
    if scope != "original":
        return False
    review_path = state / "dsp-review.json"
    if not review_path.is_file():
        return False
    review = read_object(review_path)
    review_id = review.get("artifact", {}).get("review_id", "")
    if review.get("task_binding") != binding or not re.fullmatch(r"dsp-review-[0-9a-f]{16}", review_id):
        return False
    if review_id == value.get("block_id"):
        return True
    from gnu_radio_validation import read_json

    from .evidence import digest

    evidence = state / "review-evidence"
    proof_path = evidence / "approvals" / f"{review_id}.json"
    if not proof_path.is_file():
        return False
    context_id = read_json(proof_path).get("context_id", "")
    if not re.fullmatch(r"[0-9a-f]{64}", context_id):
        return False
    context_path = evidence / "contexts" / f"{context_id}.json"
    if not context_path.is_file():
        return False
    context = read_json(context_path).get("content", {})
    return (
        digest(context) == context_id
        and context.get("task_binding") == binding
        and context.get("recovery_evidence", {}).get("recovery_id") == value.get("recovery_id")
    )


def check_conditions(state, blockage):
    failures = []
    for condition in blockage.get("conditions", []):
        kind, value = condition["kind"], condition["value"]
        if kind == "executable":
            if shutil.which(value) is None:
                failures.append(f"Executable unavailable: {value}")
        elif kind == "file":
            from gnu_radio_flowgraph_ir.paths import absolute_path

            path = absolute_path(value)
            if not path.is_file() or (
                condition.get("sha256") and file_digest(path) != condition["sha256"]
            ):
                failures.append(f"Required file unavailable or changed: {value}")
        elif kind != "user_fact":
            failures.append(f"Unsupported recovery condition: {kind}")
    return failures


def recovery_phase(state):
    path = state / "workflow-recovery.json"
    if not path.exists():
        return None
    value = read_object(path)
    block_id, doc, _ = block(state)
    verify_block(state, block_id, doc)
    if value.get("block_id") != block_id or not _recovery_matches(state, value, blocker=doc):
        return None
    history = state / "recoveries" / f"{value['recovery_id']}.json"
    if (
        read_object(history) != value
        or content_id(
            "recovery", {k: v for k, v in value.items() if k != "recovery_id"}
        )
        != value["recovery_id"]
    ):
        raise ValueError("Recovery record differs from immutable history")
    if check_conditions(state, doc.get("blockage", {})):
        return None
    return value["resume_phase"]


def resume(
    state,
    expected_block_id,
    source_message_ids=None,
    *,
    expected_epoch=None,
    index,
    environment,
):
    require_task_epoch(state, expected_epoch)
    block_id, doc, phase = block(state)
    if block_id != expected_block_id:
        raise ValueError("Stale blocked report; read current status")
    verify_block(state, block_id, doc)
    versions = identity(state)
    conversation = TaskSpecStore().conversation(state)
    trusted = {m["message_id"] for m in conversation["messages"]}
    sources = source_message_ids or []
    if set(sources) - trusted:
        raise ValueError("Recovery source is not a trusted user message in this task")
    blockage = doc.get("blockage", {})
    failures = check_conditions(state, blockage)
    if failures:
        return {"status": "blocked", "reasons": failures, "retry": False}
    user_facts = any(c["kind"] == "user_fact" for c in blockage.get("conditions", []))
    if not blockage.get("conditions") or user_facts:
        # User facts require independent evaluation. A fresh control message is
        # evidence of a request, never proof that a physical condition is true.
        prior = set(doc.get("blockage", {}).get("observed_message_ids", [])) or {
            m["message_id"] for m in TaskSpecStore().load(state)["messages"]
        }
        if not set(sources) - prior:
            return {
                "status": "blocked",
                "reasons": ["Fresh trusted user evidence is required"],
                "retry": False,
            }
        phase = "original_review" if phase == "original_review" else "experiment_review"
    if phase == "experiment_execution":
        from gnu_radio_dsp_experiment.workflow import DspExperimentWorkflow

        workflow = DspExperimentWorkflow(state, state.name, index, environment)
        workflow._resuming = True
        try:
            workflow.approved(for_execution=True)
            base = workflow.experiment_directory(workflow.experiment())
            if (base / "compilation/report.json").exists():
                workflow.compile_get()
            if (base / "simulation/report.json").exists():
                workflow.run_get()
        except (OSError, ValueError, KeyError) as error:
            # Pick the earliest approval whose actual dependencies changed.
            phase = "original_review"
            try:
                workflow.original()
                if workflow.evidence_reader("original").covered(
                    workflow.original()[1]["review_id"]
                ):
                    phase = "experiment_review"
            except (OSError, ValueError, KeyError):
                pass
            reason = str(error)
        else:
            reason = "Current approvals and execution dependencies verified"
    else:
        reason = "Independent review required before execution"
    value = {
        "block_id": block_id,
        "versions": versions,
        "resume_phase": phase,
        "source_message_ids": sources,
        "reason": reason,
    }
    if phase == "experiment_execution" and doc.get("failure_id"):
        value["failure_id"] = doc["failure_id"]
    value["recovery_id"] = content_id("recovery", value)
    write_immutable(state / "recoveries" / f"{value['recovery_id']}.json", value)
    write_pointer(state / "workflow-recovery.json", value)
    return {
        "status": "resumable" if phase == "experiment_execution" else "needs_review",
        **value,
        "execution_authorized": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("status", "resume"))
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument(
        "--index", type=Path, default=Path(".cache/gnu-radio-blocks/index.json")
    )
    parser.add_argument(
        "--environment",
        type=Path,
        default=Path(".cache/gnu-radio-environment/snapshot.json"),
    )
    args = parser.parse_args(argv)
    try:
        if args.action == "status":
            from .planner_stage import stage_context

            print(json.dumps(stage_context(args.state_dir), ensure_ascii=False))
            return 0
        with (
            execution_lease(args.state_dir),
            task_state_lock(args.state_dir, blocking=False),
        ):
            document = json.load(sys.stdin)
            value = resume(
                args.state_dir, **document, index=args.index, environment=args.environment,
            )
        print(json.dumps(value, ensure_ascii=False))
        return 0
    except (OSError, ValueError, KeyError) as error:
        print(
            json.dumps({"status": "blocked", "error": str(error), "retry": False}),
            file=sys.stderr,
        )
        return 2


def recovery_evidence(state, scope):
    """Keep verified recovery sources in the review basis, including after approval."""
    path = state / "workflow-recovery.json"
    if not path.exists():
        return {}
    value = read_object(path)
    if value.get("resume_phase") not in {"original_review", "experiment_review"}:
        return {}
    expected_scope = (
        "original" if value.get("resume_phase") == "original_review" else "experiment"
    )
    if scope != expected_scope or not _recovery_matches(state, value, scope=scope):
        return {}
    identity_value = value.get("recovery_id", "")
    if (
        content_id("recovery", {k: v for k, v in value.items() if k != "recovery_id"})
        != identity_value
    ):
        raise ValueError("Recovery evidence content changed")
    history = state / "recoveries" / f"{identity_value}.json"
    if read_object(history) != value:
        raise ValueError("Recovery evidence differs from history")
    conversation = TaskSpecStore().conversation(state)
    selected = set(value["source_message_ids"])
    return {
        "recovery_evidence": {
            "block_id": value["block_id"],
            "recovery_id": identity_value,
            "reason": value["reason"],
            "trusted_user_messages": [
                m for m in conversation["messages"] if m["message_id"] in selected
            ],
            "instruction": "Independently evaluate these user facts; resume did not approve them or authorize execution.",
        }
    }


if __name__ == "__main__":
    raise SystemExit(main())
