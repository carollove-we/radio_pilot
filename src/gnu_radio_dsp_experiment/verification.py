"""Experiment evidence has an applicability scope; task epochs authorize edits.

Only an independent original review may apply old evidence to a new IR. The
experiment's reviewed scope and deterministic dependencies cannot be expanded by
that decision. Frozen source reports and read receipts are never rewritten.
"""

import copy
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from gnu_radio_artifacts import content_id, read_object
from gnu_radio_flowgraph_ir.current import task_binding
from gnu_radio_flowgraph_ir.embedded import EPB_ID, resolve_embedded_parameters
from gnu_radio_flowgraph_ir.paths import absolute_path
from gnu_radio_flowgraph_ir.validator import FlowgraphReferenceValidator
from gnu_radio_review.evidence import EvidenceReader, digest
from gnu_radio_validation import file_digest


class RevalidationRequired(ValueError):
    """Evidence is intact but no longer applies to the current design/runtime."""


def _resolved(value, variables):
    if value.get("kind") == "variable_ref":
        variable = variables[value["variable_id"]]
        return {
            "kind": "literal",
            "value_type": variable["value_type"],
            "value": variable["value"],
        }
    return copy.deepcopy(value)


def subject(original, scope, index, environment, dependencies):
    """Conservative full-design basis with reviewed hardware-control exclusions."""
    blocks = {b["id"]: b for b in index["blocks"]}
    variables = {v["id"]: v for v in original["variables"]}
    assets = {a["id"]: a for a in original["assets"]}
    nodes = {n["id"]: n for n in original["nodes"]}
    ignored = set()
    for control in (scope or {}).get("unverified_controls", []):
        key = control["node_id"], control["parameter_id"]
        node = nodes.get(key[0], {})
        definition = blocks.get(node.get("block_id"), {})
        hardware = definition.get("semantics", {}).get("hardware_related")
        if (
            key in ignored
            or node.get("block_id") == EPB_ID
            or not hardware
            or key[1] not in node.get("parameters", {})
        ):
            raise ValueError(
                "verification scope may exclude only existing native hardware controls, never DSP/EPB parameters"
            )
        ignored.add(key)
    normalized = []
    for node in original["nodes"]:
        parameters = node["parameters"]
        if node["block_id"] == EPB_ID:
            parameters = resolve_embedded_parameters(node, variables, assets)
        item = {
            "id": node["id"],
            "block_id": node["block_id"],
            "parameters": {
                name: _resolved(value, variables)
                for name, value in parameters.items()
                if (node["id"], name) not in ignored
            },
        }
        if node.get("embedded_python"):
            item["embedded_python"] = node["embedded_python"]
        if node.get("original_epb"):
            item["original_epb"] = node["original_epb"]
        normalized.append(item)
    definitions = {}
    for name in {n["block_id"] for n in original["nodes"]} - {EPB_ID}:
        block = blocks[name]
        source = Path(block.get("source", ""))
        definitions[name] = (
            file_digest(source) if source.is_file() else content_id("block", block)
        )
    interfaces = []
    if ignored:
        from gnu_radio_hardware.configuration import requests

        devices, errors = requests(original, index, environment, for_review=True)
        if errors or {node for node, _ in ignored} - {
            device["node_id"] for device in devices
        }:
            raise ValueError(
                "unverified controls require a known hardware stream interface"
            )
        # Tuning controls may be outside an offline claim. The sample clock,
        # channels and stream representation remain part of every such claim.
        interfaces = [
            {
                key: device.get(key)
                for key in (
                    "node_id",
                    "direction",
                    "channels",
                    "sample_rate_hz",
                    "cpu_format",
                )
            }
            for device in devices
        ]
    declared = []
    for asset in original["assets"]:
        value = copy.deepcopy(asset)
        if asset["direction"] == "input":
            path = absolute_path(asset["path"])
            value["sha256"] = (
                file_digest(path) if path.is_file() else asset.get("sha256")
            )
        declared.append(value)
    basis = {
        "nodes": normalized,
        "connections": original["connections"],
        "assets": declared,
        "target": original["target"],
        "hardware_binding": original.get("hardware_binding"),
        "ports": FlowgraphReferenceValidator().resolve_ports(original, index),
        "block_definitions": definitions,
        "gnuradio_version": environment.get("gnuradio_version"),
        "hardware_interfaces": interfaces,
        "execution_dependencies": dependencies,
        "verification_scope": scope,
    }
    return content_id("verification-subject", basis)


