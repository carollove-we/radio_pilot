from __future__ import annotations

import copy
import hashlib
import inspect
import json
import math
import os
import struct
import tempfile
import wave
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from gnu_radio_artifact_schema import (
    validate_dsp_analysis,
    validate_dsp_compile_report,
    validate_dsp_experiment,
    validate_dsp_experiment_review,
    validate_dsp_simulation_report,
)
from gnu_radio_artifact_schema.validator import _validate
from gnu_radio_compile.compiler import GrcCompiler, _json, _semantic_grc, _sha256
from gnu_radio_flowgraph_ir.current import require_current_ir
from gnu_radio_flowgraph_ir.validator import FlowgraphReferenceValidator
from gnu_radio_grc.emitter import GrcEmitter
from gnu_radio_review import ReviewerClearanceResolver
from gnu_radio_review.evidence import (
    EvidenceError,
    EvidenceReader,
    reference_index,
    require_approval,
)
from gnu_radio_review.task_spec import TaskSpecStore
from gnu_radio_simulation.runner import SimulationRunner, _wav_metrics
from gnu_radio_validation import depend, temporary_evidence, validated, verified

from .fixture_cache import FixtureCache
from .measurements import (
    measure_program,
    prediction_check,
    validate_measurement_program,
    verify_measurement_evidence,
)


def _id(prefix: str, value: dict[str, Any]) -> str:
    content = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return f"{prefix}-{hashlib.sha256(content.encode()).hexdigest()[:16]}"


def _write_new(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    if path.exists():
        if path.read_text(encoding="utf-8") != payload:
            raise ValueError(f"refusing to overwrite a different artifact: {path}")
        return
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=".artifact-", delete=False) as stream:
        staged = Path(stream.name)
        stream.write(payload)
    try:
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def _write_pointer(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=".pointer-", delete=False) as stream:
        staged = Path(stream.name)
        stream.write(payload)
    try:
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _raw_metrics(path: Path) -> dict[str, Any]:
    """Small, format-labelled observations; these are not an automatic DSP verdict."""
    if path.suffix.lower() == ".wav":
        return _wav_metrics(path)
    if path.suffix.lower() not in {".f32", ".cf32"}:
        return {}
    import numpy as np

    values = np.fromfile(path, dtype="<f4", count=2_000_000)
    if path.suffix.lower() == ".cf32":
        if len(values) % 2:
            values = values[:-1]
        values = values[::2] + 1j * values[1::2]
    if not len(values):
        return {"frames": 0}
    magnitudes = np.abs(values)
    return {
        "frames": len(values), "peak_amplitude": float(magnitudes.max()),
        "rms_amplitude": float(np.sqrt(np.mean(magnitudes.astype(np.float64) ** 2))),
        "mean_amplitude": float(np.mean(values.real)),
    }


def _measure(path: Path) -> tuple[dict[str, Any], str | None]:
    try:
        return _raw_metrics(path), None
    except (OSError, ValueError, EOFError, wave.Error) as error:
        return {}, str(error)


def _simulation_outcome(runtime: dict[str, Any], outputs: list[dict[str, Any]],
                        checks: list[dict[str, Any]]) -> str:
    if runtime["timed_out"]:
        return "timed_out"
    if runtime["exit_code"] != 0:
        return "runtime_failed"
    if any(not item["exists"] or item.get("bytes", 0) == 0 for item in outputs):
        return "output_missing"
    if any("measurement_error" in item for item in outputs):
        return "measurement_failed"
    if not all(check["passed"] for check in checks):
        return "prediction_mismatch"
    return "passed"


def _capture_contract(outputs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"asset_id": output["id"], "path": output["path"],
             "format": output.get("format", Path(output["path"]).suffix.lstrip(".")),
             "metadata": output.get("metadata", {})} for output in outputs]


