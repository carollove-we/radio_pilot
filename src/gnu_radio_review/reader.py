"""Compose stage evidence and serve it through the transport protocol.

Only this composition layer knows about workflow objects. The evidence ledger
and approval protocol do not construct workflows or schedule agents.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path

from gnu_radio_artifacts.storage import write_pointer
from gnu_radio_environment.snapshots import load_snapshot
from gnu_radio_validation import read_json, validated

from .evidence import EvidenceError, EvidenceReader, _complete_sources, digest, encoded


def conversation_evidence(state_dir: Path) -> dict:
    from .reads import save_item
    from .task_spec import TaskSpecStore

    conversation = TaskSpecStore().conversation(state_dir)
    recent = {**conversation, "messages": conversation["messages"][-20:],
              "clarifications": conversation.get("clarifications", [])[-10:],
              "event_order": conversation.get("event_order", [])[-30:]}
    return {
        "conversation": recent,
        "available_requirement_sources": TaskSpecStore.source_catalog(recent),
        "full_conversation_ref": {"artifact_id": save_item(state_dir, {
            **conversation, "available_requirement_sources": TaskSpecStore.source_catalog(conversation),
        })},
    }


def load_reader(
    state_dir: Path,
    scope: str,
    index: Path,
    environment: Path,
    stage: str | None = None,
) -> EvidenceReader:
    from .task_spec import TaskSpecStore

    if scope not in {"task", "original", "experiment"}:
        raise ValueError("Unknown evidence scope")
    spec = TaskSpecStore().load(state_dir)
    if scope == "task":
        from .planner_stage import stage_context

        workflow = stage_context(state_dir)
        from gnu_radio_flowgraph_ir.current import POINTERS
        diagnostic = {}
        for kind, filename in POINTERS.items():
            if kind in {"experiment", "experiment_review", "analysis"} and not workflow.get("current_experiment_id"):
                continue
            path = state_dir / filename
            if path.exists():
                try:
                    diagnostic[filename] = read_json(path)
                except (OSError, ValueError) as error:
                    diagnostic[filename] = {"unavailable": str(error)}
        experiment = diagnostic.get("dsp-experiment.json", {}).get("artifact", {}).get("experiment_id")
        if isinstance(experiment, str) and re.fullmatch(r"dsp-experiment-[0-9a-f]{16}", experiment):
            for name in ("compilation", "simulation"):
                path = state_dir / "dsp-experiments" / experiment / name / "report.json"
                if path.exists():
                    try:
                        diagnostic[name] = read_json(path)
                    except (OSError, ValueError) as error:
                        diagnostic[name] = {"unavailable": str(error)}
        context = {
            "diagnostic_artifacts": diagnostic,
            **conversation_evidence(state_dir),
            "workflow": {
                k: v
                for k, v in workflow.items()
                if k not in {"instruction", "active_ir", "recorded", "handoff"}
            }
        }
        binding = workflow.get("task_binding")
        if binding:
            context["write_basis"] = {
                "expected_epoch": binding["epoch"], "expected_task_spec_id": spec["task_spec_id"],
                "expected_experiment_id": workflow.get("current_experiment_id") or workflow["artifact_refs"].get("experiment_id"),
            }
    elif scope == "original":
        from gnu_radio_flowgraph_ir.current import read_active_ir

        from .context import ReviewContextBuilder

        ir = read_json(state_dir / "flowgraph-ir.json")
        context = ReviewContextBuilder().build(
            ir,
            read_json(index),
            load_snapshot(environment, ir["provenance"]["environment_snapshot_id"]),
            spec,
            read_active_ir(state_dir),
        )
    else:
        from gnu_radio_dsp_experiment.workflow import DspExperimentWorkflow

        workflow = DspExperimentWorkflow(state_dir, spec["task_id"], index, environment)
        context = workflow.context()
    if scope == "original":
        from .workflow_control import recovery_evidence
        context.update(recovery_evidence(state_dir, scope))
        from gnu_radio_dsp_experiment.verification import review_candidate
        review_candidate(state_dir, context, index, environment)
    if stage == "experiment_design":
        from .planner_stage import stage_context

        current = stage_context(state_dir)
        if current.get("phase") == stage and current.get("feedback"):
            feedback = current["feedback"]
            context["revision"] = {
                k: v
                for k, v in feedback.items()
                if k in {"summary", "findings", "route", "stage", "self_check"}
            }
    if stage == "experiment_execution":
        experiment = context.get("experiment")
        if experiment:
            base = (
                state_dir / "dsp-experiments" / experiment["artifact"]["experiment_id"]
            )
            context["execution_evidence"] = {
                name: read_json(base / name / "report.json")
                for name in ("compilation", "simulation")
                if (base / name / "report.json").exists()
            }
            from gnu_radio_dsp_experiment.failures import current_failure, feedback
            failure = current_failure(state_dir)
            if failure:
                context["execution_failure"] = feedback(state_dir, failure)
    return EvidenceReader(state_dir, scope, context, spec, stage=stage)


@validated
def require_approval(
    state_dir: Path, scope: str, review_id: str, index: Path, environment: Path
) -> None:
    if scope == "experiment":
        from gnu_radio_dsp_experiment.workflow import DspExperimentWorkflow
        reader = DspExperimentWorkflow(state_dir, state_dir.name, index, environment).evidence_reader(scope)
    elif scope == "original":
        from gnu_radio_dsp_experiment.verification import OriginalApprovalReader
        reader = OriginalApprovalReader(state_dir, load_reader(state_dir, scope, index, environment))
    else:
        reader = load_reader(state_dir, scope, index, environment)
    if not reader.covered(review_id):
        raise EvidenceError(
            "current approval needs a complete-evidence review",
            scope=scope,
            review_id=review_id,
        )


def _pins(state_dir: Path, index: Path, environment: Path, dependencies=()) -> str:
    """Version only current inputs and the last assembly's actual dependencies."""
    from gnu_radio_flowgraph_ir.current import CURRENT_POINTERS
    from gnu_radio_validation import dependency_stamps

    source = Path(__file__).parent
    paths = {Path(p) for p in dependencies}
    paths.update(
        state_dir / name
        for name in (
            "task-spec.json",
            "task-epoch.json",
            "workflow-recovery.json",
            "active-ir.json",
            "flowgraph-ir.json",
            *CURRENT_POINTERS,
            "review-evidence/sources.json",
        )
    )
    paths.add(index)
    paths.update(
        source / name
        for name in (
            "evidence.py",
            "reader.py",
            "sources.py",
            "stages.py",
            "planner_stage.py",
            "context.py",
            "hardware.py",
            "workflow_control.py",
        )
    )
    paths.update(
        source.parent / name
        for name in (
            "gnu_radio_environment/snapshots.py",
            "gnu_radio_dsp_experiment/workflow.py",
            "gnu_radio_grc/emitter.py",
            "gnu_radio_grc/inspection.py",
            "gnu_radio_dsp_experiment/failures.py",
            "gnu_radio_hardware/capabilities.py",
            "gnu_radio_hardware/configuration.py",
            "gnu_radio_dsp_experiment/design.py",
            "gnu_radio_dsp_experiment/fixtures.py",
            "gnu_radio_dsp_experiment/burst.py",
            "gnu_radio_flowgraph_ir/file_formats.py",
            "gnu_radio_dsp_experiment/measurements.py",
            "gnu_radio_dsp_experiment/verification.py",
            "gnu_radio_grc/templates.py",
            "gnu_radio_validation/__init__.py",
        )
    )
    # Execution packages additionally include only the active attempt reports.
    experiment = state_dir / "dsp-experiment.json"
    if experiment.exists():
        identity = read_json(experiment).get("artifact", {}).get("experiment_id", "")
        if re.fullmatch(r"dsp-experiment-[0-9a-f]{16}", identity):
            paths.update(
                state_dir / "dsp-experiments" / identity / name
                for name in ("generation/report.json", "compilation/report.json", "simulation/report.json",
                             "execution-failure.json")
            )
    return digest([str(environment.absolute()), dependency_stamps(paths)])