def execution_basis(graph, document, dependencies, index):
    graph = copy.deepcopy(graph)
    graph.pop("artifact", None)
    for name in ("intent", "assumptions", "validation", "lineage"):
        graph.pop(name, None)
    for node in graph["nodes"]:
        node.pop("description", None)
    selected = {node["block_id"] for node in graph["nodes"]} - {EPB_ID}
    templates = {}
    for block in index["blocks"]:
        if block["id"] in selected:
            path = Path(block.get("source", ""))
            templates[block["id"]] = (
                file_digest(path) if path.is_file() else content_id("block", block)
            )
    return content_id(
        "experiment-execution",
        {
            "graph": graph,
            "block_templates": templates,
            "fixtures": document["simulation_plan"]["fixtures"],
            "dependencies": dependencies,
        },
    )


def _context(state, review_id):
    proof = read_object(state / "review-evidence" / "approvals" / f"{review_id}.json")
    content = read_object(
        state / "review-evidence" / "contexts" / f"{proof['context_id']}.json"
    )["content"]
    if digest(content) != proof["context_id"]:
        raise ValueError("frozen review context was modified")
    return proof, content


def frozen_reader(state, review_id):
    proof, content = _context(state, review_id)
    reader = EvidenceReader(
        state, proof["scope"], content, content["task_spec"], assembled=True
    )
    snapshot = read_object(
        state / "review-evidence" / "contexts" / f"{proof['context_id']}.json"
    )
    saved = snapshot.get("approvals", {}).get(review_id)
    if saved:
        record = saved["read_record"]
        valid = (
            saved["proof"] == proof
            and record.get("session_id") == proof["reviewer_session_id"]
            and record.get("receipt") == proof["evidence_receipt"]
            and reader.coverage(record)["complete"]
            and proof["reviewer_session_id"]
            != content["task_spec"]["source_session_id"]
        )
    else:
        valid = reader.covered(review_id)
    if not valid:
        raise ValueError(
            "source experiment lacks a complete independent review receipt"
        )
    return FrozenApproval(reader.context_id, reader.content, review_id)


@dataclass(frozen=True)
class FrozenApproval:
    context_id: str
    content: dict
    review_id: str

    def covered(self, review_id):
        return review_id == self.review_id


def _expand(content):
    def visit(value, stack=()):
        if isinstance(value, dict):
            if set(value) == {"$ref"} and value["$ref"].startswith("#/definitions/"):
                key = value["$ref"].split("/")[-1]
                if key in stack:
                    raise ValueError("cyclic frozen evidence reference")
                return visit(content["definitions"][key], (*stack, key))
            return {key: visit(item, stack) for key, item in value.items()}
        return (
            [visit(item, stack) for item in value] if isinstance(value, list) else value
        )

    return visit(content)


def source_workflow(workflow, reference):
    reader = frozen_reader(workflow.state_dir, reference["review_id"])
    if reader.context_id != reference["context_id"]:
        raise ValueError("source review context identity changed")
    content = _expand(reader.content)
    artifact = content["experiment"]
    artifact["document"]["simulation_flowgraph"] = content["simulation_graph"]
    from gnu_radio_review.task_spec import TaskSpecStore

    current_spec = TaskSpecStore().load(workflow.state_dir)
    if any(
        content["task_spec"].get(key) != current_spec.get(key)
        for key in ("task_id", "source_session_id")
    ):
        raise ValueError(
            "execution evidence cannot be reused across session/task identities"
        )
    if artifact["artifact"]["experiment_id"] != reference["experiment_id"]:
        raise ValueError("source experiment identity changed")
    from .workflow import DspExperimentWorkflow

    source = DspExperimentWorkflow(
        workflow.state_dir, workflow.task_id, workflow.block_index, workflow.environment
    )
    source._evidence_artifact = artifact
    source._evidence_review_id = reference["review_id"]
    if getattr(workflow, "_verification_original", None):
        source._verification_original = workflow._verification_original
        source.original = lambda: source._verification_original
    return source


