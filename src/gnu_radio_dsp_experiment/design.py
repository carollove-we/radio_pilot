"""Pure DSP projection, boundary coverage and experiment design validation."""

import copy
from collections import Counter
from pathlib import Path
from typing import Any

from gnu_radio_artifact_schema import validate_dsp_experiment
from gnu_radio_artifacts import content_id as _id
from gnu_radio_flowgraph_ir.validator import FlowgraphReferenceValidator
from gnu_radio_review.evidence import EvidenceError, reference_index

from .measurements import validate_measurement_program


def _external_device_or_network(block_id: str, block: dict[str, Any]) -> bool:
    name = block_id.lower()
    return (
        block.get("semantics", {}).get("hardware_related", False)
        or name.startswith(
            (
                "qtgui_",
                "audio_",
                "video_",
                "uhd_",
                "soapy_",
                "osmosdr_",
                "iio_",
                "zeromq_",
            )
        )
        or any(token in name for token in ("_udp_", "_tcp_", "_socket_"))
    )


def project_core(
    document: dict[str, Any], original: dict[str, Any], index: dict[str, Any]
) -> dict[str, Any]:
    if document["flowgraph_ir_id"] != original["artifact"]["ir_id"]:
        raise ValueError("DSP core refers to a different original IR")
    selected = set(document["core_node_ids"])
    all_nodes = {node["id"]: node for node in original["nodes"]}
    if selected - all_nodes.keys():
        raise ValueError("DSP core names an unknown original node")
    blocks = {block["id"]: block for block in index["blocks"]}
    core_nodes = [
        copy.deepcopy(node) for node in original["nodes"] if node["id"] in selected
    ]
    for node in core_nodes:
        block = blocks[node["block_id"]]
        if (
            _external_device_or_network(node["block_id"], block)
            or "_file_" in node["block_id"]
            or "wavfile_" in node["block_id"]
            or any(
                str(param.get("dtype", "")).startswith("file_")
                for param in block["parameters"]
            )
        ):
            raise ValueError(
                f"core node has hardware/GUI/file side effects: {node['id']}"
            )
    internal, incoming, outgoing = [], [], []
    for edge in original["connections"]:
        source, sink = edge["from"]["node"] in selected, edge["to"]["node"] in selected
        if source and sink:
            internal.append(copy.deepcopy(edge))
        elif not source and sink:
            incoming.append(copy.deepcopy(edge))
        elif source and not sink:
            outgoing.append(copy.deepcopy(edge))
    if not incoming or not outgoing:
        raise ValueError(
            "DSP core must expose at least one original input and output boundary"
        )
    core_variables = [
        copy.deepcopy(item)
        for item in original["variables"]
        if any(
            binding.get("kind") == "variable_ref"
            and binding.get("variable_id") == item["id"]
            for node in core_nodes
            for binding in node["parameters"].values()
        )
    ]
    core = {
        "schema_version": "dsp-core-ir/v1",
        "flowgraph_ir_id": document["flowgraph_ir_id"],
        "nodes": core_nodes,
        "connections": internal,
        "variables": core_variables,
        "boundary_inputs": incoming,
        "boundary_outputs": outgoing,
    }
    return core


def core_id(
    document: dict[str, Any], clearance: dict[str, Any], task_spec: dict[str, Any]
) -> str:
    return _id(
        "dsp-core",
        {
            "document": document,
            "original_clearance_id": clearance["artifact"]["clearance_id"],
            "task_spec_id": task_spec["task_spec_id"],
            "active_ir_epoch": clearance.get("active_ir_epoch"),
        },
    )


def check_input_basis(
    document: dict[str, Any], original: dict[str, Any], task_spec: dict[str, Any]
) -> None:
    basis = document["simulation_plan"]["input_basis"]

    def invalid(message: str):
        refs = reference_index(task_spec)
        raise EvidenceError(
            message,
            scope="task",
            task_id=task_spec["task_id"],
            **refs,
        )

    if basis["task_spec_id"] != task_spec["task_spec_id"]:
        invalid("simulation input basis does not cite the current TaskSpec")
    if task_spec.get("schema_version") == "task-spec/v4":
        required = {r["id"] for r in task_spec["requirements"]}
        cited = set()
        for claim in basis["claims"]:
            if claim["source_kind"] == "requirement" and claim["source_ref"] in required:
                cited.add(claim["source_ref"])
            elif claim["source_kind"] == "original_ir" and claim["source_ref"] == original["artifact"]["ir_id"]:
                continue
            else:
                invalid("input basis must cite current design requirement IDs or the original IR")
        if cited != required:
            invalid("input basis must cover all current effective requirements")
        return
    message_ids = {message["message_id"] for message in task_spec["messages"]}
    clarification_refs = {
        f"{item['message_id']}:{item['call_id']}:{question_index}"
        for item in task_spec.get("clarifications", [])
        for question_index, answers in enumerate(item["answers"])
        if any(value.strip() for value in answers)
    }
    cited_messages: set[str] = set()
    cited_clarifications: set[str] = set()
    for claim in basis["claims"]:
        kind, reference = claim["source_kind"], claim["source_ref"]
        if kind == "user_message":
            if reference not in message_ids:
                invalid("simulation input basis cites an unknown user message")
            cited_messages.add(reference)
        elif kind == "clarification_answer":
            if reference not in clarification_refs:
                invalid("simulation input basis cites an unknown clarification answer")
            cited_clarifications.add(reference)
        elif kind == "original_ir" and reference != original["artifact"]["ir_id"]:
            invalid("simulation input basis cites a different original IR")
    if task_spec["messages"][0]["message_id"] not in cited_messages:
        invalid("simulation input basis must cite the original user prompt")
    if task_spec["messages"][-1]["message_id"] not in cited_messages:
        invalid("simulation input basis must cite the latest user message")
    if not clarification_refs.issubset(cited_clarifications):
        invalid("simulation input basis must cite each answered Planner clarification")