@validated
def page_reader(
    state_dir: Path,
    scope: str | None,
    index: Path,
    environment: Path,
    context_id: str | None = None,
    *,
    stage: str | None = None,
) -> EvidenceReader:
    if context_id is not None and not re.fullmatch(r"[a-f0-9]{64}", context_id):
        raise EvidenceError("invalid context ID", scope=scope)
    if context_id is None and stage is None and scope != "task":
        stage = {
            "original": "original_review",
            "experiment": "experiment_review",
        }.get(scope)
    base = state_dir / "review-evidence" / "contexts"
    pointer = base / f"current-{stage or scope}.json"
    path = base / f"{context_id}.json" if context_id else pointer
    cached = read_json(path) if path.exists() else {}
    dependencies = cached.get("dependencies", [])
    if scope == "task" or cached.get("content", {}).get("scope") == "task":
        dependencies = [*dependencies, str(state_dir / "conversation.json")]
    pins = _pins(state_dir, index, environment, dependencies)
    if context_id and cached.get("content"):
        if digest(cached["content"]) != context_id:
            raise EvidenceError("cached context content changed", scope=scope)
        assigned = cached["content"]["scope"]
        if scope is not None and scope != assigned:
            raise EvidenceError(
                "Use the scope bound to this context_id; keep its ID unchanged",
                scope=assigned,
                current_context_id=context_id,
                retry_with={"task_id": state_dir.name, "context_id": context_id},
            )
        scope = assigned
    if scope is None:
        raise EvidenceError("Provide a known context_id or an explicit scope")
    if scope not in {"task", "original", "experiment"}:
        raise EvidenceError("Unknown evidence scope", scope=scope)
    if (
        cached.get("pins") == pins
        and cached.get("content", {}).get("scope") == scope
        and cached.get("context_id")
    ):
        if digest(cached["content"]) != cached["context_id"]:
            raise EvidenceError("cached context content changed", scope=scope)
        reader = EvidenceReader(
            state_dir,
            scope,
            cached["content"],
            cached["content"]["task_spec"],
            assembled=True,
        )
    else:
        from gnu_radio_validation import capture_dependencies

        with capture_dependencies() as observed:
            reader = load_reader(
                state_dir,
                scope,
                index,
                environment,
                stage=stage
                or (
                    cached.get("content", {}).get("stage") if scope != "task" else None
                ),
            )
        dependencies = sorted(str(p) for p in observed)
        if scope == "task":
            dependencies = [*dependencies, str(state_dir / "conversation.json")]
        pins = _pins(state_dir, index, environment, dependencies)
    if cached.get("pins") != pins or not cached.get("context_id"):
        value = {
            "pins": pins,
            "dependencies": dependencies,
            "context_id": reader.context_id,
            "content": reader.content,
        }
        from .evidence import save_context
        save_context(state_dir, reader.context_id, value)
        write_pointer(
            base / f"current-{reader.stage if scope != 'task' else 'task'}.json", value
        )
    if context_id and reader.context_id != context_id:
        raise EvidenceError(
            "context inputs changed; reload context",
            scope=scope,
            current_context_id=reader.context_id,
            retry_with={"task_id": state_dir.name, "context_id": reader.context_id},
        )
    return reader