def current_application(workflow, artifact, original=None, clearance=None):
    if original is None:
        original, clearance, _, _ = workflow.original()
    current = task_binding(workflow.state_dir)
    origin = artifact["artifact"].get("task_binding")
    if (
        artifact["document"]["flowgraph_ir_id"] == original["artifact"]["ir_id"]
        and origin == current
        and artifact["artifact"]["original_clearance_id"]
        == clearance["artifact"]["clearance_id"]
    ):
        return False
    if (
        not origin
        or not current
        or any(origin[k] != current[k] for k in ("session_id", "task_id"))
    ):
        raise ValueError("experiment cannot be reused across session/task identities")
    if origin["epoch"] > current["epoch"]:
        raise ValueError("experiment origin is newer than the current task epoch")
    if artifact["document"]["simulation_plan"].get("fresh_execution_required"):
        raise RevalidationRequired(
            "prospective verification requires a fresh execution"
        )
    action = clearance.get("experiment_action", {})
    if (
        action.get("decision") != "reuse"
        or action.get("experiment_id") != artifact["artifact"]["experiment_id"]
    ):
        raise RevalidationRequired(
            "current original review must explicitly approve experiment reuse"
        )
    from gnu_radio_environment.snapshots import load_snapshot

    index = read_object(workflow.block_index)
    environment = load_snapshot(
        workflow.environment, original["provenance"]["environment_snapshot_id"]
    )
    expected = subject(
        original,
        artifact["document"].get("verification_scope"),
        index,
        environment,
        workflow.execution_dependencies(),
    )
    if (
        not artifact["document"].get("verification_scope")
        or artifact["artifact"].get("verification", {}).get("subject_id") != expected
    ):
        raise RevalidationRequired(
            "current design is outside the reviewed experiment scope; revalidate the experiment"
        )
    return True


def candidate(state, original, index, environment, dependencies, workflow=None):
    path = state / "dsp-experiment.json"
    if not path.is_file():
        return None
    artifact = read_object(path)
    identity = artifact["artifact"]["experiment_id"]
    base = state / "dsp-experiments" / identity
    info = {
        "experiment_id": identity,
        "source_flowgraph_ir_id": artifact["document"]["flowgraph_ir_id"],
        "verification_scope": artifact["document"].get("verification_scope"),
        "eligible": False,
    }
    try:
        origin, current = artifact["artifact"].get("task_binding"), task_binding(state)
        if origin != current and (
            not origin
            or not current
            or any(origin[k] != current[k] for k in ("session_id", "task_id"))
            or origin["epoch"] > current["epoch"]
        ):
            raise ValueError(
                "source experiment does not belong to this task generation"
            )
        review = read_object(state / "dsp-experiment-review.json")
        report = read_object(base / "simulation" / "report.json")
        analysis = read_object(state / "dsp-analysis.json")
        if artifact["document"]["simulation_plan"].get("fresh_execution_required"):
            raise ValueError("prospective verification requires a fresh execution")
        expected = subject(
            original, info["verification_scope"], index, environment, dependencies
        )
        if (
            not info["verification_scope"]
            or artifact["artifact"].get("verification", {}).get("subject_id")
            != expected
        ):
            raise ValueError(
                "tested design dependencies changed or no approved verification scope exists"
            )
        if (
            review["document"]["experiment_id"] != identity
            or review["document"]["verdict"] != "approved"
            or report["outcome"] != "passed"
            or analysis["document"]["route"] != "release"
        ):
            raise ValueError(
                "reusing a design requires a completed, passing and released experiment"
            )
        frozen_reader(state, review["review_id"])
        if workflow is not None:
            from .workflow import DspExperimentWorkflow

            source = DspExperimentWorkflow(
                state, state.name, workflow.block_index, workflow.environment
            )
            source._evidence_artifact = artifact
            source._evidence_review_id = review["review_id"]
            source._verification_original = (
                original,
                {
                    "artifact": {
                        "clearance_id": artifact["artifact"]["original_clearance_id"]
                    }
                },
                index,
                environment,
            )
            source.original = lambda: source._verification_original
            verified = source.run_get()
            if verified["report_id"] != report["report_id"] or analysis[
                "analysis_id"
            ] != content_id("dsp-analysis", analysis["document"]):
                raise ValueError("retained simulation or analysis was modified")
            history = base / "analyses" / f"{analysis['analysis_id']}.json"
            if (
                read_object(history) != analysis
                or analysis["document"]["simulation_report_id"] != report["report_id"]
            ):
                raise ValueError(
                    "retained release does not match the passing simulation"
                )
        info.update(
            eligible=True,
            experiment_review_id=review["review_id"],
            simulation_report_id=report["report_id"],
            source_task_binding=artifact["artifact"].get("task_binding"),
        )
    except (OSError, ValueError, KeyError) as error:
        info["reason"] = str(error)
    return info