def materialize(
    document: dict[str, Any],
    original: dict[str, Any],
    index: dict[str, Any],
    environment: dict[str, Any],
    approved_core: dict[str, Any],
    task_spec: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    validate_dsp_experiment(document)
    check_input_basis(document, original, task_spec)
    if (
        document["flowgraph_ir_id"] != original["artifact"]["ir_id"]
        or document["core_id"] != approved_core["artifact"]["core_id"]
        or document["core_node_ids"] != approved_core["document"]["core_node_ids"]
    ):
        raise ValueError("DSP experiment must use the approved core unchanged")
    core = project_core(document, original, index)
    if core != approved_core["core"]:
        raise ValueError("approved DSP core projection no longer matches original IR")
    selected = set(document["core_node_ids"])
    blocks = {block["id"]: block for block in index["blocks"]}
    core_nodes = core["nodes"]
    core_variables = core["variables"]
    internal = core["connections"]
    incoming = core["boundary_inputs"]
    outgoing = core["boundary_outputs"]
    plan = document["simulation_plan"]
    adapters = plan["adapter_nodes"]
    if selected & {node.get("id") for node in adapters}:
        raise ValueError("adapter node ID collides with DSP core")
    if {item["id"] for item in core_variables} & {
        item.get("id") for item in plan["variables"]
    }:
        raise ValueError("simulation variable ID collides with original core variable")
    for node in adapters:
        block = blocks.get(node.get("block_id"))
        if block is None:
            raise ValueError(
                f"unknown simulation adapter block: {node.get('block_id')}"
            )
        if _external_device_or_network(node["block_id"], block):
            raise ValueError(
                f"simulation adapter cannot access hardware or GUI: {node['id']}"
            )
    ingress = {(edge["to"]["node"], edge["to"]["port"]) for edge in incoming}
    egress = {(edge["from"]["node"], edge["from"]["port"]) for edge in outgoing}
    supplied = Counter(
        (edge["to"]["node"], edge["to"]["port"])
        for edge in plan["adapter_connections"]
        if edge["to"]["node"] in selected
    )
    captured = {
        (edge["from"]["node"], edge["from"]["port"])
        for edge in plan["adapter_connections"]
        if edge["from"]["node"] in selected
    }
    if (
        set(supplied) != ingress
        or any(count != 1 for count in supplied.values())
        or captured != egress
    ):
        raise ValueError(
            "simulation adapters must cover every original DSP boundary exactly"
        )
    for edge in plan["adapter_connections"]:
        if edge["from"]["node"] in selected and edge["to"]["node"] in selected:
            raise ValueError("simulation plan cannot edit an internal DSP edge")
    graph = {
        "schema_version": "flowgraph-ir/v1",
        "intent": "Offline DSP experiment for " + original["intent"],
        "target": copy.deepcopy(original["target"]),
        "provenance": copy.deepcopy(original["provenance"]),
        "hardware_binding": {"required": False, "devices": []},
        "assets": copy.deepcopy(plan["assets"]),
        "variables": core_variables + copy.deepcopy(plan["variables"]),
        "nodes": core_nodes + copy.deepcopy(adapters),
        "connections": internal + copy.deepcopy(plan["adapter_connections"]),
        "unresolved": [],
        "assumptions": [],
        "validation": {"status": "not_run"},
    }
    FlowgraphReferenceValidator().validate(graph, index, environment)
    forward: dict[str, set[str]] = {}
    for edge in graph["connections"]:
        forward.setdefault(edge["from"]["node"], set()).add(edge["to"]["node"])

    def reaches(start: str, targets: set[str]) -> bool:
        seen, pending = set(), [start]
        while pending:
            node_id = pending.pop()
            if node_id in targets:
                return True
            if node_id not in seen:
                seen.add(node_id)
                pending.extend(forward.get(node_id, ()))
        return False

    asset_users: dict[str, set[str]] = {}
    for node in adapters:
        for binding in node["parameters"].values():
            if binding["kind"] == "asset_ref":
                asset_users.setdefault(binding["asset_id"], set()).add(node["id"])
    fixture_ids = {fixture["asset_id"] for fixture in plan["fixtures"]}
    if len(fixture_ids) != len(plan["fixtures"]):
        raise ValueError("duplicate fixture asset_id")
    input_assets = {
        asset["id"] for asset in plan["assets"] if asset["direction"] == "input"
    }
    if fixture_ids != input_assets:
        raise ValueError(
            "every simulation input must have an Analyst-generated fixture"
        )
    for asset in plan["assets"]:
        fixture_uri = f"fixture://{asset['id']}"
        if asset["direction"] == "input" and asset["path"] != fixture_uri:
            raise ValueError(
                f"simulation input must use an Analyst-generated fixture: {asset['id']}"
            )
        users = asset_users.get(asset["id"], set())
        if not users:
            raise ValueError(f"simulation asset has no adapter node: {asset['id']}")
        if asset["direction"] == "input" and not any(
            reaches(node, selected) for node in users
        ):
            raise ValueError(f"simulation input bypasses the DSP core: {asset['id']}")
        if asset["direction"] == "output" and not any(
            reaches(core_node, users) for core_node in selected
        ):
            raise ValueError(f"simulation output bypasses the DSP core: {asset['id']}")
    outputs = {
        asset["id"] for asset in plan["assets"] if asset["direction"] == "output"
    }
    if not outputs:
        raise ValueError("simulation plan requires an output capture")
    for prediction in plan["predictions"]:
        if prediction["asset_id"] not in outputs:
            raise ValueError("prediction must refer to an output asset")
        if "minimum" in prediction and prediction["minimum"] > prediction["maximum"]:
            raise ValueError("prediction minimum exceeds maximum")
    signal_metrics = {
        "dominant_frequency_hz",
        "peak_amplitude",
        "rms_amplitude",
        "mean_amplitude",
        "clipped_samples",
    }
    for output_id in outputs:
        if not any(
            item["asset_id"] == output_id
            and (plan.get("measurement_program") or item["metric"] in signal_metrics)
            for item in plan["predictions"]
        ):
            raise ValueError(f"output needs a signal-behavior prediction: {output_id}")
    fixture_users = {
        node for asset_id in fixture_ids for node in asset_users.get(asset_id, set())
    }
    fixture_reachable: set[str] = set()
    pending = list(fixture_users)
    while pending:
        node_id = pending.pop()
        if node_id not in fixture_reachable:
            fixture_reachable.add(node_id)
            pending.extend(forward.get(node_id, ()))
    if any(
        reaches(node["id"], selected) and node["id"] not in fixture_reachable
        for node in adapters
    ):
        raise ValueError(
            "every simulation path into the DSP core must originate from a generated fixture"
        )
    return core, graph


def validate_predictions(document: dict[str, Any]) -> None:
    plan = document["simulation_plan"]
    if document.get("schema_version") == "dsp-experiment/v3":
        plan = {**plan, "assets": document["simulation_flowgraph"]["assets"]}
    if plan.get("measurement_program"):
        validate_measurement_program(plan)
        outputs = {
            asset["id"] for asset in plan["assets"] if asset["direction"] == "output"
        }
        contract = {item["asset_id"] for item in plan["measurement_program"]["outputs"]}
        if outputs != contract:
            raise ValueError(
                "measurement contract must cover exactly the declared output assets"
            )
        if any("value_type" not in prediction for prediction in plan["predictions"]):
            raise ValueError("Analyst-defined predictions must declare value_type")
        return
    assets = {a["id"]: a for a in plan["assets"]}
    raw = {"frames", "bytes", "mean_amplitude", "rms_amplitude", "peak_amplitude"}
    wav = raw | {
        "sample_rate_hz",
        "duration_seconds",
        "dominant_frequency_hz",
        "clipped_samples",
    }
    for prediction in plan["predictions"]:
        asset = assets.get(prediction["asset_id"])
        if asset is None:
            raise ValueError("prediction must refer to a declared output asset")
        suffix = Path(asset["path"]).suffix.lower()
        supported = (
            wav
            if suffix == ".wav"
            else raw
            if suffix in {".f32", ".cf32"}
            else {"bytes"}
        )
        if prediction["metric"] not in supported:
            raise ValueError(
                f"metric {prediction['metric']} is not measurable for {suffix or 'this capture format'}"
            )