def main(argv=None):
    import argparse
    import sys

    from gnu_radio_flowgraph_ir.current import task_state_lock

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--scope", choices=("task", "original", "experiment"))
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--agent", required=True)
    parser.add_argument("--context-id")
    parser.add_argument("--cursor")
    parser.add_argument("--artifact-id")
    parser.add_argument("--reread", action="store_true")
    parser.add_argument("--block-id")
    parser.add_argument("--source-url")
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--timeout", type=int, default=30)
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
        with task_state_lock(args.state_dir):
            from .reads import load_item, read_item

            if (
                args.source_url
                or args.block_id
                or (args.artifact_id and not args.context_id)
            ):
                metadata = {}
                if args.source_url:
                    from .sources import fetch_source, source_evidence

                    # Bind to this session's actual last-read scope, never Planner prose.
                    scope = "task"
                    candidates = []
                    for candidate in ("original", "experiment"):
                        key = hashlib.sha256(args.session_id.encode()).hexdigest()
                        p = (
                            args.state_dir
                            / "review-evidence"
                            / key
                            / f"{candidate}.json"
                        )
                        if p.exists():
                            candidates.append((p.stat().st_mtime_ns, candidate))
                    if candidates:
                        scope = max(candidates)[1]
                    previous_sources = digest(source_evidence(args.state_dir, scope))
                    value = fetch_source(
                        args.state_dir,
                        scope,
                        args.source_url,
                        refresh=args.refresh,
                        timeout=args.timeout,
                    )
                    if (
                        scope != "task"
                        and digest(source_evidence(args.state_dir, scope))
                        != previous_sources
                    ):
                        updated = page_reader(
                            args.state_dir, scope, args.index, args.environment
                        )
                        metadata["context_update"] = {
                            "reason": "Evidence changed; read the updated stage before approval",
                            "read_with": {
                                "task_id": args.state_dir.name,
                                "context_id": updated.context_id,
                            },
                        }
                elif args.block_id:
                    # This read never scans/builds the catalog or refreshes environment.
                    blocks = read_json(args.index)["blocks"]
                    value = next((b for b in blocks if b["id"] == args.block_id), None)
                    if value is None:
                        raise EvidenceError("unknown block ID", block_id=args.block_id)
                    value = copy.deepcopy(value)
                    _complete_sources(value)
                else:
                    value = load_item(args.state_dir, args.artifact_id)
                result = read_item(
                    args.state_dir,
                    args.session_id,
                    args.agent,
                    value,
                    reread=args.reread,
                    cursor=args.cursor,
                    metadata=metadata,
                )
                result["task_id"] = args.state_dir.name
                print(encoded(result).decode())
                return 0
            stage = None
            if args.scope == "task" and not (args.state_dir / "task-spec.json").exists():
                result = {
                    "task_id": args.state_dir.name, "scope": "task", "stage": "chat",
                    "task_spec": None,
                    **conversation_evidence(args.state_dir),
                    "instruction": "No design requirements exist. Answer ordinary questions directly. For the first flowgraph request, initialize the conversation's design using workflow_design_create. Copy exact source objects from available_requirement_sources; clarification references include the zero-based question index. Read full_conversation_ref for older sources.",
                }
                print(encoded(result).decode())
                return 0
            if not args.context_id and args.agent == "simulation-analyst":
                from .planner_stage import stage_context
                from .stages import STAGES

                phase = stage_context(args.state_dir).get("phase")
                if phase in STAGES and STAGES[phase][1] == args.scope:
                    stage = phase
            reader = page_reader(
                args.state_dir,
                args.scope,
                args.index,
                args.environment,
                args.context_id,
                stage=stage,
            )
            result = reader.read(
                args.session_id,
                args.agent,
                args.context_id,
                args.cursor,
                args.artifact_id,
                args.reread,
            )
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
        return 0
    except (OSError, ValueError, KeyError) as error:
        print(
            encoded({"message": str(error), **getattr(error, "details", {})}).decode(),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
