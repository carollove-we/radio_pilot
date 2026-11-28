"""Experiment evidence has an applicability scope; task epochs authorize edits.

Only an independent original review may apply old evidence to a new IR. The
experiment's reviewed scope and deterministic dependencies cannot be expanded by
that decision. Frozen source reports and read receipts are never rewritten.
"""

from __future__ import annotations

import copy
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gnu_radio_artifacts import content_id, read_object
from gnu_radio_flowgraph_ir.current import task_binding
from gnu_radio_flowgraph_ir.embedded import EPB_ID, resolve_embedded_parameters
from gnu_radio_flowgraph_ir.paths import absolute_path, relative_path
from gnu_radio_flowgraph_ir.validator import FlowgraphReferenceValidator
from gnu_radio_review.evidence import EvidenceReader, digest
from gnu_radio_review.hardware import HARDWARE_PREFIXES
from gnu_radio_validation import file_digest

_HARDWARE_INTERFACE_KEYS = (
    "node_id",
    "direction",
    "channels",
    "sample_rate_hz",
    "cpu_format",
    "otw_format",
    "stream_args",
    "filter_source",
    "fpass_hz",
    "fstop_hz",
    "filter_path",
)


class RevalidationRequired(ValueError):
    """Evidence is intact but no longer applies to the current design/runtime."""


@dataclass(frozen=True)
class FrozenSource:
    """Explicit read-only handle to a frozen historical experiment and review."""

    artifact: dict[str, Any]
    review_id: str
    original: tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]] | None = None


@dataclass(frozen=True)
class FrozenApproval:
    """Verified read-only snapshot of an approved review context."""

    context_id: str
    content: dict[str, Any]
    review_id: str
    scope: str

    def covered(self, review_id: str) -> bool:
        return review_id == self.review_id


def _is_hardware_node(node: dict[str, Any], definition: dict[str, Any]) -> bool:
    block_id = node.get("block_id", "")
    return bool(
        definition.get("semantics", {}).get("hardware_related")
        or block_id.lower().startswith(tuple(HARDWARE_PREFIXES))
    )


