from __future__ import annotations

from gnu_radio_artifacts.attempts import attempt_workspace, process_result

import copy
import hashlib
import inspect
import json
import math
import os
import struct
import sys
import shutil
import tempfile
from pathlib import Path
from typing import Any

from gnu_radio_artifact_schema import (
    validate_dsp_analysis,
    validate_dsp_compile_report,
    validate_dsp_experiment,
    validate_dsp_experiment_review,
    validate_dsp_simulation_report,
)
from gnu_radio_artifact_schema.validator import validate_document
from gnu_radio_artifacts import content_id as _id
from gnu_radio_artifacts import read_object as _json
from gnu_radio_artifacts import utc_now as _now
from gnu_radio_artifacts.attempts import (
    attempt_directory,
    clear_report,
    new_attempt,
    publish_attempt,
)
from gnu_radio_compile.compiler import GrcCompiler
from gnu_radio_flowgraph_ir.current import (
    invalidate_after,
    require_current_ir,
    write_immutable,
    write_pointer,
)
from gnu_radio_flowgraph_ir.paths import absolute_path, capture_path, relative_path
from gnu_radio_flowgraph_ir.validator import FlowgraphReferenceValidator
from gnu_radio_grc.emitter import GrcEmitter
from gnu_radio_grc.templates import semantic_grc as _semantic_grc
from gnu_radio_review import ReviewerClearanceResolver
from gnu_radio_review.evidence import EvidenceReader
from gnu_radio_review.stages import release_ready
from gnu_radio_review.task_spec import TaskSpecStore
from gnu_radio_simulation.observations import measure as _measure
from gnu_radio_simulation.runner import SimulationRunner
from gnu_radio_validation import depend, temporary_evidence, validated, verified
from gnu_radio_validation import file_digest as _sha256

from .design import (
    check_input_basis,
    core_id,
    materialize,
    project_core,
    validate_predictions,
)
from .fixture_cache import FixtureCache
from .measurements import (
    measure_program,
    prediction_check,
    verify_measurement_evidence,
)