def attach_candidate(state, context, index, environment, dependencies, workflow=None):
    """A first review's applicability evidence stays frozen across test-only edits."""
    for name, field in (
        ("dsp-review.json", "artifact"),
        ("reviewer-clearance.json", None),
    ):
        path = state / name
        if not path.is_file():
            continue
        review = read_object(path)
        if review.get("review_state_id") == context["review_state_id"]:
            try:
                _, prior = _context(
                    state, review[field]["review_id"] if field else review["review_id"]
                )
                if "verification_candidate" in prior:
                    context["verification_candidate"] = _expand(prior)[
                        "verification_candidate"
                    ]
                return
            except (OSError, ValueError, KeyError):
                pass
    available = candidate(
        state, context["flowgraph_ir"], index, environment, dependencies, workflow
    )
    if available is not None:
        context["verification_candidate"] = available


def review_candidate(state, context, index_path, environment_path):
    from gnu_radio_environment.snapshots import load_snapshot

    from .workflow import DspExperimentWorkflow

    workflow = DspExperimentWorkflow(state, state.name, index_path, environment_path)
    environment = load_snapshot(environment_path, context["environment_snapshot_id"])
    attach_candidate(
        state,
        context,
        read_object(index_path),
        environment,
        workflow.execution_dependencies(),
        workflow,
    )


def validate_action(state, context, action):
    if action.get("decision") != "reuse":
        return
    available = context.get("verification_candidate") or {}
    if not available.get("eligible") or available.get("experiment_id") != action.get(
        "experiment_id"
    ):
        raise ValueError(
            "experiment reuse is outside its reviewed scope or lacks passing evidence; choose revalidate"
        )


def refresh_delivery(state, index, environment):
    """The new first review authorizes applicability; compile the current IR."""
    from .workflow import DspExperimentWorkflow

    workflow = DspExperimentWorkflow(state, state.name, index, environment)
    artifact = workflow.experiment()
    if not artifact.get("verification_reuse"):
        return None
    workflow.run_get()  # Verify actual retained captures, metrics and source logs.
    return workflow.finalize()