def _resolved(value: dict[str, Any], variables: dict[str, Any]) -> dict[str, Any]:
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
        if (
            key in ignored
            or node.get("block_id") == EPB_ID
            or not _is_hardware_node(node, definition)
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
        # channels, stream representation, and hardware FIR/filter settings
        # remain part of every such claim.
        interfaces = [
            {key: device.get(key) for key in _HARDWARE_INTERFACE_KEYS if key in device}
            for device in devices
        ]

    declared = []
    for asset in original["assets"]:
        value = copy.deepcopy(asset)
        if asset["direction"] == "input":
            path = absolute_path(asset["path"])
            exists = path.is_file()
            value["file_exists"] = exists
            value["sha256"] = file_digest(path) if exists else asset.get("sha256")
        elif asset["direction"] == "output":
            # Offline simulation always redirects outputs to task-private paths;
            # output filename/directory changes are checked by original review
            # and delivery/Runner gates, while extension and format contracts
            # remain fingerprinted here.
            raw_path = value.pop("path", "")
            value["suffix"] = Path(raw_path).suffix.lower() if isinstance(raw_path, str) else ""
        declared.append(value)

    binding = original.get("hardware_binding")
    if isinstance(binding, dict):
        binding = {key: value for key, value in binding.items() if key != "notes"}

    basis = {
        "nodes": normalized,
        "connections": original["connections"],
        "assets": declared,
        "target": original["target"],
        "hardware_binding": binding,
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


def _load_snapshot(state: Path, review_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    proof = read_object(state / "review-evidence" / "approvals" / f"{review_id}.json")
    snapshot = read_object(
        state / "review-evidence" / "contexts" / f"{proof['context_id']}.json"
    )
    if digest(snapshot["content"]) != proof["context_id"]:
        raise ValueError("frozen review context was modified")
    return proof, snapshot


def frozen_reader(state: Path, review_id: str) -> FrozenApproval:
    proof, snapshot = _load_snapshot(state, review_id)
    content = snapshot["content"]
    reader = EvidenceReader(
        state, proof["scope"], content, content["task_spec"], assembled=True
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
            "source review lacks a complete independent review receipt"
        )
    return FrozenApproval(reader.context_id, reader.content, review_id, proof["scope"])


def _expand(content: dict[str, Any]) -> dict[str, Any]:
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


def _without_candidate(content: dict[str, Any]) -> dict[str, Any]:
    expanded = _expand(content)
    return {
        key: value
        for key, value in expanded.items()
        if key not in {"verification_candidate", "definitions"}
    }


def original_approval_covered(
    state: Path, review_id: str, live_reader: EvidenceReader
) -> bool:
    """Verify an original review approval even after downstream experiment edits."""
    if live_reader.covered(review_id):
        return True
    try:
        frozen = frozen_reader(state, review_id)
    except (OSError, ValueError, KeyError):
        return False
    if frozen.scope != "original":
        return False
    return _without_candidate(frozen.content) == _without_candidate(live_reader.content)


class OriginalApprovalReader:
    """Adapter around an original-scope EvidenceReader supporting frozen coverage."""

    def __init__(self, state: Path, live_reader: EvidenceReader):
        self._state = state
        self._live = live_reader
        self.context_id = live_reader.context_id
        self.content = live_reader.content

    def covered(self, review_id: str) -> bool:
        return original_approval_covered(self._state, review_id, self._live)

    def __getattr__(self, name: str):
        return getattr(self._live, name)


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

    inherited_original = (
        workflow.frozen_source.original if workflow.frozen_source else None
    )
    return DspExperimentWorkflow(
        workflow.state_dir,
        workflow.task_id,
        workflow.block_index,
        workflow.environment,
        frozen_source=FrozenSource(
            artifact=artifact,
            review_id=reference["review_id"],
            original=inherited_original,
        ),
    )


def current_delivery(
    workflow, experiment: dict[str, Any], original: dict[str, Any], clearance: dict[str, Any]
) -> dict[str, Any] | None:
    """Return delivery.json only when it binds the active IR and clearance."""
    path = workflow.experiment_directory(experiment) / "delivery.json"
    if not path.is_file():
        return None
    delivery = read_object(path)
    if (
        delivery.get("flowgraph_ir_id") != original["artifact"]["ir_id"]
        or delivery.get("original_clearance_id") != clearance["artifact"]["clearance_id"]
    ):
        return None
    return delivery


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
    origin, current = artifact["artifact"].get("task_binding"), task_binding(state)
    # An experiment created for the active IR and epoch is current work, not a
    # cross-design reuse candidate.
    if (
        artifact["document"]["flowgraph_ir_id"] == original["artifact"]["ir_id"]
        and origin == current
    ):
        return None
    identity = artifact["artifact"]["experiment_id"]
    base = state / "dsp-experiments" / identity
    info = {
        "experiment_id": identity,
        "source_flowgraph_ir_id": artifact["document"]["flowgraph_ir_id"],
        "verification_scope": artifact["document"].get("verification_scope"),
        "eligible": False,
    }
    try:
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
                state,
                state.name,
                workflow.block_index,
                workflow.environment,
                frozen_source=FrozenSource(
                    artifact=artifact,
                    review_id=review["review_id"],
                    original=(
                        original,
                        {
                            "artifact": {
                                "clearance_id": artifact["artifact"][
                                    "original_clearance_id"
                                ]
                            }
                        },
                        index,
                        environment,
                    ),
                ),
            )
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


def review_candidate(state, context, index_path, environment_path):
    from gnu_radio_environment.snapshots import load_snapshot

    from .workflow import DspExperimentWorkflow

    workflow = DspExperimentWorkflow(state, state.name, index_path, environment_path)
    environment = load_snapshot(environment_path, context["environment_snapshot_id"])
    available = candidate(
        state,
        context["flowgraph_ir"],
        read_object(index_path),
        environment,
        workflow.execution_dependencies(),
        workflow,
    )
    if available is not None:
        context["verification_candidate"] = available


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
    """Identify reusable verified captures for a method revision of the same IR."""
    if (
        not current
        or document["simulation_plan"].get("fresh_execution_required")
        or current["document"]["simulation_plan"].get("fresh_execution_required")
    ):
        return None
    # Capture reuse applies only to experiment-method revisions of the same IR
    # and task generation, never across a revalidate decision on a new IR.
    if (
        current["document"]["flowgraph_ir_id"] != document["flowgraph_ir_id"]
        or current["artifact"].get("task_binding") != task_binding(workflow.state_dir)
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
            if review["document"]["experiment_id"] != identity:
                return None
            proof, _ = _load_snapshot(workflow.state_dir, review["review_id"])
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
    """Re-evaluate measurements and predictions from verified saved captures."""
    from gnu_radio_artifacts.attempts import (
        attempt_directory,
        attempt_workspace,
        new_attempt,
        publish_attempt,
    )

    from .workflow import _finalize_simulation_attempt

    source_ref = experiment["artifact"]["execution_source"]
    source = source_workflow(workflow, source_ref)
    report = source.run_get()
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
            item["artifact"] = relative_path(destination / item["runtime_path"])
            item["metrics"] = {}
            item.pop("measurement_error", None)
        shutil.copyfile(source_dir / "runtime.log", folder / "runtime.log")
        value = _finalize_simulation_attempt(
            workflow=workflow,
            experiment=experiment,
            review=review,
            compilation=compilation,
            inputs=inputs,
            outputs=outputs,
            observed=observed,
            runtime=report["runtime"],
            staging=folder,
            destination=destination,
            attempt_id=attempt_id,
            execution_reuse={**source_ref, "mode": "remeasured"},
        )
    publish_attempt(stage, value)
    return value
