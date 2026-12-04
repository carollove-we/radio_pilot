"""Experiment evidence has an applicability scope; task epochs authorize edits.

Only an independent original review may apply old evidence to a new IR. The
experiment's reviewed scope and deterministic dependencies cannot be expanded by
that decision. Frozen source reports and read receipts are never rewritten.
"""

from __future__ import annotations

import copy
import difflib
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gnu_radio_artifacts import content_id, read_object, utc_now
from gnu_radio_flowgraph_ir.current import invalidate_after, task_binding
from gnu_radio_flowgraph_ir.embedded import EPB_ID, resolve_embedded_parameters
from gnu_radio_flowgraph_ir.paths import absolute_path, relative_path
from gnu_radio_flowgraph_ir.validator import FlowgraphReferenceValidator
from gnu_radio_review.evidence import EvidenceReader, digest
from gnu_radio_review.hardware import HARDWARE_PREFIXES
from gnu_radio_validation import file_digest

from .cases import case_plans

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

_HARDWARE_BINDING_DEVICE_KEYS = (
    "device_id",
    "kind",
    "driver",
    "discovery_backend",
    "model",
    "address",
    "serial",
    "capabilities",
)

_MAX_PARAM_DIFFS = 50
_MAX_EPB_DIFF_CHARS = 4000
_MAX_CONNECTION_DIFFS = 20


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


def _normalized_hardware_binding(binding: Any) -> Any:
    """Fingerprint only structured device identity fields actually used by backend checks."""
    if not isinstance(binding, dict):
        return binding
    devices = binding.get("devices")
    normalized_devices = [
        {key: dev[key] for key in _HARDWARE_BINDING_DEVICE_KEYS if key in dev}
        if isinstance(dev, dict)
        else dev
        for dev in (devices if isinstance(devices, list) else [])
    ]
    return {
        "required": binding.get("required"),
        "devices": normalized_devices,
    }


def _prediction_summary(document: dict[str, Any]) -> list[dict[str, Any]]:
    """Compact frozen prediction targets so Original Reviewer can spot metadata assertions."""
    predictions = [
        (case_id, item) for case_id, plan in case_plans(document.get("simulation_plan") or {})
        for item in plan.get("predictions", [])
    ]
    summary = []
    for case_id, item in predictions:
        if not isinstance(item, dict):
            continue
        entry = {
            "asset_id": item.get("asset_id"),
            "metric": item.get("metric"),
            "value_type": item.get("value_type"),
        }
        for key in (
            "expected",
            "minimum",
            "maximum",
            "abs_tolerance",
            "rel_tolerance",
            "units",
        ):
            if key in item:
                entry[key] = item[key]
        if case_id is not None:
            entry["case_id"] = case_id
        summary.append(entry)
    return summary


def _exercised_epbs(document: dict[str, Any]) -> frozenset[str]:
    nodes = (document.get("simulation_flowgraph") or {}).get("nodes") or []
    return frozenset(
        node["original_epb"]
        for node in nodes
        if isinstance(node, dict)
        and node.get("block_id") == EPB_ID
        and isinstance(node.get("original_epb"), str)
    )


def _load_source_ir(
    state: Path,
    source_ir_id: str,
    frozen_content: dict[str, Any] | None = None,
    *,
    experiment_id: str | None = None,
) -> dict[str, Any] | None:
    if experiment_id:
        exp_ir = state / "dsp-experiments" / experiment_id / "original-ir.json"
        if exp_ir.is_file():
            try:
                loaded = read_object(exp_ir)
                if loaded.get("artifact", {}).get("ir_id") == source_ir_id:
                    return loaded
            except (OSError, ValueError):
                pass
    history = state / "flowgraphs" / f"{source_ir_id}.json"
    if history.is_file():
        try:
            loaded = read_object(history)
            if loaded.get("artifact", {}).get("ir_id") == source_ir_id:
                return loaded
        except (OSError, ValueError):
            pass
    if isinstance(frozen_content, dict):
        for key in ("original_ir", "flowgraph_ir"):
            candidate_ir = frozen_content.get(key)
            if (
                isinstance(candidate_ir, dict)
                and candidate_ir.get("artifact", {}).get("ir_id") == source_ir_id
            ):
                return candidate_ir
    return None