def _prediction_checks(plan: dict[str, Any], observed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    actual = {item["asset_id"]: item for item in observed}
    checks = []
    for prediction in plan["predictions"]:
        item = actual[prediction["asset_id"]]
        metrics = item.get("metrics", {})
        if not plan.get("measurement_program") and prediction["metric"] == "bytes":
            metrics = {**metrics, "bytes": item.get("bytes")}
        value = metrics.get(prediction["metric"])
        checks.append({"prediction": prediction, "observed": value,
                       "passed": prediction["metric"] in metrics and prediction_check(prediction, value)})
    return checks


def _external_device_or_network(block_id: str, block: dict[str, Any]) -> bool:
    name = block_id.lower()
    return (block.get("semantics", {}).get("hardware_related", False) or
            name.startswith(("qtgui_", "audio_", "video_", "uhd_", "soapy_",
                             "osmosdr_", "iio_", "zeromq_")) or
            any(token in name for token in ("_udp_", "_tcp_", "_socket_")))


def _fixture_bytes(spec: dict[str, Any]) -> bytes:
    numbers = (spec["sample_rate_hz"], spec["frequency_hz"], spec["amplitude"],
               spec["offset_real"], spec["offset_imag"], spec["phase_rad"])
    if not all(isinstance(value, (int, float)) and math.isfinite(value) for value in numbers):
        raise ValueError("fixture numeric fields must be finite")
    rate, frequency = spec["sample_rate_hz"], spec["frequency_hz"]
    if rate <= 0 or frequency < 0 or frequency >= rate / 2:
        raise ValueError("fixture frequency must lie within [0, Nyquist)")
    if spec["amplitude"] < 0 or not 1 <= spec["sample_count"] <= 1_000_000:
        raise ValueError("fixture amplitude/sample_count is outside supported range")
    if spec["waveform"] == "complex_exponential" and spec["sample_format"] != "cf32_le":
        raise ValueError("complex exponential fixture requires cf32_le")
    if spec["sample_format"] == "f32_le" and spec["offset_imag"] != 0:
        raise ValueError("real float32 fixture cannot represent an imaginary offset")
    result = bytearray()
    for sample in range(spec["sample_count"]):
        phase = 2 * math.pi * frequency * sample / rate + spec["phase_rad"]
        real = spec["offset_real"] + spec["amplitude"] * math.cos(phase)
        imaginary = spec["offset_imag"] + (
            spec["amplitude"] * math.sin(phase)
            if spec["waveform"] == "complex_exponential" else 0.0
        )
        if not math.isfinite(real) or not math.isfinite(imaginary):
            raise ValueError("fixture generated a non-finite sample")
        try:
            if spec["sample_format"] == "cf32_le":
                result.extend(struct.pack("<ff", real, imaginary))
            else:
                result.extend(struct.pack("<f", real))
        except (OverflowError, struct.error) as error:
            raise ValueError("fixture samples exceed float32 range") from error
    return bytes(result)


_FIXTURE_IMPLEMENTATION = hashlib.sha256(inspect.getsource(_fixture_bytes).encode()).hexdigest()


def _fixture_digest(serialized_spec: str, cache_dir: Path) -> str:
    return FixtureCache(cache_dir, _FIXTURE_IMPLEMENTATION).expected(json.loads(serialized_spec), _fixture_bytes)


class DspExperimentWorkflow:
    """Review an exact core, then separately review and run its frozen experiment."""

    FIXTURE_GENERATOR = "analytical-tone/v1"
    CAPTURE_LAYOUT = "task-relative-output/v1"

    def __init__(self, state_dir: Path, task_id: str, block_index: Path,
                 environment: Path, timeout_seconds: int = 30, *,
                 expected_ir_id: str | None = None,
                 expected_experiment_id: str | None = None,
                 expected_review_id: str | None = None,
                 output_callback=None):
        self.state_dir = Path(state_dir).resolve()
        self.task_id = task_id
        self.block_index = Path(block_index)
        self.environment = Path(environment)
        self.output_callback = output_callback
        self.expected_ir_id = expected_ir_id
        self.expected_experiment_id = expected_experiment_id
        self.expected_review_id = expected_review_id
        if self.state_dir.name != task_id:
            raise ValueError("state directory name does not match task ID")
        GrcEmitter._graph_id(task_id)
        if not 1 <= timeout_seconds <= 120:
            raise ValueError("timeout must be between 1 and 120 seconds")
        self.timeout_seconds = timeout_seconds

    @verified
    def _original(self) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
        clearance = _json(self.state_dir / "reviewer-clearance.json")
        index, environment = _json(self.block_index), _json(self.environment)
        original = ReviewerClearanceResolver().resolve_from_history(
            clearance, self.state_dir / "flowgraphs", self.state_dir / "reviews",
            index, environment,
        )
        require_current_ir(self.state_dir, original["artifact"]["ir_id"])
        if (self.expected_ir_id is not None and
            self.expected_ir_id != original["artifact"]["ir_id"]):
            raise ValueError("expected IR ID differs from the active approved IR")
        return original, clearance, index, environment

    @staticmethod
    def _project_core(document: dict[str, Any], original: dict[str, Any],
                      index: dict[str, Any]) -> dict[str, Any]:
        if document["flowgraph_ir_id"] != original["artifact"]["ir_id"]:
            raise ValueError("DSP core refers to a different original IR")
        selected = set(document["core_node_ids"])
        all_nodes = {node["id"]: node for node in original["nodes"]}
        if selected - all_nodes.keys():
            raise ValueError("DSP core names an unknown original node")
        blocks = {block["id"]: block for block in index["blocks"]}
        core_nodes = [copy.deepcopy(node) for node in original["nodes"] if node["id"] in selected]
        for node in core_nodes:
            block = blocks[node["block_id"]]
            if (_external_device_or_network(node["block_id"], block) or
                "_file_" in node["block_id"] or "wavfile_" in node["block_id"] or
                any(str(param.get("dtype", "")).startswith("file_") for param in block["parameters"])):
                raise ValueError(f"core node has hardware/GUI/file side effects: {node['id']}")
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
            raise ValueError("DSP core must expose at least one original input and output boundary")
        core_variables = [copy.deepcopy(item) for item in original["variables"] if any(
            binding.get("kind") == "variable_ref" and binding.get("variable_id") == item["id"]
            for node in core_nodes for binding in node["parameters"].values()
        )]
        core = {
            "schema_version": "dsp-core-ir/v1", "flowgraph_ir_id": document["flowgraph_ir_id"],
            "nodes": core_nodes, "connections": internal, "variables": core_variables,
            "boundary_inputs": incoming, "boundary_outputs": outgoing,
        }
        return core

    @staticmethod
    def _core_id(document: dict[str, Any], clearance: dict[str, Any],
                 task_spec: dict[str, Any]) -> str:
        return _id("dsp-core", {
            "document": document,
            "original_clearance_id": clearance["artifact"]["clearance_id"],
            "task_spec_id": task_spec["task_spec_id"],
            "active_ir_epoch": clearance.get("active_ir_epoch"),
        })

    @validated
    def core_submit(self, document: dict[str, Any]) -> dict[str, Any]:
        _validate(document, "dsp-core-selection-v1.schema.json", "DSP core selection")
        original, clearance, index, _ = self._original()
        task_spec = TaskSpecStore().load(self.state_dir)
        core = self._project_core(document, original, index)
        core_id = self._core_id(document, clearance, task_spec)
        artifact = {
            "document": copy.deepcopy(document), "core": core,
            "artifact": {
                "core_id": core_id,
                "original_clearance_id": clearance["artifact"]["clearance_id"],
                "task_spec_id": task_spec["task_spec_id"],
                "active_ir_epoch": clearance.get("active_ir_epoch"),
                "recorded_at": _now(),
            },
        }
        history = self.state_dir / "dsp-cores" / core_id / "core.json"
        if history.is_file():
            prior = _json(history)
            if (prior.get("document") != document or prior.get("core") != core or
                prior.get("artifact", {}).get("core_id") != core_id or
                prior.get("artifact", {}).get("original_clearance_id") != clearance["artifact"]["clearance_id"] or
                prior.get("artifact", {}).get("task_spec_id") != task_spec["task_spec_id"] or
                prior.get("artifact", {}).get("active_ir_epoch") != clearance.get("active_ir_epoch")):
                raise ValueError("existing DSP core content differs from submitted selection")
            artifact = prior
        previous_path = self.state_dir / "dsp-core.json"
        previous_id = _json(previous_path)["artifact"]["core_id"] if previous_path.is_file() else None
        _write_new(history, artifact)
        _write_pointer(previous_path, artifact)
        if previous_id != core_id:
            for name in ("dsp-core-review.json", "dsp-experiment.json",
                         "dsp-experiment-review.json", "dsp-analysis.json"):
                (self.state_dir / name).unlink(missing_ok=True)
        return {"task_id": self.task_id, "flowgraph_ir_id": document["flowgraph_ir_id"],
                "core_id": core_id, "artifact_path": str(history),
                "status": "awaiting_core_review"}

    @verified
    def _core(self) -> dict[str, Any]:
        artifact = _json(self.state_dir / "dsp-core.json")
        document = artifact["document"]
        _validate(document, "dsp-core-selection-v1.schema.json", "DSP core selection")
        original, clearance, index, _ = self._original()
        task_spec = TaskSpecStore().load(self.state_dir)
        core = self._project_core(document, original, index)
        core_id = self._core_id(document, clearance, task_spec)
        if (artifact["artifact"].get("core_id") != core_id or
            artifact["artifact"].get("original_clearance_id") != clearance["artifact"]["clearance_id"] or
            artifact["artifact"].get("task_spec_id") != task_spec["task_spec_id"] or
            artifact["artifact"].get("active_ir_epoch") != clearance.get("active_ir_epoch") or
            artifact["core"] != core):
            raise ValueError("DSP core was modified or made stale after recording")
        history = self.state_dir / "dsp-cores" / core_id / "core.json"
        if _json(history) != artifact:
            raise ValueError("DSP core history differs from current pointer")
        return artifact

    @verified
    def _core_review(self, optional: bool = False) -> dict[str, Any] | None:
        path = self.state_dir / "dsp-core-review.json"
        depend(path)
        if not path.is_file():
            if optional:
                return None
            raise ValueError("DSP core has not received an independent review")
        review = _json(path)
        core = self._core()
        document = review["document"]
        _validate(document, "dsp-core-review-v1.schema.json", "DSP core review")
        if document["core_id"] != core["artifact"]["core_id"]:
            if optional:
                return None
            raise ValueError("DSP core review is stale")
        if (document["flowgraph_ir_id"] != core["document"]["flowgraph_ir_id"] or
            review["core_review_id"] != _id("dsp-core-review", document)):
            raise ValueError("DSP core review was modified after recording")
        history = self.state_dir / "dsp-cores" / document["core_id"] / "reviews" / f"{review['core_review_id']}.json"
        if _json(history) != review:
            raise ValueError("DSP core review history was modified")
        return review

    @verified
    def core_context(self) -> dict[str, Any]:
        depend(self.state_dir / "dsp-core.json")
        original, clearance, index, _ = self._original()
        task_spec = TaskSpecStore().load(self.state_dir)
        selected = {node['block_id'] for node in original['nodes']}
        evidence = {
            "original_approval": clearance,
            "resolved_ports": FlowgraphReferenceValidator().resolve_ports(original, index),
            "block_descriptions": [block for block in index['blocks'] if block['id'] in selected],
            "fixture_contract": {
                "generator": self.FIXTURE_GENERATOR,
                "theta": "2*pi*frequency_hz*n/sample_rate_hz + phase_rad",
                "real": "offset_real + amplitude*cos(theta)",
                "imaginary": "offset_imag + amplitude*sin(theta) for complex_exponential; otherwise offset_imag",
                "encoding": "little-endian float32; cf32_le stores interleaved real and imaginary",
            },
            "measurement_contract": {
                "owner": "Analyst defines metric names, JSON value types, frozen expected values or ranges, units and measurement source; there is no predefined metric-name list.",
                "program": "simulation_plan.measurement_program: language=python, source defines measure(captures) returning {asset_id: {metric_name: JSON_value}}, outputs declares each metric name and value_type. captures maps asset_id to path/format/metadata; predictions are never passed to the measurement worker.",
                "types": ["number", "integer", "boolean", "string", "array", "object", "null"],
                "prediction": "asset_id, metric, value_type, derivation, optional units; either minimum/maximum or expected plus abs_tolerance/rel_tolerance. Derive before execution; independently review code and output contract.",
                "delivery": "Cite simulation_report_id in the terminal report; omit prediction_results. The host attaches exact verified prediction_checks, preserving all frozen types, predictions and observations without retranscription.",
                "provenance": "Measured quantities must come from actual captured output. Raw files do not encode sample rate; if a method uses declared timing metadata, explain its provenance instead of claiming it was measured from the file.",
                "execution": "Reviewed source runs in a separate bounded uv Python host process. Source, captures, output JSON and logs are hashed. A source/type/expected-value change needs a new experiment and review.",
            },
        }
        if not (self.state_dir / "dsp-core.json").is_file():
            return {**evidence, "task_id": self.task_id, "original_ir": original,
                    "task_spec": task_spec, "core": None,
                    "core_review_required": None, "core_review": None}
        core = self._core()
        review = self._core_review(optional=True)
        return {**evidence, "task_id": self.task_id, "original_ir": original,
                "task_spec": task_spec, "core": core,
                "core_review_required": review is None, "core_review": review}

    @validated
    def core_review(self, document: dict[str, Any], *, reviewer_session: str | None = None,
                    evidence_receipt: str | None = None) -> dict[str, Any]:
        _validate(document, "dsp-core-review-v1.schema.json", "DSP core review")
        core = self._core()
        if (document["flowgraph_ir_id"] != core["document"]["flowgraph_ir_id"] or
            document["core_id"] != core["artifact"]["core_id"]):
            raise ValueError("review does not match the current DSP core")
        if document["verdict"] == "approved" and document["findings"]:
            raise ValueError("approved DSP core cannot contain unresolved findings")
        if document["verdict"] != "approved" and not document["findings"]:
            raise ValueError("non-approved DSP core review requires a finding")
        reader = EvidenceReader(self.state_dir, "core", self.core_context(),
                                TaskSpecStore().load(self.state_dir))
        proof = reader.approve(reviewer_session, evidence_receipt) if document["verdict"] == "approved" else None
        review = {"document": copy.deepcopy(document),
                  "core_review_id": _id("dsp-core-review", document), "recorded_at": _now()}
        path = self.state_dir / "dsp-cores" / document["core_id"] / "reviews" / f"{review['core_review_id']}.json"
        if path.is_file():
            prior = _json(path)
            if prior.get("document") != document:
                raise ValueError("existing DSP core review content differs from submitted review")
            review = prior
        previous_path = self.state_dir / "dsp-core-review.json"
        previous_id = _json(previous_path)["core_review_id"] if previous_path.is_file() else None
        _write_new(path, review)
        _write_pointer(previous_path, review)
        if proof is not None:
            reader.bind(review["core_review_id"], proof)
        if previous_id != review["core_review_id"]:
            for name in ("dsp-experiment.json", "dsp-experiment-review.json", "dsp-analysis.json"):
                (self.state_dir / name).unlink(missing_ok=True)
        return {"task_id": self.task_id, "flowgraph_ir_id": document["flowgraph_ir_id"],
                "core_id": document["core_id"], "core_review_id": review["core_review_id"],
                "verdict": document["verdict"]}

    @verified
    def _approved_core(self) -> tuple[dict[str, Any], dict[str, Any]]:
        core, review = self._core(), self._core_review()
        assert review is not None
        if review["document"]["verdict"] != "approved":
            raise ValueError("DSP core has not been approved")
        return core, review

    @staticmethod
    def _check_input_basis(document: dict[str, Any], original: dict[str, Any],
                           task_spec: dict[str, Any]) -> None:
        basis = document["simulation_plan"]["input_basis"]
        def invalid(message: str):
            refs = reference_index(task_spec)
            raise EvidenceError(message, scope="task", task_id=task_spec["task_id"],
                                task_spec_id=task_spec["task_spec_id"],
                                original_user_message_id=refs["original_user_message_id"],
                                latest_user_message_id=refs["latest_user_message_id"])
        if basis["task_spec_id"] != task_spec["task_spec_id"]:
            invalid("simulation input basis does not cite the current TaskSpec")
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

    @staticmethod
    def _materialize(document: dict[str, Any], original: dict[str, Any],
                     index: dict[str, Any], environment: dict[str, Any],
                     approved_core: dict[str, Any],
                     task_spec: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        validate_dsp_experiment(document)
        DspExperimentWorkflow._check_input_basis(document, original, task_spec)
        if (document["flowgraph_ir_id"] != original["artifact"]["ir_id"] or
            document["core_id"] != approved_core["artifact"]["core_id"] or
            document["core_node_ids"] != approved_core["document"]["core_node_ids"]):
            raise ValueError("DSP experiment must use the approved core unchanged")
        core = DspExperimentWorkflow._project_core(document, original, index)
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
        if {item["id"] for item in core_variables} & {item.get("id") for item in plan["variables"]}:
            raise ValueError("simulation variable ID collides with original core variable")
        for node in adapters:
            block = blocks.get(node.get("block_id"))
            if block is None:
                raise ValueError(f"unknown simulation adapter block: {node.get('block_id')}")
            if _external_device_or_network(node["block_id"], block):
                raise ValueError(f"simulation adapter cannot access hardware or GUI: {node['id']}")
        ingress = {(edge["to"]["node"], edge["to"]["port"]) for edge in incoming}
        egress = {(edge["from"]["node"], edge["from"]["port"]) for edge in outgoing}
        supplied = Counter((edge["to"]["node"], edge["to"]["port"]) for edge in plan["adapter_connections"]
                           if edge["to"]["node"] in selected)
        captured = {(edge["from"]["node"], edge["from"]["port"]) for edge in plan["adapter_connections"]
                    if edge["from"]["node"] in selected}
        if set(supplied) != ingress or any(count != 1 for count in supplied.values()) or captured != egress:
            raise ValueError("simulation adapters must cover every original DSP boundary exactly")
        for edge in plan["adapter_connections"]:
            if edge["from"]["node"] in selected and edge["to"]["node"] in selected:
                raise ValueError("simulation plan cannot edit an internal DSP edge")
        graph = {
            "schema_version": "flowgraph-ir/v1", "intent": "Offline DSP experiment for " + original["intent"],
            "target": copy.deepcopy(original["target"]),
            "provenance": copy.deepcopy(original["provenance"]),
            "hardware_binding": {"required": False, "devices": []},
            "assets": copy.deepcopy(plan["assets"]),
            "variables": core_variables + copy.deepcopy(plan["variables"]),
            "nodes": core_nodes + copy.deepcopy(adapters),
            "connections": internal + copy.deepcopy(plan["adapter_connections"]),
            "unresolved": [], "assumptions": [], "validation": {"status": "not_run"},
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
        input_assets = {asset["id"] for asset in plan["assets"]
                        if asset["direction"] == "input"}
        if fixture_ids != input_assets:
            raise ValueError("every simulation input must have an Analyst-generated fixture")
        for asset in plan["assets"]:
            fixture_uri = f"fixture://{asset['id']}"
            if asset["direction"] == "input" and asset["path"] != fixture_uri:
                raise ValueError(f"simulation input must use an Analyst-generated fixture: {asset['id']}")
            users = asset_users.get(asset["id"], set())
            if not users:
                raise ValueError(f"simulation asset has no adapter node: {asset['id']}")
            if asset["direction"] == "input" and not any(reaches(node, selected) for node in users):
                raise ValueError(f"simulation input bypasses the DSP core: {asset['id']}")
            if asset["direction"] == "output" and not any(
                reaches(core_node, users) for core_node in selected
            ):
                raise ValueError(f"simulation output bypasses the DSP core: {asset['id']}")
        outputs = {asset["id"] for asset in plan["assets"] if asset["direction"] == "output"}
        if not outputs:
            raise ValueError("simulation plan requires an output capture")
        for prediction in plan["predictions"]:
            if prediction["asset_id"] not in outputs:
                raise ValueError("prediction must refer to an output asset")
            if "minimum" in prediction and prediction["minimum"] > prediction["maximum"]:
                raise ValueError("prediction minimum exceeds maximum")
        signal_metrics = {"dominant_frequency_hz", "peak_amplitude", "rms_amplitude",
                          "mean_amplitude", "clipped_samples"}
        for output_id in outputs:
            if not any(item["asset_id"] == output_id and (plan.get("measurement_program") or item["metric"] in signal_metrics)
                       for item in plan["predictions"]):
                raise ValueError(f"output needs a signal-behavior prediction: {output_id}")
        fixture_users = {node for asset_id in fixture_ids
                         for node in asset_users.get(asset_id, set())}
        fixture_reachable: set[str] = set()
        pending = list(fixture_users)
        while pending:
            node_id = pending.pop()
            if node_id not in fixture_reachable:
                fixture_reachable.add(node_id)
                pending.extend(forward.get(node_id, ()))
        if any(reaches(node["id"], selected) and node["id"] not in fixture_reachable
               for node in adapters):
            raise ValueError("every simulation path into the DSP core must originate from a generated fixture")
        return core, graph

    def _experiment_id(self, document: dict[str, Any], clearance_id: str) -> str:
        return _id("dsp-experiment", {"document": document,
                                      "original_clearance_id": clearance_id,
                                      "fixture_generator": self.FIXTURE_GENERATOR,
                                      "capture_layout": self.CAPTURE_LAYOUT})

    def _attach_fixtures(self, document: dict[str, Any], graph: dict[str, Any],
                         experiment_id: str, create: bool) -> None:
        assets = {asset["id"]: asset for asset in graph["assets"]}
        for fixture in document["simulation_plan"]["fixtures"]:
            asset = assets[fixture["asset_id"]]
            cache_dir = self.state_dir / "fixture-digests"
            expected = None
            # Creation and later reads share the same generation evidence.
            cache = FixtureCache(cache_dir, _FIXTURE_IMPLEMENTATION)
            suffix = ".cf32" if fixture["sample_format"] == "cf32_le" else ".f32"
            filename = hashlib.sha256(asset["id"].encode()).hexdigest()[:16] + suffix
            path = self.state_dir / "dsp-experiments" / experiment_id / "fixtures" / filename
            if create and not path.exists():
                expected = _fixture_bytes(fixture)
                cache.put(fixture, hashlib.sha256(expected).hexdigest())
            digest = (
                hashlib.sha256(expected).hexdigest() if expected is not None else
                _fixture_digest(json.dumps(fixture, sort_keys=True, separators=(",", ":")), cache_dir)
            )
            if "sha256" in asset and asset["sha256"] != digest:
                raise ValueError(f"fixture hash differs from declared input: {asset['id']}")
            if create:
                path.parent.mkdir(parents=True, exist_ok=True)
                if not path.exists():
                    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".fixture-",
                                                     delete=False) as stream:
                        staged = Path(stream.name)
                        stream.write(expected)
                    try:
                        os.replace(staged, path)
                    finally:
                        staged.unlink(missing_ok=True)
            if not path.is_file() or path.is_symlink() or _sha256(path) != digest:
                raise ValueError(f"generated DSP fixture missing or modified: {path}")
            asset["path"] = str(path)
            asset["sha256"] = digest

    @staticmethod
    def _attach_output_paths(document: dict[str, Any], graph: dict[str, Any]) -> None:
        """Use cwd-relative captures so direct execution never writes to host /tmp."""
        declared = {asset["id"]: asset for asset in document["simulation_plan"]["assets"]}
        for asset in graph["assets"]:
            if asset["direction"] != "output":
                continue
            requested = Path(declared[asset["id"]]["path"])
            if (not requested.is_absolute() or requested == Path("/tmp") or
                Path("/tmp") not in requested.parents or ".." in requested.parts):
                raise ValueError("simulation output capture must be declared under /tmp")
            filename = hashlib.sha256(asset["id"].encode()).hexdigest()[:16] + requested.suffix.lower()
            asset["path"] = str(Path("outputs") / filename)

    @staticmethod
    def _check_measurable_predictions(document: dict[str, Any]) -> None:
        plan = document['simulation_plan']
        if plan.get('measurement_program'):
            validate_measurement_program(plan)
            outputs = {asset['id'] for asset in plan['assets'] if asset['direction'] == 'output'}
            contract = {item['asset_id'] for item in plan['measurement_program']['outputs']}
            if outputs != contract:
                raise ValueError('measurement contract must cover exactly the declared output assets')
            if any('value_type' not in prediction for prediction in plan['predictions']):
                raise ValueError('Analyst-defined predictions must declare value_type')
            return
        assets = {a['id']: a for a in plan['assets']}
        raw = {'frames', 'bytes', 'mean_amplitude', 'rms_amplitude', 'peak_amplitude'}
        wav = raw | {'sample_rate_hz', 'duration_seconds', 'dominant_frequency_hz', 'clipped_samples'}
        for prediction in plan['predictions']:
            asset = assets.get(prediction['asset_id'])
            if asset is None:
                raise ValueError('prediction must refer to a declared output asset')
            suffix = Path(asset['path']).suffix.lower()
            supported = wav if suffix == '.wav' else raw if suffix in {'.f32', '.cf32'} else {'bytes'}
            if prediction['metric'] not in supported:
                raise ValueError(f"metric {prediction['metric']} is not measurable for {suffix or 'this capture format'}")

    @validated
    def submit(self, document: dict[str, Any]) -> dict[str, Any]:
        original, clearance, index, environment = self._original()
        approved_core, core_review = self._approved_core()
        validate_dsp_experiment(document)
        if not document["simulation_plan"].get("measurement_program"):
            raise ValueError("new experiments require an Analyst-defined measurement_program; legacy measurements are only supported when reading existing artifacts")
        self._check_measurable_predictions(document)
        if document["core_review_id"] != core_review["core_review_id"]:
            raise ValueError("DSP experiment must cite the current approved core review")
        task_spec = TaskSpecStore().load(self.state_dir)
        core, graph = self._materialize(document, original, index, environment,
                                        approved_core, task_spec)
        experiment_id = self._experiment_id(document, clearance["artifact"]["clearance_id"])
        self._attach_fixtures(document, graph, experiment_id, create=True)
        self._attach_output_paths(document, graph)
        self._assets({"document": document, "simulation_flowgraph": graph,
                      "artifact": {"experiment_id": experiment_id}})
        graph["artifact"] = {"ir_id": experiment_id}
        artifact = {
            "document": copy.deepcopy(document), "core": core, "simulation_flowgraph": graph,
            "artifact": {"experiment_id": experiment_id,
                         "original_clearance_id": clearance["artifact"]["clearance_id"],
                         "fixture_generator": self.FIXTURE_GENERATOR,
                         "recorded_at": _now()},
        }
        history = self.state_dir / "dsp-experiments" / experiment_id / "experiment.json"
        if history.is_file():
            prior = _json(history)
            if (prior.get("document") != document or prior.get("core") != core or
                prior.get("simulation_flowgraph") != graph):
                raise ValueError("existing DSP experiment content differs from submitted design")
            artifact = prior
        _write_new(history, artifact)
        _write_pointer(self.state_dir / "dsp-experiment.json", artifact)
        return {"task_id": self.task_id, "experiment_id": experiment_id,
                "flowgraph_ir_id": document["flowgraph_ir_id"], "artifact_path": str(history),
                "status": "awaiting_independent_review"}

    @verified
    def _experiment(self) -> dict[str, Any]:
        artifact = _json(self.state_dir / "dsp-experiment.json")
        document = artifact["document"]
        original, clearance, index, environment = self._original()
        approved_core, core_review = self._approved_core()
        if document["core_review_id"] != core_review["core_review_id"]:
            raise ValueError("DSP experiment refers to a stale core review")
        task_spec = TaskSpecStore().load(self.state_dir)
        core, graph = self._materialize(document, original, index, environment,
                                        approved_core, task_spec)
        experiment_id = self._experiment_id(document, clearance["artifact"]["clearance_id"])
        if self.expected_experiment_id is not None and self.expected_experiment_id != experiment_id:
            raise ValueError("expected experiment ID differs from the current experiment")
        self._attach_fixtures(document, graph, experiment_id, create=False)
        self._attach_output_paths(document, graph)
        graph["artifact"] = {"ir_id": experiment_id}
        if (artifact["artifact"]["experiment_id"] != experiment_id or
            artifact["artifact"]["original_clearance_id"] != clearance["artifact"]["clearance_id"] or
            artifact["artifact"]["fixture_generator"] != self.FIXTURE_GENERATOR or
            artifact["core"] != core or artifact["simulation_flowgraph"] != graph):
            raise ValueError("DSP experiment was modified after recording")
        history = self.state_dir / "dsp-experiments" / experiment_id / "experiment.json"
        if _json(history) != artifact:
            raise ValueError("DSP experiment history differs from current pointer")
        return artifact

    @verified
    def context(self) -> dict[str, Any]:
        depend(self.state_dir / "dsp-experiment.json")
        core_context = self.core_context()
        if not (self.state_dir / "dsp-experiment.json").is_file():
            return {**core_context, "experiment": None,
                    "review_required": None, "review": None}
        experiment = self._experiment()
        review = self._review(optional=True)
        needed = {n["block_id"] for n in experiment["simulation_flowgraph"]["nodes"]}
        blocks = {b["id"]: b for b in core_context["block_descriptions"]}
        blocks.update({b["id"]: b for b in _json(self.block_index)["blocks"] if b["id"] in needed})
        core_context["block_descriptions"] = list(blocks.values())
        core_context["simulation_ports"] = FlowgraphReferenceValidator().resolve_ports(
            experiment["simulation_flowgraph"], {"blocks": list(blocks.values())})
        return {**core_context, "experiment": experiment,
                "review_required": review is None,
                "review": review}

    @verified
    def _review(self, optional: bool = False) -> dict[str, Any] | None:
        return self._read_review(self._experiment(), optional)

    def _read_review(self, experiment: dict[str, Any], optional: bool = False) -> dict[str, Any] | None:
        path = self.state_dir / "dsp-experiment-review.json"
        depend(path)
        if not path.is_file():
            if optional:
                return None
            raise ValueError("DSP experiment has not received an independent review")
        review = _json(path)
        document = review["document"]
        validate_dsp_experiment_review(document)
        if document["experiment_id"] != experiment["artifact"]["experiment_id"]:
            if optional:
                return None
            raise ValueError("DSP experiment review is stale")
        if (document["flowgraph_ir_id"] != experiment["document"]["flowgraph_ir_id"] or
            review["review_id"] != _id("dsp-experiment-review", document)):
            raise ValueError("DSP experiment review was modified after recording")
        if self.expected_review_id is not None and self.expected_review_id != review["review_id"]:
            raise ValueError("expected review ID differs from the current experiment review")
        history = self.state_dir / "dsp-experiments" / document["experiment_id"] / "reviews" / f"{review['review_id']}.json"
        if _json(history) != review:
            raise ValueError("DSP experiment review history was modified")
        return review

    @verified
    def recorded_context(self) -> dict[str, Any]:
        """Current immutable metadata for display; never authorizes execution."""
        depend(self.state_dir / "dsp-experiment.json")
        base = self.core_context()
        if not (self.state_dir / "dsp-experiment.json").is_file():
            return {**base, "experiment": None, "review": None, "review_required": None}
        experiment = _json(self.state_dir / "dsp-experiment.json")
        document = experiment["document"]
        validate_dsp_experiment(document)
        original, clearance, _, _ = self._original()
        core, core_review = self._approved_core()
        self._check_input_basis(document, original, base["task_spec"])
        identity = self._experiment_id(document, clearance["artifact"]["clearance_id"])
        if (experiment["artifact"]["experiment_id"] != identity or
                document["flowgraph_ir_id"] != original["artifact"]["ir_id"] or
                document["core_id"] != core["artifact"]["core_id"] or
                document["core_review_id"] != core_review["core_review_id"] or
                document["core_node_ids"] != core["document"]["core_node_ids"] or
                experiment["core"] != core["core"] or
                experiment["artifact"]["original_clearance_id"] != clearance["artifact"]["clearance_id"] or
                _json(self.state_dir / "dsp-experiments" / identity / "experiment.json") != experiment):
            raise ValueError("recorded experiment does not match current immutable evidence")
        review = self._read_review(experiment, optional=True)
        return {**base, "experiment": experiment, "review": review, "review_required": review is None}

    @validated
    def review(self, document: dict[str, Any], *, reviewer_session: str | None = None,
               evidence_receipt: str | None = None) -> dict[str, Any]:
        validate_dsp_experiment_review(document)
        experiment = self._experiment()
        if (document["flowgraph_ir_id"] != experiment["document"]["flowgraph_ir_id"] or
            document["experiment_id"] != experiment["artifact"]["experiment_id"]):
            raise ValueError("review does not match the current DSP experiment")
        if document["verdict"] == "approved" and document["findings"]:
            raise ValueError("approved experiment cannot contain unresolved findings")
        reader = EvidenceReader(self.state_dir, "experiment", self.context(),
                                TaskSpecStore().load(self.state_dir))
        proof = reader.approve(reviewer_session, evidence_receipt) if document["verdict"] == "approved" else None
        review = {"document": copy.deepcopy(document),
                  "review_id": _id("dsp-experiment-review", document), "recorded_at": _now()}
        path = self.state_dir / "dsp-experiments" / document["experiment_id"] / "reviews" / f"{review['review_id']}.json"
        if path.is_file():
            prior = _json(path)
            if prior.get("document") != document:
                raise ValueError("existing DSP review content differs from submitted review")
            review = prior
        _write_new(path, review)
        _write_pointer(self.state_dir / "dsp-experiment-review.json", review)
        if proof is not None:
            reader.bind(review["review_id"], proof)
        return {"task_id": self.task_id, "experiment_id": document["experiment_id"],
                "review_id": review["review_id"], "verdict": document["verdict"],
                "artifact_path": str(path)}

    @verified
    def _approved(self, *, for_execution: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
        experiment, review = self._experiment(), self._review()
        self._check_measurable_predictions(experiment['document'])
        assert review is not None
        if review["document"]["verdict"] != "approved":
            raise ValueError("DSP experiment has not been approved by Reviewer")
        if for_execution:
            ids = {"original": self._original()[1]["review_id"],
                   "core": self._approved_core()[1]["core_review_id"],
                   "experiment": review["review_id"]}
            for scope, review_id in ids.items():
                require_approval(self.state_dir, scope, review_id, self.block_index, self.environment)
        return experiment, review

    def _stage_dir(self, experiment: dict[str, Any]) -> Path:
        return self.state_dir / "dsp-experiments" / experiment["artifact"]["experiment_id"]

    @validated
    def generate(self) -> dict[str, Any]:
        experiment, review = self._approved(for_execution=True)
        output = self._stage_dir(experiment) / "generated" / f"{self.task_id}.grc"
        result = GrcEmitter().emit(experiment["simulation_flowgraph"], self.task_id, output)
        result.update({"experiment_id": experiment["artifact"]["experiment_id"],
                       "experiment_review_id": review["review_id"], "stage": "dsp_simulation"})
        return result

    def _grc(self, experiment: dict[str, Any]) -> Path:
        grc = self._stage_dir(experiment) / "generated" / f"{self.task_id}.grc"
        if not grc.is_file() or grc.is_symlink():
            raise ValueError("approved DSP simulation GRC has not been generated")
        with tempfile.TemporaryDirectory(prefix="gra-dsp-grc-check-") as directory:
            expected = Path(directory) / grc.name
            GrcEmitter().emit(experiment["simulation_flowgraph"], self.task_id, expected)
            with temporary_evidence():
                expected_semantics = _semantic_grc(expected)
            if expected_semantics != _semantic_grc(grc):
                raise ValueError("DSP simulation GRC differs from approved experiment")
        return grc

    @validated
    def compile(self) -> dict[str, Any]:
        experiment, review = self._approved(for_execution=True)
        grc = self._grc(experiment)
        destination = self._stage_dir(experiment) / "compilation"
        if (destination / "report.json").is_file():
            return self.compile_get()
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".dsp-compile-", dir=destination.parent) as directory:
            staging = Path(directory)
            compiled = staging / "compiled"
            compiled.mkdir()
            result = GrcCompiler._command(GrcCompiler._compile_command(grc, compiled),
                                          staging, self.timeout_seconds)
            log = staging / "compile.log"
            log.write_text(result["stdout"] + result["stderr"], encoding="utf-8")
            python = compiled / f"{self.task_id.replace('-', '_')}.py"
            success = result["exit_code"] == 0 and not result["timed_out"] and python.is_file()
            report = {
                "schema_version": "dsp-compile-run/v1", "task_id": self.task_id,
                "experiment_id": experiment["artifact"]["experiment_id"],
                "experiment_review_id": review["review_id"], "grc_sha256": _sha256(grc),
                "outcome": "compiled" if success else "compile_timed_out" if result["timed_out"] else "compile_failed",
                "exit_code": result["exit_code"], "timed_out": result["timed_out"],
                "diagnostic_excerpt": (result["stderr"] or result["stdout"])[:8192],
                "log_sha256": _sha256(log), "python_sha256": _sha256(python) if success else None,
                "python_path": str(destination / "compiled" / python.name) if success else None,
                "recorded_at": _now(),
            }
            report["report_id"] = _id("dsp-compile-report", report)
            validate_dsp_compile_report(report)
            _write_new(staging / "report.json", report)
            os.replace(staging, destination)
        return report

    @verified
    def compile_get(self) -> dict[str, Any]:
        experiment, review = self._approved()
        grc = self._grc(experiment)
        destination = self._stage_dir(experiment) / "compilation"
        report = _json(destination / "report.json")
        validate_dsp_compile_report(report)
        content = {key: value for key, value in report.items() if key != "report_id"}
        if (report["report_id"] != _id("dsp-compile-report", content) or
            report["task_id"] != self.task_id or
            report["experiment_id"] != experiment["artifact"]["experiment_id"] or
            report["experiment_review_id"] != review["review_id"] or
            report["grc_sha256"] != _sha256(grc) or
            report["log_sha256"] != _sha256(destination / "compile.log")):
            raise ValueError("DSP compilation evidence was modified")
        if report["outcome"] == "compiled":
            python = destination / "compiled" / f"{self.task_id.replace('-', '_')}.py"
            if (report["python_path"] != str(python) or not python.is_file() or
                python.is_symlink() or report["python_sha256"] != _sha256(python)):
                raise ValueError("DSP compiled Python was modified")
        elif report["python_path"] is not None or report["python_sha256"] is not None:
            raise ValueError("failed DSP compilation claims Python")
        return report

    def _assets(self, experiment: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        inputs, outputs = [], []
        fixture_assets = {fixture["asset_id"] for fixture in
                          experiment["document"]["simulation_plan"]["fixtures"]}
        fixture_directory = self._stage_dir(experiment) / "fixtures"
        declared = {asset["id"]: asset for asset in experiment["document"]["simulation_plan"]["assets"]}
        for asset in experiment["simulation_flowgraph"]["assets"]:
            path = Path(asset["path"])
            if asset["direction"] == "input":
                if not path.is_absolute() or path.is_symlink() or path.resolve() != path:
                    raise ValueError(f"simulation input path must be absolute and non-symlinked: {path}")
                if asset["id"] not in fixture_assets or not path.is_relative_to(fixture_directory):
                    raise ValueError("simulation input must be an Analyst-generated fixture")
                if not path.is_file() or path.stat().st_size > SimulationRunner.MAX_INPUT_BYTES:
                    raise ValueError(f"simulation input missing or too large: {path}")
                if _sha256(path) != asset["sha256"]:
                    raise ValueError(f"simulation input changed from frozen plan: {path}")
                inputs.append({"id": asset["id"], "path": str(path),
                               "bytes": path.stat().st_size, "sha256": asset["sha256"]})
            else:
                requested = Path(declared[asset["id"]]["path"])
                expected = Path("outputs") / (hashlib.sha256(asset["id"].encode()).hexdigest()[:16] +
                                              requested.suffix.lower())
                if path != expected:
                    raise ValueError("simulation output capture must use the task-private relative path")
                outputs.append({"id": asset["id"], "path": str(path)})
        if not outputs or len({item["path"] for item in inputs + outputs}) != len(inputs + outputs):
            raise ValueError("simulation outputs must exist and asset paths must be unique")
        return inputs, outputs

    @validated
    def run(self) -> dict[str, Any]:
        experiment, review = self._approved(for_execution=True)
        compilation = self.compile_get()
        if compilation["outcome"] != "compiled":
            raise ValueError("DSP simulation graph did not compile")
        inputs, outputs = self._assets(experiment)
        plan = experiment["document"]["simulation_plan"]
        destination = self._stage_dir(experiment) / "simulation"
        if (destination / "report.json").is_file():
            return self.run_get()
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".dsp-simulation-", dir=destination.parent) as directory:
            staging = Path(directory)
            for output in outputs:
                (staging / output["path"]).parent.mkdir(parents=True, exist_ok=True)
            command = SimulationRunner._host_command(Path(compilation["python_path"]))
            result = SimulationRunner._command(command, staging, self.timeout_seconds,
                                                host_direct=True,
                                                **({"output_callback": self.output_callback} if self.output_callback else {}))
            log = staging / "runtime.log"
            log.write_text(result["stdout"] + result["stderr"], encoding="utf-8")
            observed = []
            for output in outputs:
                file = staging / output["path"]
                if file.is_symlink() or any(parent.is_symlink() for parent in file.parents
                                            if parent != staging and staging in parent.parents):
                    raise ValueError("simulation output may not be a symlink")
                item: dict[str, Any] = {"asset_id": output["id"], "runtime_path": output["path"],
                                       "artifact": str(destination / output["path"]),
                                       "exists": file.is_file()}
                if file.is_file():
                    metrics, measurement_error = ({}, None) if plan.get("measurement_program") else _measure(file)
                    item.update({"bytes": file.stat().st_size, "sha256": _sha256(file),
                                 "metrics": metrics})
                    if measurement_error is not None:
                        item["measurement_error"] = measurement_error
                observed.append(item)
            measurement = None
            if plan.get("measurement_program"):
                if all(item["exists"] for item in observed):
                    measured, measurement = measure_program(plan, _capture_contract(outputs), staging)
                    for item in observed:
                        item["metrics"] = measured.get(item["asset_id"], {})
                        if measurement["status"] != "passed":
                            item["measurement_error"] = measurement["error"]
                        if _sha256(staging / item["runtime_path"]) != item["sha256"]:
                            raise ValueError("measurement program changed captured output")
                else:
                    measurement = {"status": "not_run", "reason": "output_missing"}
            checks = _prediction_checks(plan, observed)
            outcome = _simulation_outcome(result, observed, checks)
            if any(_sha256(Path(item["path"])) != item["sha256"] for item in inputs):
                raise ValueError("simulation input changed during run")
            report = {
                "schema_version": "dsp-simulation-run/v1", "task_id": self.task_id,
                "experiment_id": experiment["artifact"]["experiment_id"],
                "experiment_review_id": review["review_id"],
                "compile_report_id": compilation["report_id"],
                "inputs": inputs, "outputs": observed, "prediction_checks": checks,
                "runtime": {"exit_code": result["exit_code"], "timed_out": result["timed_out"],
                            "log_sha256": _sha256(log), "execution_mode": "host_direct"},
                "outcome": outcome, "recorded_at": _now(),
            }
            if measurement is not None:
                report["measurement"] = measurement
            report["report_id"] = _id("dsp-simulation-report", report)
            validate_dsp_simulation_report(report)
            _write_new(staging / "report.json", report)
            os.replace(staging, destination)
        return report

    @verified
    def run_get(self) -> dict[str, Any]:
        experiment, review = self._approved()
        compilation = self.compile_get()
        inputs, outputs = self._assets(experiment)
        plan = experiment["document"]["simulation_plan"]
        destination = self._stage_dir(experiment) / "simulation"
        report = _json(destination / "report.json")
        validate_dsp_simulation_report(report)
        content = {key: value for key, value in report.items() if key != "report_id"}
        if (report["report_id"] != _id("dsp-simulation-report", content) or
            report["task_id"] != self.task_id or
            report["experiment_id"] != experiment["artifact"]["experiment_id"] or
            report["experiment_review_id"] != review["review_id"] or
            report["compile_report_id"] != compilation["report_id"] or report["inputs"] != inputs or
            report["runtime"]["log_sha256"] != _sha256(destination / "runtime.log")):
            raise ValueError("DSP simulation report was modified")
        if len(report["outputs"]) != len(outputs):
            raise ValueError("DSP simulation output list differs from plan")
        for item, output in zip(report["outputs"], outputs):
            file = destination / output["path"]
            if any(parent.is_symlink() for parent in file.parents
                   if parent != destination and destination in parent.parents):
                raise ValueError("DSP simulation output path was redirected through a symlink")
            if (item["asset_id"] != output["id"] or item["runtime_path"] != output["path"] or
                item["artifact"] != str(file)):
                raise ValueError("DSP simulation output identity changed")
            if item["exists"] and (not file.is_file() or file.is_symlink() or
                                   item["sha256"] != _sha256(file)):
                raise ValueError("DSP simulation output was modified")
            if item["exists"] and not plan.get("measurement_program"):
                metrics, measurement_error = _measure(file)
                if (item.get("bytes") != file.stat().st_size or item.get("metrics") != metrics or
                    item.get("measurement_error") != measurement_error):
                    raise ValueError("DSP simulation measurement was modified")
        if plan.get("measurement_program"):
            if not isinstance(report.get("measurement"), dict):
                raise ValueError("Analyst-defined measurement evidence is missing")
            if all(item["exists"] for item in report["outputs"]):
                measured = verify_measurement_evidence(plan, _capture_contract(outputs), destination, report.get("measurement"))
                for item, output in zip(report["outputs"], outputs):
                    error = report["measurement"].get("error") if report["measurement"]["status"] != "passed" else None
                    if (item.get("metrics") != measured.get(item["asset_id"], {}) or
                        item.get("bytes") != (destination / output["path"]).stat().st_size or
                        item.get("measurement_error") != error):
                        raise ValueError("Analyst-defined measurement was modified")
            elif report.get("measurement") != {"status": "not_run", "reason": "output_missing"}:
                raise ValueError("missing captures cannot have measurement results")
        expected_checks = _prediction_checks(plan, report["outputs"])
        if report["prediction_checks"] != expected_checks:
            raise ValueError("DSP prediction checks were modified")
        if report["outcome"] != _simulation_outcome(report["runtime"], report["outputs"], expected_checks):
            raise ValueError("DSP simulation outcome conflicts with evidence")
        return report

    @validated
    def finalize(self) -> dict[str, Any]:
        experiment, review = self._approved(for_execution=True)
        simulation = self.run_get()
        if simulation["outcome"] != "passed":
            raise ValueError("original flowgraph cannot be compiled before DSP prediction passes")
        original, clearance, _, _ = self._original()
        ir_id = original["artifact"]["ir_id"]
        output = self.state_dir / "generated" / ir_id / f"{self.task_id}.grc"
        grc = GrcEmitter().emit(original, self.task_id, output)
        compiler = GrcCompiler(self.state_dir, self.task_id, self.block_index,
                               self.environment, self.timeout_seconds)
        compilation = compiler.run()
        result = {
            "task_id": self.task_id, "flowgraph_ir_id": ir_id,
            "original_clearance_id": clearance["artifact"]["clearance_id"],
            "experiment_id": experiment["artifact"]["experiment_id"],
            "experiment_review_id": review["review_id"],
            "simulation_report_id": simulation["report_id"],
            "grc_path": grc["grc_output"], "grc_sha256": grc["grc_sha256"],
            "compile_report_id": compilation["report_id"],
            "compile_outcome": compilation["outcome"],
            "python_path": compilation["python_path"],
            "python_sha256": compilation["python_sha256"],
            "route": "release" if compilation["outcome"] == "compiled" else "needs_attribution",
            "diagnostic_excerpt": compilation["diagnostic_excerpt"],
        }
        if compilation["outcome"] == "compiled":
            _write_new(self._stage_dir(experiment) / "delivery.json", result)
        return result

    def _check_analysis(self, document: dict[str, Any]) -> None:
        validate_dsp_analysis(document)
        experiment = self._experiment()
        review = self._review(optional=True)
        if (document["flowgraph_ir_id"] != experiment["document"]["flowgraph_ir_id"] or
            document["experiment_id"] != experiment["artifact"]["experiment_id"] or
            document["experiment_review_id"] != (review["review_id"] if review else None)):
            raise ValueError("Analyst report does not match the current experiment/review")
        dsp_compile = None
        if document["dsp_compile_report_id"] is not None:
            dsp_compile = self.compile_get()
            if document["dsp_compile_report_id"] != dsp_compile["report_id"]:
                raise ValueError("Analyst DSP compile report ID does not match verified evidence")
        simulation = None
        if document["simulation_report_id"] is not None:
            simulation = self.run_get()
            if document["simulation_report_id"] != simulation["report_id"]:
                raise ValueError("Analyst simulation report ID does not match verified evidence")
            if experiment["document"]["simulation_plan"].get("measurement_program") and document.get("prediction_results") != simulation["prediction_checks"]:
                raise ValueError("prediction_results differs from verified simulation; omit it and cite simulation_report_id to attach the exact frozen predicted types/values and actual observations")
        full_compile = None
        if document["original_compile_report_id"] is not None:
            full_compile = GrcCompiler(self.state_dir, self.task_id, self.block_index,
                                       self.environment, self.timeout_seconds).get()
            if document["original_compile_report_id"] != full_compile["report_id"]:
                raise ValueError("Analyst original compile report ID does not match verified evidence")
        route, stage = document["route"], document["stage"]
        if route == "release":
            delivery = _json(self._stage_dir(experiment) / "delivery.json")
            if (stage != "delivery" or review is None or
                review["document"]["verdict"] != "approved" or
                dsp_compile is None or dsp_compile["outcome"] != "compiled" or
                simulation is None or simulation["outcome"] != "passed" or
                simulation["compile_report_id"] != dsp_compile["report_id"] or
                full_compile is None or full_compile["outcome"] != "compiled" or
                delivery["simulation_report_id"] != simulation["report_id"] or
                delivery["compile_report_id"] != full_compile["report_id"] or
                delivery["experiment_review_id"] != review["review_id"]):
                raise ValueError("Analyst cannot release without verified DSP pass and full compile")
        elif route == "revise_planner":
            supported = (
                (stage == "experiment_review" and review is not None and
                 review["document"]["verdict"] == "revise_planner") or
                (stage == "dsp_compile" and dsp_compile is not None and
                 dsp_compile["outcome"] != "compiled" and document["self_check"]) or
                (stage in {"dsp_runtime", "prediction"} and simulation is not None and
                 simulation["outcome"] != "passed" and document["self_check"]) or
                (stage == "original_compile" and full_compile is not None and
                 full_compile["outcome"] != "compiled")
            )
            if not supported:
                raise ValueError("Planner revision needs a matching failed stage and Analyst attribution")
        elif route == "revise_analyst":
            supported = (
                (stage == "experiment_review" and review is not None and
                 review["document"]["verdict"] == "revise_analyst") or
                (stage == "dsp_compile" and dsp_compile is not None and
                 dsp_compile["outcome"] != "compiled") or
                (stage in {"dsp_runtime", "prediction"} and simulation is not None and
                 simulation["outcome"] != "passed")
            )
            if not supported or (stage == "prediction" and not document["self_check"]):
                raise ValueError("Analyst revision needs a matching failed stage and reflection")

    @validated
    def report(self, document: dict[str, Any]) -> dict[str, Any]:
        document = copy.deepcopy(document)
        if document.get("simulation_report_id") is not None and "prediction_results" not in document:
            simulation = self.run_get()
            if document["simulation_report_id"] != simulation["report_id"]:
                raise ValueError("Analyst simulation report ID does not match verified evidence")
            document["prediction_results"] = copy.deepcopy(simulation["prediction_checks"])
        self._check_analysis(document)
        experiment_id = document["experiment_id"]
        artifact = {"document": copy.deepcopy(document),
                    "analysis_id": _id("dsp-analysis", document), "recorded_at": _now()}
        path = self.state_dir / "dsp-experiments" / experiment_id / "analyses" / f"{artifact['analysis_id']}.json"
        if path.is_file():
            prior = _json(path)
            if prior.get("document") != document:
                raise ValueError("existing Analyst report differs from submitted report")
            artifact = prior
        _write_new(path, artifact)
        _write_pointer(self.state_dir / "dsp-analysis.json", artifact)
        return {"task_id": self.task_id, "experiment_id": experiment_id,
                "analysis_id": artifact["analysis_id"], "route": document["route"],
                "artifact_path": str(path)}

    @verified
    def analysis_get(self) -> dict[str, Any]:
        artifact = _json(self.state_dir / "dsp-analysis.json")
        document = artifact["document"]
        self._check_analysis(document)
        if artifact["analysis_id"] != _id("dsp-analysis", document):
            raise ValueError("Analyst report content was modified")
        history = self.state_dir / "dsp-experiments" / document["experiment_id"] / "analyses" / f"{artifact['analysis_id']}.json"
        if _json(history) != artifact:
            raise ValueError("Analyst report history differs from pointer")
        return artifact