_write_new = write_immutable
_write_pointer = write_pointer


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
    def original(self) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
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



    @validated
    def core_submit(self, document: dict[str, Any]) -> dict[str, Any]:
        if (self.state_dir / "design.json").exists():
            raise ValueError("independent designs use one complete experiment; core submission is legacy-only")
        validate_document(document, "dsp-core-selection-v1.schema.json", "DSP core selection")
        original, clearance, index, _ = self.original()
        task_spec = TaskSpecStore().load(self.state_dir)
        core = project_core(document, original, index)
        selection_id = core_id(document, clearance, task_spec)
        artifact = {
            "document": copy.deepcopy(document), "core": core,
            "artifact": {
                "core_id": selection_id,
                "original_clearance_id": clearance["artifact"]["clearance_id"],
                "task_spec_id": task_spec["task_spec_id"],
                "active_ir_epoch": clearance.get("active_ir_epoch"),
                "recorded_at": _now(),
            },
        }
        history = self.state_dir / "dsp-cores" / selection_id / "core.json"
        if history.is_file():
            prior = _json(history)
            if (prior.get("document") != document or prior.get("core") != core or
                prior.get("artifact", {}).get("core_id") != selection_id or
                prior.get("artifact", {}).get("original_clearance_id") != clearance["artifact"]["clearance_id"] or
                prior.get("artifact", {}).get("task_spec_id") != task_spec["task_spec_id"] or
                prior.get("artifact", {}).get("active_ir_epoch") != clearance.get("active_ir_epoch")):
                raise ValueError("existing DSP core content differs from submitted selection")
            artifact = prior
        previous_path = self.state_dir / "dsp-core.json"
        previous_id = _json(previous_path)["artifact"]["core_id"] if previous_path.is_file() else None
        _write_new(history, artifact)
        _write_pointer(previous_path, artifact)
        if previous_id != selection_id:
            invalidate_after(self.state_dir, "core")
        return {"task_id": self.task_id, "flowgraph_ir_id": document["flowgraph_ir_id"],
                "core_id": selection_id, "artifact_path": relative_path(history),
                "status": "ready_for_experiment_design"}

    @verified
    def core(self) -> dict[str, Any]:
        artifact = _json(self.state_dir / "dsp-core.json")
        document = artifact["document"]
        validate_document(document, "dsp-core-selection-v1.schema.json", "DSP core selection")
        original, clearance, index, _ = self.original()
        task_spec = TaskSpecStore().load(self.state_dir)
        core = project_core(document, original, index)
        selection_id = core_id(document, clearance, task_spec)
        if (artifact["artifact"].get("core_id") != selection_id or
            artifact["artifact"].get("original_clearance_id") != clearance["artifact"]["clearance_id"] or
            artifact["artifact"].get("task_spec_id") != task_spec["task_spec_id"] or
            artifact["artifact"].get("active_ir_epoch") != clearance.get("active_ir_epoch") or
            artifact["core"] != core):
            raise ValueError("DSP core was modified or made stale after recording")
        history = self.state_dir / "dsp-cores" / selection_id / "core.json"
        if _json(history) != artifact:
            raise ValueError("DSP core history differs from current pointer")
        return artifact

    @verified
    def core_review_artifact(self, optional: bool = False) -> dict[str, Any] | None:
        path = self.state_dir / "dsp-core-review.json"
        depend(path)
        if not path.is_file():
            if optional:
                return None
            raise ValueError("DSP core has not received an independent review")
        review = _json(path)
        core = self.core()
        document = review["document"]
        validate_document(document, "dsp-core-review-v1.schema.json", "DSP core review")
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

    def execution_dependencies(self):
        paths = {"python": Path(sys.executable).resolve()}
        compiler = shutil.which("grcc")
        if compiler:
            paths["grcc"] = Path(compiler).resolve()
        paths["measurement_worker"] = Path(__file__).with_name("measurements.py")
        return {name: {"path": str(path), "sha256": _sha256(path)} for name, path in paths.items()}

    @verified
    def core_context(self) -> dict[str, Any]:
        depend(self.state_dir / "dsp-core.json")
        original, clearance, index, _ = self.original()
        task_spec = TaskSpecStore().load(self.state_dir)
        selected = {node['block_id'] for node in original['nodes']}
        from gnu_radio_review.workflow_control import recovery_evidence
        evidence = {
            **recovery_evidence(self.state_dir, "experiment"),
            "original_approval": clearance,
            "execution_dependencies": self.execution_dependencies(),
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
        core = self.core()
        review = self.core_review_artifact(optional=True)
        return {**evidence, "task_id": self.task_id, "original_ir": original,
                "task_spec": task_spec, "core": core,
                "core_review_required": False, "core_review": review}

    @validated
    def core_review(self, document: dict[str, Any], *, reviewer_session: str | None = None,
                    evidence_receipt: str | None = None) -> dict[str, Any]:
        if (self.state_dir / "design.json").exists():
            raise ValueError("independent designs use one complete experiment; core review is legacy-only")
        validate_document(document, "dsp-core-review-v1.schema.json", "DSP core review")
        core = self.core()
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
            invalidate_after(self.state_dir, "core_review")
        return {"task_id": self.task_id, "flowgraph_ir_id": document["flowgraph_ir_id"],
                "core_id": document["core_id"], "core_review_id": review["core_review_id"],
                "verdict": document["verdict"]}

    @verified
    def approved_core(self) -> tuple[dict[str, Any], dict[str, Any]]:
        core, review = self.core(), self.core_review_artifact()
        assert review is not None
        if review["document"]["verdict"] != "approved":
            raise ValueError("DSP core has not been approved")
        return core, review



    def experiment_core(self, document):
        if document.get("schema_version") == "dsp-experiment/v1":
            return self.approved_core()  # Legacy authorization contract is unchanged.
        core = self.core()  # Reprojects and verifies every node, edge and boundary.
        review = self.core_review_artifact(optional=True) if document.get("core_review_id") else None
        if review and (review["document"]["verdict"] != "approved" or
                       document["core_review_id"] != review["core_review_id"]):
            raise ValueError("DSP experiment refers to a stale core review")
        return core, review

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
            asset["path"] = relative_path(path)
            asset["sha256"] = digest

    @staticmethod
    def _attach_output_paths(document: dict[str, Any], graph: dict[str, Any]) -> None:
        """Use cwd-relative captures so direct execution never writes to host /tmp."""
        from .complete import assets
        declared = {asset["id"]: asset for asset in assets(document)}
        for asset in graph["assets"]:
            if asset["direction"] != "output":
                continue
            requested = capture_path(declared[asset["id"]]["path"])
            filename = hashlib.sha256(asset["id"].encode()).hexdigest()[:16] + requested.suffix.lower()
            asset["path"] = str(Path("outputs") / filename)


    @validated
    def submit(self, document: dict[str, Any], *, expected_epoch=None, expected_experiment_id=None) -> dict[str, Any]:
        if (self.state_dir / "design.json").exists() and document.get("schema_version") != "dsp-experiment/v3":
            raise ValueError("independent designs require one dsp-experiment/v3 document")
        if document.get("schema_version") == "dsp-experiment/v3":
            from .complete import submit
            return submit(self, document, expected_epoch=expected_epoch, expected_experiment_id=expected_experiment_id)
        original, clearance, index, environment = self.original()
        approved_core, core_review = self.experiment_core(document)
        validate_dsp_experiment(document)
        if not document["simulation_plan"].get("measurement_program"):
            raise ValueError("new experiments require an Analyst-defined measurement_program; legacy measurements are only supported when reading existing artifacts")
        validate_predictions(document)
        if document["core_review_id"] != (core_review["core_review_id"] if core_review else None):
            raise ValueError("DSP experiment must cite the current approved core review")
        task_spec = TaskSpecStore().load(self.state_dir)
        core, graph = materialize(document, original, index, environment,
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
        pointer = self.state_dir / "dsp-experiment.json"
        previous_id = _json(pointer)["artifact"]["experiment_id"] if pointer.exists() else None
        _write_pointer(pointer, artifact)
        if previous_id != experiment_id:
            invalidate_after(self.state_dir, "experiment")
        return {"task_id": self.task_id, "experiment_id": experiment_id,
                "flowgraph_ir_id": document["flowgraph_ir_id"], "artifact_path": relative_path(history),
                "status": "awaiting_independent_review"}

    @verified
    def experiment(self) -> dict[str, Any]:
        artifact = _json(self.state_dir / "dsp-experiment.json")
        document = artifact["document"]
        if document.get("schema_version") == "dsp-experiment/v3":
            from .complete import experiment
            return experiment(self, artifact)
        original, clearance, index, environment = self.original()
        approved_core, core_review = self.experiment_core(document)
        if document["core_review_id"] != (core_review["core_review_id"] if core_review else None):
            raise ValueError("DSP experiment refers to a stale core review")
        task_spec = TaskSpecStore().load(self.state_dir)
        core, graph = materialize(document, original, index, environment,
                                        approved_core, task_spec)
        experiment_id = self._experiment_id(document, clearance["artifact"]["clearance_id"])
        if self.expected_experiment_id is not None and self.expected_experiment_id != experiment_id:
            raise ValueError("expected experiment ID differs from the current experiment")
        self._attach_fixtures(document, graph, experiment_id, create=False)
        self._attach_output_paths(document, graph)
        # Preserve immutable old spelling when it names the same verified fixture.
        frozen = {a["id"]: a for a in artifact["simulation_flowgraph"]["assets"]}
        for asset in graph["assets"]:
            if asset["direction"] == "input" and absolute_path(frozen[asset["id"]]["path"]) == absolute_path(asset["path"]):
                asset["path"] = frozen[asset["id"]]["path"]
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
        if (self.state_dir / "design.json").exists() or ((self.state_dir / "dsp-experiment.json").exists() and
                _json(self.state_dir / "dsp-experiment.json")["document"].get("schema_version") == "dsp-experiment/v3"):
            from .complete import context
            return context(self)
        depend(self.state_dir / "dsp-experiment.json")
        core_context = self.core_context()
        if not (self.state_dir / "dsp-experiment.json").is_file():
            return {**core_context, "experiment": None,
                    "review_required": None, "review": None}
        experiment = self.experiment()
        review = self.experiment_review_artifact(optional=True)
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
    def experiment_review_artifact(self, optional: bool = False) -> dict[str, Any] | None:
        return self._read_review(self.experiment(), optional)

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
        if (self.state_dir / "design.json").exists():
            return self.context()
        depend(self.state_dir / "dsp-experiment.json")
        base = self.core_context()
        if not (self.state_dir / "dsp-experiment.json").is_file():
            return {**base, "experiment": None, "review": None, "review_required": None}
        experiment = _json(self.state_dir / "dsp-experiment.json")
        document = experiment["document"]
        validate_dsp_experiment(document)
        original, clearance, _, _ = self.original()
        core, core_review = self.experiment_core(document)
        check_input_basis(document, original, base["task_spec"])
        identity = self._experiment_id(document, clearance["artifact"]["clearance_id"])
        if (experiment["artifact"]["experiment_id"] != identity or
                document["flowgraph_ir_id"] != original["artifact"]["ir_id"] or
                document["core_id"] != core["artifact"]["core_id"] or
                document["core_review_id"] != (core_review["core_review_id"] if core_review else None) or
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
        experiment = self.experiment()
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
        pointer = self.state_dir / "dsp-experiment-review.json"
        previous_id = _json(pointer)["review_id"] if pointer.exists() else None
        _write_pointer(pointer, review)
        proof_path = self.state_dir / "review-evidence" / "approvals" / f"{review['review_id']}.json"
        prior_context = _json(proof_path).get("context_id") if proof_path.exists() else None
        basis_changed = proof is not None and prior_context != proof["context_id"]
        if previous_id != review["review_id"] or basis_changed:
            invalidate_after(self.state_dir, "experiment_review")
            clear_report(self.experiment_directory(experiment) / "compilation")
            self._invalidate_execution("compile", experiment)
        if proof is not None:
            reader.bind(review["review_id"], proof)
        return {"task_id": self.task_id, "experiment_id": document["experiment_id"],
                "review_id": review["review_id"], "verdict": document["verdict"],
                "artifact_path": relative_path(path)}

    def evidence_reader(self, scope):
        spec = TaskSpecStore().load(self.state_dir)
        if scope == "original":
            from gnu_radio_flowgraph_ir.current import read_active_ir
            from gnu_radio_review.context import ReviewContextBuilder
            original, _, index, environment = self.original()
            context = ReviewContextBuilder().build(original, index, environment, spec, read_active_ir(self.state_dir))
        else:
            context = self.core_context() if scope == "core" else self.context()
        return EvidenceReader(self.state_dir, scope, context, spec)

    @verified
    def approved(self, *, for_execution: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
        if for_execution and not getattr(self, "_resuming", False):
            from gnu_radio_review.workflow_control import block, recovery_phase
            try:
                block(self.state_dir)
            except ValueError as error:
                if str(error) != "No current blocked report":
                    raise
            else:
                if recovery_phase(self.state_dir) != "experiment_execution":
                    raise ValueError("Current task is blocked; Planner must verify recovery first")
        experiment, review = self.experiment(), self.experiment_review_artifact()
        validate_predictions(experiment['document'])
        assert review is not None
        if review["document"]["verdict"] != "approved":
            raise ValueError("DSP experiment has not been approved by Reviewer")
        if for_execution:
            ids = {"original": self.original()[1]["review_id"],
                   "experiment": review["review_id"]}
            if experiment["document"].get("core_review_id"):
                ids["core"] = self.approved_core()[1]["core_review_id"]
            for scope, review_id in ids.items():
                if not self.evidence_reader(scope).covered(review_id):
                    from gnu_radio_review.evidence import EvidenceError
                    raise EvidenceError("current approval needs a complete-evidence review", scope=scope, review_id=review_id)
        return experiment, review

    def experiment_directory(self, experiment: dict[str, Any]) -> Path:
        return self.state_dir / "dsp-experiments" / experiment["artifact"]["experiment_id"]

    def _invalidate_execution(self, step, experiment):
        base = self.experiment_directory(experiment)
        if step == "compile":
            clear_report(base / "simulation")
        delivery = base / "delivery.json"
        if delivery.is_file():
            value = _json(delivery)
            _write_new(base / "deliveries" / f"{_id('delivery', value)}.json", value)
            delivery.unlink()
        (self.state_dir / "dsp-analysis.json").unlink(missing_ok=True)
        invalidate_after(self.state_dir, "analysis")

    @validated
    def execute(self, *, retry: bool = False) -> dict[str, Any]:
        """Execute deterministic steps; the Analyst still owns attribution/release."""
        def summary(report):
            # Full reports remain in the execution context and report readers.
            value = {key: report[key] for key in (
                "report_id", "attempt_id", "outcome", "diagnostic_excerpt"
            ) if key in report}
            checks = report.get("prediction_checks")
            if checks is not None:
                value["predictions"] = {"passed": sum(c["passed"] for c in checks), "total": len(checks)}
            return value

        self.generate()
        compilation = self.compile(retry=retry)
        result = {"task_id": self.task_id, "dsp_compile": summary(compilation)}
        if compilation["outcome"] != "compiled":
            return {**result, "stage": "dsp_compile", "route": "needs_attribution"}
        simulation = self.run(retry=retry)
        result["simulation"] = summary(simulation)
        if simulation["outcome"] != "passed":
            return {**result, "stage": "prediction" if simulation["outcome"] == "prediction_mismatch" else "dsp_runtime", "route": "needs_attribution"}
        delivery = self.finalize(retry=retry)
        return {**result, "delivery": delivery, "stage": "delivery" if delivery["route"] == "release" else "original_compile",
                "route": "awaiting_analysis" if delivery["route"] == "release" else "needs_attribution"}

    @validated
    def generate(self) -> dict[str, Any]:
        experiment, review = self.approved(for_execution=True)
        output = self.experiment_directory(experiment) / "generated" / f"{self.task_id}.grc"
        result = GrcEmitter(capture_outputs=True).emit(experiment["simulation_flowgraph"], self.task_id, output)
        result.update({"experiment_id": experiment["artifact"]["experiment_id"],
                       "experiment_review_id": review["review_id"], "stage": "dsp_simulation"})
        return result

    def _grc(self, experiment: dict[str, Any]) -> Path:
        grc = self.experiment_directory(experiment) / "generated" / f"{self.task_id}.grc"
        if not grc.is_file() or grc.is_symlink():
            raise ValueError("approved DSP simulation GRC has not been generated")
        with tempfile.TemporaryDirectory(prefix="gra-dsp-grc-check-") as directory:
            expected = Path(directory) / grc.name
            GrcEmitter(capture_outputs=True).emit(experiment["simulation_flowgraph"], self.task_id, expected)
            with temporary_evidence():
                expected_semantics = _semantic_grc(expected)
            if expected_semantics != _semantic_grc(grc):
                raise ValueError("DSP simulation GRC differs from approved experiment")
        return grc

    @validated
    def compile(self, *, retry: bool = False) -> dict[str, Any]:
        experiment, review = self.approved(for_execution=True)
        grc = self._grc(experiment)
        stage = self.experiment_directory(experiment) / "compilation"
        if (stage / "report.json").is_file():
            previous = self.compile_get()
            if not retry or previous["outcome"] == "compiled":
                return previous
        attempt_id, destination = new_attempt(stage)
        self._invalidate_execution("compile", experiment)
        with attempt_workspace(destination, prefix=".dsp-compile-") as directory:
            staging = Path(directory)
            compiled = staging / "compiled"
            compiled.mkdir()
            result = process_result(GrcCompiler.command, GrcCompiler.compile_command(grc, compiled),
                                          staging, self.timeout_seconds)
            log = staging / "compile.log"
            log.write_text(result["stdout"] + result["stderr"], encoding="utf-8")
            python = compiled / f"{self.task_id.replace('-', '_')}.py"
            success = result["exit_code"] == 0 and not result["timed_out"] and python.is_file()
            report = {
                "schema_version": "dsp-compile-run/v1", "task_id": self.task_id, "attempt_id": attempt_id,
                "experiment_id": experiment["artifact"]["experiment_id"],
                "experiment_review_id": review["review_id"], "grc_sha256": _sha256(grc),
                "outcome": "compiled" if success else "compile_timed_out" if result["timed_out"] else "compile_failed",
                "exit_code": result["exit_code"], "timed_out": result["timed_out"],
                **({"failure_kind": result["failure_kind"]} if result.get("failure_kind") else {}),
                "diagnostic_excerpt": (result["stderr"] or result["stdout"])[:8192],
                "log_sha256": _sha256(log), "python_sha256": _sha256(python) if success else None,
                "python_path": relative_path(destination / "compiled" / python.name) if success else None,
                "recorded_at": _now(),
            }
            report["report_id"] = _id("dsp-compile-report", report)
            validate_dsp_compile_report(report)
            _write_new(staging / "report.json", report)
            os.replace(staging, destination)
        publish_attempt(stage, report)
        return report

    @verified
    def compile_get(self) -> dict[str, Any]:
        experiment, review = self.approved()
        grc = self._grc(experiment)
        destination = self.experiment_directory(experiment) / "compilation"
        report = _json(destination / "report.json")
        destination = attempt_directory(destination, report)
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
            if (absolute_path(report["python_path"]) != python or not python.is_file() or
                python.is_symlink() or report["python_sha256"] != _sha256(python)):
                raise ValueError("DSP compiled Python was modified")
        elif report["python_path"] is not None or report["python_sha256"] is not None:
            raise ValueError("failed DSP compilation claims Python")
        return report

    def _assets(self, experiment: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        inputs, outputs = [], []
        fixture_assets = {fixture["asset_id"] for fixture in
                          experiment["document"]["simulation_plan"]["fixtures"]}
        fixture_directory = self.experiment_directory(experiment) / "fixtures"
        from .complete import assets
        declared = {asset["id"]: asset for asset in assets(experiment["document"])}
        for asset in experiment["simulation_flowgraph"]["assets"]:
            path = absolute_path(asset["path"]) if asset["direction"] == "input" else Path(asset["path"])
            if asset["direction"] == "input":
                if not path.is_absolute() or path.is_symlink() or path.resolve() != path:
                    raise ValueError(f"simulation input path must be absolute and non-symlinked: {path}")
                if asset["id"] not in fixture_assets or not path.is_relative_to(fixture_directory):
                    raise ValueError("simulation input must be an Analyst-generated fixture")
                if not path.is_file() or path.stat().st_size > SimulationRunner.MAX_INPUT_BYTES:
                    raise ValueError(f"simulation input missing or too large: {path}")
                if _sha256(path) != asset["sha256"]:
                    raise ValueError(f"simulation input changed from frozen plan: {path}")
                inputs.append({"id": asset["id"], "path": relative_path(path),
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
    def run(self, *, retry: bool = False) -> dict[str, Any]:
        experiment, review = self.approved(for_execution=True)
        compilation = self.compile_get()
        if compilation["outcome"] != "compiled":
            raise ValueError("DSP simulation graph did not compile")
        inputs, outputs = self._assets(experiment)
        plan = experiment["document"]["simulation_plan"]
        stage = self.experiment_directory(experiment) / "simulation"
        if (stage / "report.json").is_file():
            previous = self.run_get()
            if not retry or previous["outcome"] == "passed":
                return previous
        attempt_id, destination = new_attempt(stage)
        self._invalidate_execution("run", experiment)
        with attempt_workspace(destination, prefix=".dsp-simulation-") as directory:
            staging = Path(directory)
            for output in outputs:
                (staging / output["path"]).parent.mkdir(parents=True, exist_ok=True)
            command = SimulationRunner.host_command(absolute_path(compilation["python_path"]))
            result = process_result(SimulationRunner.command, command, staging, self.timeout_seconds,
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
                                       "artifact": relative_path(destination / output["path"]),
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
            if any(_sha256(absolute_path(item["path"])) != item["sha256"] for item in inputs):
                raise ValueError("simulation input changed during run")
            report = {
                "schema_version": "dsp-simulation-run/v1", "task_id": self.task_id, "attempt_id": attempt_id,
                "experiment_id": experiment["artifact"]["experiment_id"],
                "experiment_review_id": review["review_id"],
                "compile_report_id": compilation["report_id"],
                "inputs": inputs, "outputs": observed, "prediction_checks": checks,
                "runtime": {"exit_code": result["exit_code"], "timed_out": result["timed_out"],
                            "log_sha256": _sha256(log), "execution_mode": "host_direct",
                            **({"failure_kind": result["failure_kind"]} if result.get("failure_kind") else {})},
                "outcome": outcome, "recorded_at": _now(),
            }
            if measurement is not None:
                report["measurement"] = measurement
            report["report_id"] = _id("dsp-simulation-report", report)
            validate_dsp_simulation_report(report)
            _write_new(staging / "report.json", report)
            os.replace(staging, destination)
        publish_attempt(stage, report)
        return report

    @verified
    def run_get(self) -> dict[str, Any]:
        experiment, review = self.approved()
        compilation = self.compile_get()
        inputs, outputs = self._assets(experiment)
        plan = experiment["document"]["simulation_plan"]
        destination = self.experiment_directory(experiment) / "simulation"
        report = _json(destination / "report.json")
        destination = attempt_directory(destination, report)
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
                absolute_path(item["artifact"]) != file):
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
    def finalize(self, *, retry: bool = False) -> dict[str, Any]:
        experiment, review = self.approved(for_execution=True)
        simulation = self.run_get()
        if simulation["outcome"] != "passed":
            raise ValueError("original flowgraph cannot be compiled before DSP prediction passes")
        original, clearance, _, _ = self.original()
        ir_id = original["artifact"]["ir_id"]
        output = self.state_dir / "generated" / ir_id / f"{self.task_id}.grc"
        grc = GrcEmitter().emit(original, self.task_id, output)
        compiler = GrcCompiler(self.state_dir, self.task_id, self.block_index,
                               self.environment, self.timeout_seconds)
        compilation = compiler.run(retry=retry)
        analysis_path = self.state_dir / "dsp-analysis.json"
        if analysis_path.is_file() and _json(analysis_path)["document"].get("original_compile_report_id") != compilation["report_id"]:
            analysis_path.unlink()
            invalidate_after(self.state_dir, "analysis")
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
            _write_new(self.experiment_directory(experiment) / "delivery.json", result)
        return result

    def _check_analysis(self, document: dict[str, Any]) -> None:
        validate_dsp_analysis(document)
        experiment = self.experiment()
        review = self.experiment_review_artifact(optional=True)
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
            delivery = _json(self.experiment_directory(experiment) / "delivery.json")
            if (stage != "delivery" or review is None or
                review["document"]["verdict"] != "approved" or
                dsp_compile is None or dsp_compile["outcome"] != "compiled" or
                simulation is None or simulation["outcome"] != "passed" or
                simulation["compile_report_id"] != dsp_compile["report_id"] or
                full_compile is None or full_compile["outcome"] != "compiled" or
                not release_ready(delivery, document)):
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
        experiment = self.experiment()
        review = self.experiment_review_artifact(optional=True)
        document.setdefault("flowgraph_ir_id", experiment["document"]["flowgraph_ir_id"])
        document.setdefault("experiment_id", experiment["artifact"]["experiment_id"])
        document.setdefault("experiment_review_id", review["review_id"] if review else None)
        base = self.experiment_directory(experiment)
        for field, stage, reader in (
            ("dsp_compile_report_id", "compilation", self.compile_get),
            ("simulation_report_id", "simulation", self.run_get),
        ):
            if field not in document:
                document[field] = reader()["report_id"] if (base / stage / "report.json").exists() else None
        if "original_compile_report_id" not in document:
            delivery = base / "delivery.json"
            document["original_compile_report_id"] = _json(delivery)["compile_report_id"] if delivery.exists() else None
        if document.get("simulation_report_id") is not None and "prediction_results" not in document:
            simulation = self.run_get()
            if document["simulation_report_id"] != simulation["report_id"]:
                raise ValueError("Analyst simulation report ID does not match verified evidence")
            document["prediction_results"] = copy.deepcopy(simulation["prediction_checks"])
        if document.get("route") == "blocked":
            if not document.get("blockage"):
                raise ValueError("New blocked reports require reason_code, reason and recovery conditions")
            document["blockage"]["observed_message_ids"] = [m["message_id"] for m in TaskSpecStore().conversation(self.state_dir)["messages"]]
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
        pointer = self.state_dir / "dsp-analysis.json"
        previous_id = _json(pointer)["analysis_id"] if pointer.exists() else None
        _write_pointer(pointer, artifact)
        if previous_id != artifact["analysis_id"]:
            invalidate_after(self.state_dir, "analysis")
        return {"task_id": self.task_id, "experiment_id": experiment_id,
                "analysis_id": artifact["analysis_id"], "route": document["route"],
                "artifact_path": relative_path(path)}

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