def design_diff(
    source_ir: dict[str, Any],
    current_ir: dict[str, Any],
    scope: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute a compact, bounded machine diff between two flowgraph IRs for review."""
    ignored = {
        (c["node_id"], c["parameter_id"])
        for c in (scope or {}).get("unverified_controls", [])
        if isinstance(c, dict) and "node_id" in c and "parameter_id" in c
    }
    old_vars = {v["id"]: v for v in source_ir.get("variables", [])}
    new_vars = {v["id"]: v for v in current_ir.get("variables", [])}
    old_nodes = {n["id"]: n for n in source_ir.get("nodes", [])}
    new_nodes = {n["id"]: n for n in current_ir.get("nodes", [])}

    nodes_added = [
        {"id": nid, "block_id": new_nodes[nid]["block_id"]}
        for nid in sorted(set(new_nodes) - set(old_nodes))
    ]
    nodes_removed = [
        {"id": nid, "block_id": old_nodes[nid]["block_id"]}
        for nid in sorted(set(old_nodes) - set(new_nodes))
    ]
    node_block_changes = []
    parameter_changes = []
    parameter_changes_truncated = False
    epb_source_diffs = []
    epb_port_changes = []

    for nid in sorted(set(old_nodes) & set(new_nodes)):
        on, nn = old_nodes[nid], new_nodes[nid]
        if on["block_id"] != nn["block_id"]:
            node_block_changes.append(
                {
                    "id": nid,
                    "old_block_id": on["block_id"],
                    "new_block_id": nn["block_id"],
                }
            )
        is_epb = on["block_id"] == EPB_ID or nn["block_id"] == EPB_ID
        op = on.get("parameters", {})
        np = nn.get("parameters", {})
        for pid in sorted(set(op) | set(np)):
            ov = _resolved(op[pid], old_vars) if pid in op else None
            nv = _resolved(np[pid], new_vars) if pid in np else None
            if ov != nv:
                if len(parameter_changes) < _MAX_PARAM_DIFFS:
                    parameter_changes.append(
                        {
                            "node_id": nid,
                            "parameter_id": pid,
                            "old": ov,
                            "new": nv,
                            "unverified_control": (nid, pid) in ignored,
                            "is_epb": is_epb,
                        }
                    )
                else:
                    parameter_changes_truncated = True
        old_ep = on.get("embedded_python")
        new_ep = nn.get("embedded_python")
        if old_ep != new_ep and (isinstance(old_ep, dict) or isinstance(new_ep, dict)):
            old_src = (old_ep or {}).get("source", "")
            new_src = (new_ep or {}).get("source", "")
            if old_src != new_src:
                diff_text = "\n".join(
                    difflib.unified_diff(
                        old_src.splitlines(),
                        new_src.splitlines(),
                        fromfile=f"{nid}:source(old)",
                        tofile=f"{nid}:source(new)",
                        n=2,
                        lineterm="",
                    )
                )
                truncated = len(diff_text) > _MAX_EPB_DIFF_CHARS
                epb_source_diffs.append(
                    {
                        "node_id": nid,
                        "diff": diff_text[:_MAX_EPB_DIFF_CHARS],
                        "truncated": truncated,
                    }
                )
            if (old_ep or {}).get("inputs") != (new_ep or {}).get("inputs") or (
                old_ep or {}
            ).get("outputs") != (new_ep or {}).get("outputs"):
                epb_port_changes.append(
                    {
                        "node_id": nid,
                        "old_inputs": (old_ep or {}).get("inputs"),
                        "new_inputs": (new_ep or {}).get("inputs"),
                        "old_outputs": (old_ep or {}).get("outputs"),
                        "new_outputs": (new_ep or {}).get("outputs"),
                    }
                )

    old_conns = {
        (c["from"]["node"], c["from"]["port"], c["to"]["node"], c["to"]["port"])
        for c in source_ir.get("connections", [])
    }
    new_conns = {
        (c["from"]["node"], c["from"]["port"], c["to"]["node"], c["to"]["port"])
        for c in current_ir.get("connections", [])
    }
    conns_added = [
        {"from": f"{a}:{b}", "to": f"{c}:{d}"}
        for a, b, c, d in sorted(new_conns - old_conns)[:_MAX_CONNECTION_DIFFS]
    ]
    conns_removed = [
        {"from": f"{a}:{b}", "to": f"{c}:{d}"}
        for a, b, c, d in sorted(old_conns - new_conns)[:_MAX_CONNECTION_DIFFS]
    ]
    connections_changed = old_conns != new_conns

    old_assets = {a["id"]: a for a in source_ir.get("assets", [])}
    new_assets = {a["id"]: a for a in current_ir.get("assets", [])}
    asset_changes = []
    for aid in sorted(set(old_assets) | set(new_assets)):
        oa, na = old_assets.get(aid), new_assets.get(aid)
        if oa == na:
            continue
        if oa is None:
            asset_changes.append({"asset_id": aid, "change": "added", "new": na})
        elif na is None:
            asset_changes.append({"asset_id": aid, "change": "removed", "old": oa})
        else:
            fields = {
                k: {"old": oa.get(k), "new": na.get(k)}
                for k in sorted(set(oa) | set(na))
                if oa.get(k) != na.get(k)
            }
            asset_changes.append(
                {
                    "asset_id": aid,
                    "direction": na.get("direction", oa.get("direction")),
                    "fields_changed": fields,
                }
            )

    old_hb = source_ir.get("hardware_binding")
    new_hb = current_ir.get("hardware_binding")
    hb_changes: dict[str, Any] = {}
    if old_hb != new_hb:
        hb_changes["identity_changed"] = _normalized_hardware_binding(
            old_hb
        ) != _normalized_hardware_binding(new_hb)
        if (old_hb or {}).get("required") != (new_hb or {}).get("required"):
            hb_changes["required"] = {
                "old": (old_hb or {}).get("required"),
                "new": (new_hb or {}).get("required"),
            }
        if (old_hb or {}).get("notes") != (new_hb or {}).get("notes"):
            hb_changes["notes_changed"] = True
        if (old_hb or {}).get("devices") != (new_hb or {}).get("devices"):
            hb_changes["devices_changed"] = {
                "old": (old_hb or {}).get("devices"),
                "new": (new_hb or {}).get("devices"),
            }

    target_changed = source_ir.get("target") != current_ir.get("target")
    result: dict[str, Any] = {
        "source_flowgraph_ir_id": source_ir.get("artifact", {}).get("ir_id"),
        "current_flowgraph_ir_id": current_ir.get("artifact", {}).get("ir_id"),
        "summary": {
            "nodes_added": len(nodes_added),
            "nodes_removed": len(nodes_removed),
            "node_block_changes": len(node_block_changes),
            "parameter_changes": len(parameter_changes),
            "epb_source_changes": len(epb_source_diffs),
            "epb_port_changes": len(epb_port_changes),
            "connections_changed": connections_changed,
            "asset_changes": len(asset_changes),
            "hardware_binding_changed": bool(hb_changes),
            "target_changed": target_changed,
        },
    }
    if nodes_added:
        result["nodes_added"] = nodes_added
    if nodes_removed:
        result["nodes_removed"] = nodes_removed
    if node_block_changes:
        result["node_block_changes"] = node_block_changes
    if parameter_changes:
        result["parameter_changes"] = parameter_changes
    if parameter_changes_truncated:
        result["parameter_changes_truncated"] = True
    if epb_source_diffs:
        result["epb_source_diffs"] = epb_source_diffs
    if epb_port_changes:
        result["epb_port_changes"] = epb_port_changes
    if connections_changed:
        result["connections_added"] = conns_added
        result["connections_removed"] = conns_removed
    if asset_changes:
        result["asset_changes"] = asset_changes
    if hb_changes:
        result["hardware_binding_changes"] = hb_changes
    if target_changed:
        result["target_changes"] = {
            "old": source_ir.get("target"),
            "new": current_ir.get("target"),
        }
    return result


def subject(original, scope, index, environment, dependencies, *, ignore_epb_nodes=None):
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

    ignore_epbs = set(ignore_epb_nodes or ())
    normalized = []
    for node in original["nodes"]:
        parameters = node["parameters"]
        if node["block_id"] == EPB_ID:
            parameters = resolve_embedded_parameters(node, variables, assets)
            if node["id"] in ignore_epbs:
                # For rerun_method eligibility, allow inherited original_epb source
                # and non-asset parameter edits while keeping port signatures,
                # asset_ref bindings (and resolved vlen ports in basis["ports"]) locked.
                ep = node.get("embedded_python") or {}
                item = {
                    "id": node["id"],
                    "block_id": node["block_id"],
                    "parameters": {
                        name: _resolved(value, variables)
                        for name, value in parameters.items()
                        if value.get("kind") == "asset_ref"
                    },
                    "embedded_python_ports": {
                        "inputs": ep.get("inputs"),
                        "outputs": ep.get("outputs"),
                    },
                }
                normalized.append(item)
                continue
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
        # Offline results apply to the declared input contract. The Runner
        # verifies the actual input file separately for final execution.
        if asset["direction"] == "output":
            # Offline simulation always redirects outputs to task-private paths;
            # output filename/directory changes are checked by original review
            # and delivery/Runner gates, while extension and format contracts
            # remain fingerprinted here.
            raw_path = value.pop("path", "")
            value["suffix"] = Path(raw_path).suffix.lower() if isinstance(raw_path, str) else ""
        declared.append(value)

    resolved_ports = FlowgraphReferenceValidator().resolve_ports(original, index)
    if ignore_epbs:
        resolved_ports = {
            nid: (
                {k: v for k, v in port_info.items() if k != "parameter_values"}
                if nid in ignore_epbs and isinstance(port_info, dict)
                else port_info
            )
            for nid, port_info in resolved_ports.items()
        }

    basis = {
        "nodes": normalized,
        "connections": original["connections"],
        "assets": declared,
        "target": original["target"],
        "hardware_binding": _normalized_hardware_binding(original.get("hardware_binding")),
        "ports": resolved_ports,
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
    plan = document["simulation_plan"]
    fixtures = (
        {"cases": [{"id": case_id, "fixtures": case["fixtures"]} for case_id, case in case_plans(plan)]}
        if "cases" in plan else {"fixtures": plan["fixtures"]}
    )
    return content_id(
        "experiment-execution",
        {
            "graph": graph,
            "block_templates": templates,
            **fixtures,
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
        self.context_id = getattr(live_reader, "context_id", None)
        self.content = getattr(live_reader, "content", None)

    def covered(self, review_id: str) -> bool:
        return original_approval_covered(self._state, review_id, self._live)

    def __getattr__(self, name: str):
        return getattr(self._live, name)


def _load_experiment_artifact(
    state: Path,
    exp_id: str,
    frozen_content: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Load an immutable historical experiment artifact (1-hop, never chained)."""
    path = state / "dsp-experiments" / exp_id / "experiment.json"
    if path.is_file():
        loaded = read_object(path)
        if loaded.get("artifact", {}).get("experiment_id") != exp_id:
            raise ValueError("stored experiment artifact ID mismatch")
        return loaded
    if isinstance(frozen_content, dict):
        frozen_exp = copy.deepcopy(frozen_content.get("experiment"))
        if (
            isinstance(frozen_exp, dict)
            and frozen_exp.get("artifact", {}).get("experiment_id") == exp_id
        ):
            if "simulation_graph" in frozen_content:
                frozen_exp["document"]["simulation_flowgraph"] = copy.deepcopy(
                    frozen_content["simulation_graph"]
                )
            return frozen_exp
    raise ValueError(f"historical experiment artifact is unavailable: {exp_id}")


def reused_simulation_workflow(workflow, experiment: dict[str, Any]):
    """Read-only workflow bound directly to the 1-hop simulation_experiment_id."""
    approved = experiment["artifact"].get("approved_method")
    if not isinstance(approved, dict) or approved.get("mode") != "reuse":
        raise ValueError("experiment does not reuse a prior simulation")
    sim_exp_id = approved["simulation_experiment_id"]
    root_review_id = approved["source_experiment_review_id"]
    frozen = frozen_reader(workflow.state_dir, root_review_id)
    if frozen.context_id != approved.get("source_context_id"):
        raise ValueError("reused method source review context identity changed")
    frozen_content = _expand(frozen.content)
    sim_artifact = _load_experiment_artifact(
        workflow.state_dir, sim_exp_id, frozen_content
    )
    sim_ir = _load_source_ir(
        workflow.state_dir,
        sim_artifact["document"]["flowgraph_ir_id"],
        frozen_content,
        experiment_id=sim_exp_id,
    )
    if sim_ir is None:
        raise ValueError("reused simulation flowgraph IR is unavailable")
    from gnu_radio_environment.snapshots import load_snapshot

    index = read_object(workflow.block_index)
    environment = load_snapshot(
        workflow.environment, sim_ir["provenance"]["environment_snapshot_id"]
    )
    from .workflow import DspExperimentWorkflow

    return DspExperimentWorkflow(
        workflow.state_dir,
        workflow.task_id,
        workflow.block_index,
        workflow.environment,
        frozen_source=FrozenSource(
            artifact=sim_artifact,
            review_id=root_review_id,
            original=(
                sim_ir,
                {
                    "artifact": {
                        "clearance_id": sim_artifact["artifact"]["original_clearance_id"]
                    }
                },
                index,
                environment,
            ),
        ),
    )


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


def verify_approved_method(workflow, artifact, original, clearance):
    """Verify a current-epoch derived experiment (reuse or rerun_method) against its frozen root approval."""
    approved = artifact["artifact"].get("approved_method")
    if not isinstance(approved, dict):
        return False
    mode = approved.get("mode")
    if mode not in {"reuse", "rerun_method"}:
        raise ValueError("unknown approved_method mode")
    action = clearance.get("experiment_action", {})
    if (
        action.get("decision") != mode
        or action.get("experiment_id") != approved.get("parent_experiment_id")
    ):
        raise RevalidationRequired(
            f"current original review must explicitly approve {mode}"
        )
    frozen = frozen_reader(workflow.state_dir, approved["source_experiment_review_id"])
    if frozen.context_id != approved.get("source_context_id"):
        raise ValueError("approved method source review context identity changed")
    frozen_content = _expand(frozen.content)
    frozen_exp = frozen_content["experiment"]
    if frozen_exp["artifact"]["experiment_id"] != approved.get("source_experiment_id"):
        raise ValueError("approved method source experiment identity changed")
    expected_doc = copy.deepcopy(frozen_exp["document"])
    if "simulation_graph" in frozen_content:
        expected_doc["simulation_flowgraph"] = copy.deepcopy(
            frozen_content["simulation_graph"]
        )
    expected_doc["flowgraph_ir_id"] = original["artifact"]["ir_id"]
    if artifact["document"] != expected_doc:
        raise ValueError("derived experiment document differs from frozen source method")

    from gnu_radio_environment.snapshots import load_snapshot

    index = read_object(workflow.block_index)
    environment = load_snapshot(
        workflow.environment, original["provenance"]["environment_snapshot_id"]
    )
    scope = artifact["document"].get("verification_scope")
    if not scope:
        raise RevalidationRequired("derived experiment requires an approved verification scope")
    dependencies = workflow.execution_dependencies()

    if mode == "reuse":
        sim_exp_id = approved.get("simulation_experiment_id")
        if not isinstance(sim_exp_id, str) or not sim_exp_id:
            raise ValueError("reused experiment lacks simulation_experiment_id")
        sim_artifact = _load_experiment_artifact(
            workflow.state_dir, sim_exp_id, frozen_content
        )
        expected = subject(original, scope, index, environment, dependencies)
        if (
            sim_artifact["artifact"].get("verification", {}).get("subject_id")
            != expected
        ):
            raise RevalidationRequired(
                "current design is outside the reviewed experiment scope; revalidate the experiment"
            )
    else:
        root_ir = _load_source_ir(
            workflow.state_dir,
            frozen_exp["document"]["flowgraph_ir_id"],
            frozen_content,
        )
        if root_ir is None:
            raise RevalidationRequired("approved method root flowgraph IR is unavailable")
        epbs = _exercised_epbs(artifact["document"])
        if subject(
            root_ir, scope, index, environment, dependencies, ignore_epb_nodes=epbs
        ) != subject(
            original, scope, index, environment, dependencies, ignore_epb_nodes=epbs
        ):
            raise RevalidationRequired(
                "current design has non-EPB changes outside rerun_method scope; revalidate the experiment"
            )
    return True


def _rerun_graph_valid(state, original, artifact, review_id, index, environment, block_index_path, env_path):
    """Dry-run complete.validate against the derived simulation graph without writing files."""
    from .complete import validate as validate_complete
    from .workflow import DspExperimentWorkflow

    derived_doc = {
        **copy.deepcopy(artifact["document"]),
        "flowgraph_ir_id": original["artifact"]["ir_id"],
    }
    probe = DspExperimentWorkflow(
        state,
        state.name,
        block_index_path,
        env_path,
        frozen_source=FrozenSource(
            artifact=artifact,
            review_id=review_id,
            original=(original, {"artifact": {"clearance_id": "probe"}}, index, environment),
        ),
    )
    validate_complete(probe, derived_doc, check_writers=True, reused=True)


def candidate(state, original, index, environment, dependencies, workflow=None):
    path = state / "dsp-experiment.json"
    if not path.is_file():
        return None
    artifact = read_object(path)
    origin, current = artifact["artifact"].get("task_binding"), task_binding(state)
    current_clearance_id = None
    clearance_path = state / "reviewer-clearance.json"
    if clearance_path.is_file():
        try:
            current_clearance_id = read_object(clearance_path).get("artifact", {}).get(
                "clearance_id"
            )
        except (OSError, ValueError):
            pass
    # An experiment created for the active IR and epoch is current work, not a
    # cross-design reuse candidate (unless a derived experiment's clearance was
    # superseded on the same epoch during re-review).
    if (
        artifact["document"]["flowgraph_ir_id"] == original["artifact"]["ir_id"]
        and origin == current
        and (
            not artifact["artifact"].get("approved_method")
            or artifact["artifact"].get("original_clearance_id") == current_clearance_id
        )
    ):
        return None
    identity = artifact["artifact"]["experiment_id"]
    base = state / "dsp-experiments" / identity
    info: dict[str, Any] = {
        "experiment_id": identity,
        "source_flowgraph_ir_id": artifact["document"]["flowgraph_ir_id"],
        "verification_scope": artifact["document"].get("verification_scope"),
        "eligible": False,
        "rerun_eligible": False,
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
        approved = artifact["artifact"].get("approved_method")
        if isinstance(approved, dict):
            review_exp_id = approved["source_experiment_id"]
            review_path = (
                state
                / "dsp-experiments"
                / review_exp_id
                / "reviews"
                / f"{approved['source_experiment_review_id']}.json"
            )
            review = read_object(review_path)
            sim_exp_id = (
                approved["simulation_experiment_id"]
                if approved.get("mode") == "reuse"
                else identity
            )
        else:
            review_exp_id = identity
            review = read_object(state / "dsp-experiment-review.json")
            sim_exp_id = identity
        sim_base = state / "dsp-experiments" / sim_exp_id
        report = read_object(sim_base / "simulation" / "report.json")
        analysis = read_object(state / "dsp-analysis.json")
        if (
            review["document"]["experiment_id"] != review_exp_id
            or review["document"]["verdict"] != "approved"
            or report["outcome"] != "passed"
            or analysis["document"]["route"] != "release"
        ):
            raise ValueError(
                "reusing a design requires a completed, passing and released experiment"
            )
        frozen = frozen_reader(state, review["review_id"])
        frozen_content = _expand(frozen.content)
        prev_ir = _load_source_ir(
            state,
            artifact["document"]["flowgraph_ir_id"],
            frozen_content,
            experiment_id=identity,
        )
        root_ir = _load_source_ir(
            state,
            frozen_content["experiment"]["document"]["flowgraph_ir_id"],
            frozen_content,
            experiment_id=review_exp_id,
        )
        if workflow is not None:
            from .workflow import DspExperimentWorkflow

            sim_artifact = (
                artifact
                if sim_exp_id == identity
                else _load_experiment_artifact(state, sim_exp_id, frozen_content)
            )
            sim_ir = _load_source_ir(
                state,
                sim_artifact["document"]["flowgraph_ir_id"],
                frozen_content,
                experiment_id=sim_exp_id,
            )
            verify_original = sim_ir if sim_ir is not None else original
            source = DspExperimentWorkflow(
                state,
                state.name,
                workflow.block_index,
                workflow.environment,
                frozen_source=FrozenSource(
                    artifact=sim_artifact,
                    review_id=review["review_id"],
                    original=(
                        verify_original,
                        {
                            "artifact": {
                                "clearance_id": sim_artifact["artifact"][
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
        if prev_ir is not None:
            info["design_diff"] = design_diff(
                prev_ir, original, info["verification_scope"]
            )
        scope = info["verification_scope"]
        expected = subject(original, scope, index, environment, dependencies)
        exact_match = bool(scope) and (
            artifact["artifact"].get("verification", {}).get("subject_id") == expected
        )
        # eligible and rerun_eligible are mutually exclusive: an exact subject
        # match should reuse retained evidence with zero simulation, whereas
        # rerun_method applies only when inherited EPB source/parameters changed.
        rerun_match = False
        if not exact_match and scope and root_ir is not None:
            epbs = _exercised_epbs(artifact["document"])
            if epbs:
                try:
                    same_non_epb = subject(
                        root_ir,
                        scope,
                        index,
                        environment,
                        dependencies,
                        ignore_epb_nodes=epbs,
                    ) == subject(
                        original,
                        scope,
                        index,
                        environment,
                        dependencies,
                        ignore_epb_nodes=epbs,
                    )
                    changed_since_simulation = prev_ir is not None and subject(
                        prev_ir, scope, index, environment, dependencies
                    ) != expected
                    if same_non_epb and changed_since_simulation:
                        if workflow is not None:
                            _rerun_graph_valid(
                                state,
                                original,
                                artifact,
                                review["review_id"],
                                index,
                                environment,
                                workflow.block_index,
                                workflow.environment,
                            )
                        rerun_match = True
                except (OSError, ValueError, KeyError):
                    rerun_match = False
        info.update(
            eligible=exact_match,
            rerun_eligible=rerun_match,
            experiment_review_id=review["review_id"],
            simulation_report_id=report["report_id"],
            source_task_binding=artifact["artifact"].get("task_binding"),
            predictions=_prediction_summary(artifact["document"]),
        )
        if not exact_match:
            info["reason"] = (
                "only inherited original_epb source/parameters changed; reuse requires an exact subject match, while rerun_method is eligible to re-execute the approved experiment with the updated EPB"
                if rerun_match
                else "tested design dependencies changed or no approved verification scope exists"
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
    decision = action.get("decision")
    if decision not in {"reuse", "rerun_method"}:
        return
    available = context.get("verification_candidate") or {}
    if decision == "reuse":
        if not available.get("eligible") or available.get("experiment_id") != action.get(
            "experiment_id"
        ):
            hint = (
                "choose rerun_method or revalidate"
                if available.get("rerun_eligible")
                else "choose revalidate"
            )
            raise ValueError(
                f"experiment reuse is outside its reviewed scope or lacks passing evidence; {hint}"
            )
    elif decision == "rerun_method" and (
        not available.get("rerun_eligible")
        or available.get("experiment_id") != action.get("experiment_id")
    ):
        if available.get("eligible") and available.get(
            "experiment_id"
        ) == action.get("experiment_id"):
            raise ValueError(
                "tested design matches the verified experiment exactly (eligible=true, rerun_eligible=false); choose reuse for offline evidence (or revalidate), not rerun_method"
            )
        raise ValueError(
            "rerun_method is only allowed when eligible=false and changes are confined to inherited original_epb source/parameters; choose revalidate"
        )


def _snapshot_pointers(state: Path) -> dict[Path, bytes | None]:
    tracked = (
        state / "dsp-experiment.json",
        state / "experiment-epoch.json",
        state / "dsp-analysis.json",
        state / "hardware-preflight.json",
        state / "hardware-approval.json",
    )
    return {p: p.read_bytes() if p.is_file() else None for p in tracked}


def _restore_pointers(snapshots: dict[Path, bytes | None]) -> None:
    for path_item, raw in snapshots.items():
        if raw is None:
            path_item.unlink(missing_ok=True)
        else:
            path_item.write_bytes(raw)


def _derive_experiment(
    workflow,
    state: Path,
    original: dict[str, Any],
    clearance: dict[str, Any],
    idx: dict[str, Any],
    env: dict[str, Any],
    *,
    mode: str,
) -> dict[str, Any]:
    """Derive a current-epoch experiment bound directly to the active IR and clearance."""
    from gnu_radio_artifacts.storage import write_immutable, write_pointer

    from .complete import experiment_id
    from .complete import validate as validate_complete

    ir_id = original["artifact"]["ir_id"]
    clearance_id = clearance["artifact"]["clearance_id"]
    action = clearance.get("experiment_action", {})
    pointer = state / "dsp-experiment.json"
    source_exp = read_object(pointer)
    dependencies = workflow.execution_dependencies()
    avail = candidate(state, original, idx, env, dependencies, workflow)
    flag = "eligible" if mode == "reuse" else "rerun_eligible"
    if (
        not avail
        or not avail.get(flag)
        or avail.get("experiment_id") != action.get("experiment_id")
    ):
        raise RevalidationRequired(
            f"{mode} candidate is no longer eligible; revalidate the experiment"
        )

    prior = source_exp["artifact"].get("approved_method")
    if isinstance(prior, dict):
        root_exp_id = prior["source_experiment_id"]
        root_review_id = prior["source_experiment_review_id"]
        root_context_id = prior["source_context_id"]
        sim_exp_id = (
            prior["simulation_experiment_id"]
            if prior.get("mode") == "reuse"
            else source_exp["artifact"]["experiment_id"]
        )
    else:
        root_exp_id = source_exp["artifact"]["experiment_id"]
        source_review = read_object(state / "dsp-experiment-review.json")
        root_review_id = source_review["review_id"]
        proof, _ = _load_snapshot(state, root_review_id)
        root_context_id = proof["context_id"]
        sim_exp_id = root_exp_id
    source_analysis = read_object(state / "dsp-analysis.json")
    source_analysis_doc = source_analysis["document"]

    derived_doc = {
        **copy.deepcopy(source_exp["document"]),
        "flowgraph_ir_id": ir_id,
    }
    graph, _ = validate_complete(workflow, derived_doc, check_writers=True, reused=True)
    binding = task_binding(state)
    generation = state / "experiment-epoch.json"
    epoch = (read_object(generation)["epoch"] if generation.exists() else 0) + 1
    verification = {
        "subject_id": subject(
            original,
            derived_doc.get("verification_scope"),
            idx,
            env,
            dependencies,
        ),
        "execution_id": execution_basis(graph, derived_doc, dependencies, idx),
    }
    approved_method: dict[str, Any] = {
        "mode": mode,
        "parent_experiment_id": source_exp["artifact"]["experiment_id"],
        "source_experiment_id": root_exp_id,
        "source_experiment_review_id": root_review_id,
        "source_context_id": root_context_id,
        "source_flowgraph_ir_id": source_exp["document"]["flowgraph_ir_id"],
        **(
            {"simulation_experiment_id": sim_exp_id}
            if mode == "reuse"
            else {}
        ),
    }
    identity = experiment_id(
        workflow,
        derived_doc,
        clearance,
        binding,
        epoch,
        verification,
        approved_method=approved_method,
    )
    snapshots = _snapshot_pointers(state)
    artifact = {
        "document": copy.deepcopy(derived_doc),
        "artifact": {
            "experiment_id": identity,
            "original_clearance_id": clearance_id,
            "task_binding": binding,
            "experiment_epoch": epoch,
            "verification": verification,
            "approved_method": approved_method,
            "fixture_generator": workflow.fixture_generator(derived_doc),
            "recorded_at": utc_now(),
        },
    }
    if mode == "rerun_method":
        workflow._attach_fixtures(derived_doc, graph, identity, create=True)
        workflow._attach_output_paths(derived_doc, graph)
        graph["artifact"] = {"ir_id": identity}
        for case_id, _ in case_plans(derived_doc["simulation_plan"]):
            workflow._assets(
                {"document": derived_doc, "simulation_flowgraph": graph,
                 "artifact": {"experiment_id": identity}},
                case_id,
            )
    else:
        # Ensure the immutable simulation source artifact exists on disk (1-hop).
        sim_artifact_path = state / "dsp-experiments" / sim_exp_id / "experiment.json"
        if not sim_artifact_path.is_file() and sim_exp_id == source_exp["artifact"]["experiment_id"]:
            write_immutable(sim_artifact_path, source_exp)
    write_immutable(state / "dsp-experiments" / identity / "experiment.json", artifact)
    write_immutable(state / "dsp-experiments" / identity / "original-ir.json", original)
    invalidate_after(state, "experiment_review")
    write_pointer(generation, {"epoch": epoch})
    write_pointer(pointer, artifact)
    return {
        "identity": identity,
        "artifact": artifact,
        "approved_method": approved_method,
        "source_exp": source_exp,
        "source_analysis_doc": source_analysis_doc,
        "root_exp_id": root_exp_id,
        "root_review_id": root_review_id,
        "sim_exp_id": sim_exp_id,
        "snapshots": snapshots,
    }


def _prune_experiments(state: Path, keep: set[str]) -> None:
    if not (state / "design.json").exists():
        return
    directory = state / "dsp-experiments"
    # Remeasurement references the original capture directly. Keep it
    # alongside any retained experiment that relies on those bytes.
    retained = set(keep)
    for experiment_id in keep:
        path = directory / experiment_id / "experiment.json"
        if path.is_file():
            source = read_object(path)["artifact"].get("execution_source")
            if source:
                retained.add(source["experiment_id"])
    for old in directory.iterdir():
        if old.name not in retained and old.is_dir():
            shutil.rmtree(old)


def refresh_delivery(state, index, environment):
    """Apply an approved reuse decision to the current IR with zero simulation."""
    from .workflow import DspExperimentWorkflow

    workflow = DspExperimentWorkflow(state, state.name, index, environment)
    original, clearance, idx, env = workflow.original()
    action = clearance.get("experiment_action", {})
    if action.get("decision") != "reuse":
        return None
    ir_id = original["artifact"]["ir_id"]
    clearance_id = clearance["artifact"]["clearance_id"]
    pointer = state / "dsp-experiment.json"
    if not pointer.is_file():
        return None
    existing = read_object(pointer)
    existing_method = existing["artifact"].get("approved_method")
    if (
        isinstance(existing_method, dict)
        and existing_method.get("mode") == "reuse"
        and existing["document"]["flowgraph_ir_id"] == ir_id
        and existing["artifact"].get("original_clearance_id") == clearance_id
    ):
        return current_delivery(workflow, existing, original, clearance)

    derived = _derive_experiment(
        workflow, state, original, clearance, idx, env, mode="reuse"
    )
    identity = derived["identity"]
    keep_on_rollback = {
        derived["source_exp"]["artifact"]["experiment_id"],
        derived["sim_exp_id"],
        derived["root_exp_id"],
    }
    try:
        simulation = workflow.run_get()
        compilation = workflow.compile_get()
        delivery = workflow.finalize()
        if delivery["route"] == "release":
            checks = simulation["prediction_checks"]
            uncertainty = list(derived["source_analysis_doc"].get("remaining_uncertainty") or [])
            if not uncertainty:
                uncertainty = [
                    "Reused verified offline experiment evidence; hardware behavior remains unverified offline."
                ]
            workflow.report(
                {
                    "schema_version": "dsp-analysis/v1",
                    "route": "release",
                    "stage": "delivery",
                    "summary": (
                        f"Reused verified offline simulation ({derived['sim_exp_id']}) for {ir_id}: "
                        f"{sum(c['passed'] for c in checks)}/{len(checks)} frozen predictions remained valid "
                        f"and current original IR compiled."
                    ),
                    "evidence": list(
                        dict.fromkeys(
                            [
                                clearance_id,
                                derived["root_exp_id"],
                                derived["root_review_id"],
                                compilation["report_id"],
                                simulation["report_id"],
                                delivery["compile_report_id"],
                            ]
                        )
                    ),
                    "self_check": [
                        "Verified retained offline simulation evidence and recompiled current original IR with zero simulation rerun."
                    ],
                    "remaining_uncertainty": uncertainty,
                }
            )
    except (OSError, ValueError):
        _restore_pointers(derived["snapshots"])
        derived_dir = state / "dsp-experiments" / identity
        if derived_dir.is_dir() and identity not in keep_on_rollback:
            shutil.rmtree(derived_dir, ignore_errors=True)
        raise

    if delivery["route"] == "release":
        (state / "method-rerun-fallback.json").unlink(missing_ok=True)
        _prune_experiments(
            state, {identity, derived["sim_exp_id"], derived["root_exp_id"]}
        )
    return delivery


def current_rerun_fallback(
    state: Path, flowgraph_ir_id: str, clearance_id: str
) -> dict[str, Any] | None:
    """Return a non-blocking rerun fallback diagnostic bound to the active IR/clearance."""
    path = state / "method-rerun-fallback.json"
    if not path.is_file():
        return None
    try:
        record = read_object(path)
    except (OSError, ValueError):
        return None
    if (
        record.get("flowgraph_ir_id") != flowgraph_ir_id
        or record.get("clearance_id") != clearance_id
    ):
        return None
    return record


def rerun_delivery(state, index, environment):
    """Host-executed rerun_method: run updated EPB and release on pass, or roll back cleanly."""
    from gnu_radio_artifacts.storage import write_pointer

    from .failures import current_failure
    from .workflow import DspExperimentWorkflow

    workflow = DspExperimentWorkflow(state, state.name, index, environment)
    original, clearance, idx, env = workflow.original()
    action = clearance.get("experiment_action", {})
    if action.get("decision") != "rerun_method":
        return None

    ir_id = original["artifact"]["ir_id"]
    clearance_id = clearance["artifact"]["clearance_id"]
    existing_fallback = current_rerun_fallback(state, ir_id, clearance_id)
    if existing_fallback is not None:
        return existing_fallback

    pointer = state / "dsp-experiment.json"
    existing = read_object(pointer)
    existing_method = existing["artifact"].get("approved_method")
    if (
        isinstance(existing_method, dict)
        and existing_method.get("mode") == "rerun_method"
        and existing["document"]["flowgraph_ir_id"] == ir_id
        and existing["artifact"].get("original_clearance_id") == clearance_id
    ):
        delivery = current_delivery(workflow, existing, original, clearance)
        return {
            "method_rerun": existing_method,
            "experiment_id": existing["artifact"]["experiment_id"],
            "status": (
                "released"
                if delivery and delivery.get("route") == "release"
                else "fallback_to_experiment_design"
            ),
            "delivery": delivery,
        }

    derived = _derive_experiment(
        workflow, state, original, clearance, idx, env, mode="rerun_method"
    )
    identity = derived["identity"]
    approved_method = derived["approved_method"]
    source_exp = derived["source_exp"]
    root_exp_id = derived["root_exp_id"]
    root_review_id = derived["root_review_id"]
    keep_on_rollback = {
        source_exp["artifact"]["experiment_id"],
        derived["sim_exp_id"],
        root_exp_id,
    }

    def _rollback(fallback: dict[str, Any]) -> dict[str, Any]:
        _restore_pointers(derived["snapshots"])
        derived_dir = state / "dsp-experiments" / identity
        if derived_dir.is_dir() and identity not in keep_on_rollback:
            shutil.rmtree(derived_dir, ignore_errors=True)
        write_pointer(state / "method-rerun-fallback.json", fallback)
        return fallback

    def _fallback_record(
        *,
        failed_stage: str,
        outcome: str,
        reason: str,
        failed_checks: list[dict[str, Any]] | None = None,
        diagnostic_excerpt: str | None = None,
    ) -> dict[str, Any]:
        record: dict[str, Any] = {
            "status": "fallback_to_experiment_design",
            "flowgraph_ir_id": ir_id,
            "clearance_id": clearance_id,
            "source_experiment_id": source_exp["artifact"]["experiment_id"],
            "attempted_experiment_id": identity,
            "failed_stage": failed_stage,
            "outcome": outcome,
            "reason": reason,
            "method_rerun": approved_method,
            "recorded_at": utc_now(),
        }
        if failed_checks:
            record["failed_checks"] = failed_checks
        if diagnostic_excerpt:
            record["diagnostic_excerpt"] = diagnostic_excerpt[:1024]
        return record

    try:
        workflow.generate()
        compilation = workflow.compile()
        if compilation["outcome"] != "compiled":
            return _rollback(
                _fallback_record(
                    failed_stage="dsp_compile",
                    outcome=compilation["outcome"],
                    reason="Derived rerun DSP simulation failed to compile with the updated EPB.",
                    diagnostic_excerpt=compilation.get("diagnostic_excerpt"),
                )
            )
        simulation = workflow.run()
        if simulation["outcome"] != "passed":
            failed_checks = [
                {
                    "asset_id": c["prediction"]["asset_id"],
                    "metric": c["prediction"]["metric"],
                    "observed": c.get("observed"),
                    **{
                        k: c["prediction"][k]
                        for k in ("expected", "minimum", "maximum")
                        if k in c["prediction"]
                    },
                }
                for c in simulation.get("prediction_checks", [])
                if not c.get("passed")
            ]
            failed_stage = (
                "prediction"
                if simulation["outcome"] == "prediction_mismatch"
                else "dsp_runtime"
            )
            reason = (
                f"Derived rerun failed {len(failed_checks)}/{len(simulation.get('prediction_checks', []))} frozen predictions; update the experiment method/predictions."
                if failed_stage == "prediction"
                else f"Derived rerun simulation failed ({simulation['outcome']})."
            )
            return _rollback(
                _fallback_record(
                    failed_stage=failed_stage,
                    outcome=simulation["outcome"],
                    reason=reason,
                    failed_checks=failed_checks or None,
                    diagnostic_excerpt=(simulation.get("measurement") or {}).get(
                        "error"
                    ),
                )
            )
        delivery = workflow.finalize()
        if delivery["route"] != "release":
            return _rollback(
                _fallback_record(
                    failed_stage="original_compile",
                    outcome=delivery.get("compile_outcome", "compile_failed"),
                    reason="Derived rerun simulation passed, but compiling the current original IR failed.",
                    diagnostic_excerpt=delivery.get("diagnostic_excerpt"),
                )
            )
        checks = simulation["prediction_checks"]
        uncertainty = list(derived["source_analysis_doc"].get("remaining_uncertainty") or [])
        if not uncertainty:
            uncertainty = [
                "Offline method rerun verified the updated EPB and DSP chain; hardware behavior remains unverified offline."
            ]
        report_result = workflow.report(
            {
                "schema_version": "dsp-analysis/v1",
                "route": "release",
                "stage": "delivery",
                "summary": (
                    f"Derived method rerun ({identity}) from {source_exp['artifact']['experiment_id']} "
                    f"executed with updated EPB on {ir_id}: "
                    f"{sum(c['passed'] for c in checks)}/{len(checks)} frozen predictions passed and original IR compiled."
                ),
                "evidence": list(
                    dict.fromkeys(
                        [
                            clearance_id,
                            source_exp["artifact"]["experiment_id"],
                            root_review_id,
                            compilation["report_id"],
                            simulation["report_id"],
                            delivery["compile_report_id"],
                        ]
                    )
                ),
                "self_check": [
                    "Derived rerun re-executed the approved hardware-free simulation method with the updated original EPB and verified all frozen predictions against fresh captures."
                ],
                "remaining_uncertainty": uncertainty,
            }
        )
        (state / "method-rerun-fallback.json").unlink(missing_ok=True)
        _prune_experiments(state, {identity, root_exp_id})
        return {
            "method_rerun": approved_method,
            "experiment_id": identity,
            "status": "released",
            "analysis_id": report_result["analysis_id"],
            "delivery": delivery,
        }
    except (OSError, ValueError) as error:
        failure = current_failure(state)
        return _rollback(
            _fallback_record(
                failed_stage=(
                    failure.get("stage", "execution_failure")
                    if failure
                    else "execution_failure"
                ),
                outcome=(
                    failure.get("failure_code", "EXECUTION_FAILURE")
                    if failure
                    else type(error).__name__
                ),
                reason=str(error),
                diagnostic_excerpt=(
                    failure.get("diagnostic", {}).get("stderr_excerpt")
                    if failure
                    else str(error)
                ),
            )
        )


def execution_source(workflow, current, document, graph):
    """Identify reusable verified captures for a method revision of the same IR."""
    if (
        not current
        or current["artifact"].get("approved_method")
        or "cases" in document["simulation_plan"]
        or "cases" in current["document"]["simulation_plan"]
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
            or any(not o.get("exists") or (not o.get("bytes") and not o.get("allow_empty", False)) for o in report["outputs"])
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