def execution_source(workflow, current, document, graph):
    if (
        not current
        or document["simulation_plan"].get("fresh_execution_required")
        or current["document"]["simulation_plan"].get("fresh_execution_required")
    ):
        return None
    metadata = current["artifact"].get("verification", {})
    if metadata.get("execution_id") != execution_basis(
        graph,
        document,
        workflow.execution_dependencies(),
        read_object(workflow.block_index),
    ):
        return None
    try:
        identity = current["artifact"]["experiment_id"]
        reference = current["artifact"].get("execution_source")
        if reference is None:
            review = read_object(workflow.state_dir / "dsp-experiment-review.json")
            proof, _ = _context(workflow.state_dir, review["review_id"])
            report = read_object(
                workflow.experiment_directory(current) / "simulation" / "report.json"
            )
            reference = {
                "experiment_id": identity,
                "review_id": review["review_id"],
                "context_id": proof["context_id"],
                "report_id": report["report_id"],
            }
        source = source_workflow(workflow, reference)
        report = source.run_get()
        if (
            report["runtime"]["exit_code"] != 0
            or report["runtime"]["timed_out"]
            or any(not o.get("bytes") for o in report["outputs"])
        ):
            return None
        if report["report_id"] != reference["report_id"]:
            raise ValueError("source simulation report changed")
        return reference
    except (OSError, ValueError, KeyError):
        return None


def reassess(workflow, experiment, review, compilation, inputs, outputs, stage):
    """Derive new observations/judgement from verified old captures, explicitly."""
    from gnu_radio_artifacts import utc_now
    from gnu_radio_artifacts.attempts import (
        attempt_workspace,
        new_attempt,
        publish_attempt,
    )
    from gnu_radio_artifacts.storage import write_immutable

    from .measurements import measure_program
    from .workflow import _capture_contract, _prediction_checks, _simulation_outcome

    source = source_workflow(workflow, experiment["artifact"]["execution_source"])
    report = source.run_get()
    from gnu_radio_artifacts.attempts import attempt_directory

    source_dir = attempt_directory(
        source.experiment_directory(source.experiment()) / "simulation", report
    )
    attempt_id, destination = new_attempt(stage)
    with attempt_workspace(
        destination, prefix=".reassess-", state=workflow.state_dir
    ) as temporary:
        folder = Path(temporary)
        observed = copy.deepcopy(report["outputs"])
        for item in observed:
            target = folder / item["runtime_path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            # Measurements receive a private copy so a faulty method cannot
            # corrupt the approved source capture through a hard link.
            shutil.copyfile(absolute_path(item["artifact"]), target)
            item["artifact"] = str(destination / item["runtime_path"])
        shutil.copyfile(source_dir / "runtime.log", folder / "runtime.log")
        plan = experiment["document"]["simulation_plan"]
        same_measurement = plan.get("measurement_program") == source.experiment()[
            "document"
        ]["simulation_plan"].get("measurement_program")
        if same_measurement:
            measurement = report.get("measurement")
            if (source_dir / "measurement").exists():
                shutil.copytree(source_dir / "measurement", folder / "measurement")
        else:
            metrics, measurement = measure_program(
                plan, _capture_contract(outputs), folder
            )
            for item in observed:
                item.pop("measurement_error", None)
                item["metrics"] = metrics.get(item["asset_id"], {})
                if measurement["status"] != "passed":
                    item["measurement_error"] = measurement["error"]
        for item in observed:
            if file_digest(folder / item["runtime_path"]) != item["sha256"]:
                error = ValueError("measurement program changed captured output")
                error.details = {
                    "failure_code": "MEASUREMENT_CAPTURE_CHANGED",
                    "failure_owner": "analyst",
                    "operation": "measurement",
                }
                raise error
        checks = _prediction_checks(plan, observed)
        value = {
            "schema_version": "dsp-simulation-run/v1",
            "task_id": workflow.task_id,
            "attempt_id": attempt_id,
            "experiment_id": experiment["artifact"]["experiment_id"],
            "experiment_review_id": review["review_id"],
            "compile_report_id": compilation["report_id"],
            "inputs": inputs,
            "outputs": observed,
            "runtime": report["runtime"],
            "prediction_checks": checks,
            "measurement": measurement,
            "outcome": _simulation_outcome(report["runtime"], observed, checks),
            "execution_reuse": {
                **experiment["artifact"]["execution_source"],
                "mode": "rejudged" if same_measurement else "remeasured",
            },
            "recorded_at": utc_now(),
        }
        value["report_id"] = content_id("dsp-simulation-report", value)
        write_immutable(folder / "report.json", value)
        os.replace(folder, destination)
    publish_attempt(stage, value)
    return value
