from __future__ import annotations

import copy
import hashlib
import io
import json
import math
import shutil
import struct
import subprocess
import tempfile
import unittest
import wave
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from gnu_radio_compile import GrcCompiler
from gnu_radio_dsp_experiment import DspExperimentWorkflow
from gnu_radio_dsp_experiment.cli import main as dsp_main
from gnu_radio_dsp_experiment.design import check_input_basis
from gnu_radio_flowgraph_ir import FlowgraphIrRecorder
from gnu_radio_flowgraph_ir.cli import main as flowgraph_main
from gnu_radio_flowgraph_ir.current import read_active_ir, write_pointer
from gnu_radio_review import (
    DspReviewRecorder,
    ReviewContextBuilder,
    ReviewerClearanceRecorder,
)
from gnu_radio_review.task_spec import TaskSpecStore
from gnu_radio_simulation import SimulationRunner

from .review_evidence import evidence_args, read_all
from .test_flowgraph_ir import BLOCK_INDEX, ENVIRONMENT, flowgraph_document
from .test_review import review_document
from .test_simulation import _fixture, _installed_grc

_WAV_MEASUREMENT_SOURCE = """import wave
import numpy as np

def measure(captures):
    with wave.open(captures['test_output']['path'], 'rb') as stream:
        if stream.getsampwidth() != 2 or stream.getnchannels() != 1:
            raise ValueError('test measurement requires mono PCM16 WAV')
        frames = stream.getnframes()
        rate = stream.getframerate()
        samples = np.frombuffer(stream.readframes(frames), dtype='<i2')
    if not len(samples):
        raise ValueError('WAV capture contains no samples')
    values = samples.astype(np.float64) / 32768.0
    centered = values - np.mean(values)
    spectrum = np.abs(np.fft.rfft(centered * np.hanning(len(centered))))
    spectrum[0] = 0
    frequency = np.fft.rfftfreq(len(centered), 1 / rate)[int(np.argmax(spectrum))]
    return {'test_output': {
        'frames': int(frames),
        'dominant_frequency_hz': float(frequency),
        'peak_amplitude': float(np.max(np.abs(values))),
        'rms_amplitude': float(np.sqrt(np.mean(values * values)))}}
"""


def _document(workflow: DspExperimentWorkflow, frequency: int = 1000) -> dict:
    original = json.loads((workflow.state_dir / "flowgraph-ir.json").read_text()) if (
        workflow.state_dir / "flowgraph-ir.json").exists() else next(
        json.loads(path.read_text()) for path in (workflow.state_dir / "flowgraphs").glob("*.json")
    )
    task_spec = workflow.core_context()["task_spec"]
    return {
        "schema_version": "dsp-experiment/v1",
        "flowgraph_ir_id": original["artifact"]["ir_id"],
        "core_id": workflow.core_context()["core"]["artifact"]["core_id"],
        "core_review_id": (workflow.core_context()["core_review"] or {}).get("core_review_id"),
        "core_node_ids": ["envelope"],
        "simulation_plan": {
            "input_basis": {
                "task_spec_id": task_spec["task_spec_id"],
                "claims": [{"statement": "The original user request calls for a DSP test input",
                            "source_kind": "user_message",
                            "source_ref": task_spec["messages"][0]["message_id"]}],
                "assumptions": ["A deterministic 1 kHz tone exercises the selected envelope path"],
            },
            "assets": [
                {"id": "test_input", "kind": "file", "direction": "input",
                 "path": "fixture://test_input", "format": "complex-f32-le"},
                {"id": "test_output", "kind": "file", "direction": "output",
                 "path": "/tmp/analyst-output.wav", "format": "wav"},
            ],
            "fixtures": [{
                "asset_id": "test_input", "waveform": "real_cosine",
                "sample_format": "cf32_le", "sample_rate_hz": 48000,
                "sample_count": 4800, "frequency_hz": frequency,
                "amplitude": 0.3, "offset_real": 0.5,
                "offset_imag": 0.0, "phase_rad": 0.0,
            }],
            "variables": [{"id": "test_rate", "value_type": "integer", "value": 48000}],
            "adapter_nodes": [
                {"id": "test_source", "block_id": "blocks_file_source", "role": "deterministic IQ",
                 "parameters": {"file": {"kind": "asset_ref", "asset_id": "test_input"},
                                "type": {"kind": "catalog_symbol", "value": "complex"},
                                "repeat": {"kind": "catalog_symbol", "value": "False"}}},
                {"id": "test_sink", "block_id": "blocks_wavfile_sink", "role": "capture",
                 "parameters": {"file": {"kind": "asset_ref", "asset_id": "test_output"},
                                "samp_rate": {"kind": "variable_ref", "variable_id": "test_rate"}}},
            ],
            "adapter_connections": [
                {"from": {"node": "test_source", "port": "0"},
                 "to": {"node": "envelope", "port": "0"}},
                {"from": {"node": "envelope", "port": "0"},
                 "to": {"node": "test_sink", "port": "0"}},
            ],
            "measurement_program": {
                "language": "python", "source": _WAV_MEASUREMENT_SOURCE,
                "outputs": [{"asset_id": "test_output", "metrics": [
                    {"name": "frames", "value_type": "integer"},
                    {"name": "dominant_frequency_hz", "value_type": "number"},
                    {"name": "peak_amplitude", "value_type": "number"},
                    {"name": "rms_amplitude", "value_type": "number"},
                ]}],
            },
            "predictions": [{"asset_id": "test_output", "metric": "dominant_frequency_hz",
                             "value_type": "number",
                             "minimum": frequency - 5, "maximum": frequency + 5,
                             "derivation": f"The {frequency} Hz deterministic input produces a dominant AC component at {frequency} Hz"}],
        },
    }


def _core_review_after_read(workflow, document):
    kwargs = evidence_args(workflow, "core") if document["verdict"] == "approved" else {}
    return workflow.core_review(document, **kwargs)


def _review_after_read(workflow, document):
    kwargs = evidence_args(workflow, "experiment") if document["verdict"] == "approved" else {}
    return workflow.review(document, **kwargs)


def _approve_core(workflow: DspExperimentWorkflow, node_ids: list[str] | None = None) -> tuple[dict, dict]:
    from gnu_radio_review.reader import load_reader

    reader = load_reader(workflow.state_dir, "original", workflow.block_index, workflow.environment)
    review_id = workflow.original()[1]["review_id"]
    if not reader.covered(review_id):
        proof, _ = read_all(reader)
        reader.bind(review_id, reader.approve(proof["reviewer_session"], proof["evidence_receipt"]))
    original = workflow.original()[0]
    selection = {"schema_version": "dsp-core-selection/v1",
                 "flowgraph_ir_id": original["artifact"]["ir_id"],
                 "core_node_ids": node_ids or ["envelope"]}
    receipt = workflow.core_submit(selection)
    review = _core_review_after_read(workflow, {
        "schema_version": "dsp-core-review/v1",
        "flowgraph_ir_id": selection["flowgraph_ir_id"],
        "core_id": receipt["core_id"], "verdict": "approved",
        "summary": "Selected original DSP nodes and boundaries are suitable for the test",
        "findings": [],
    })
    return receipt, review


def _review(document: dict, experiment_id: str, verdict: str = "approved") -> dict:
    return {"schema_version": "dsp-experiment-review/v1",
            "flowgraph_ir_id": document["flowgraph_ir_id"], "experiment_id": experiment_id,
            "verdict": verdict, "summary": "core and frozen oracle checked",
            "findings": [] if verdict == "approved" else [
                {"code": "BAD_VECTOR", "evidence": "simulation_plan.predictions",
                 "reason": "test vector is not yet justified"}]}


def _compiled_command(command, cwd, _timeout):
    task_id = next(p.name for p in cwd.parents if p.name.startswith("task-"))
    (cwd / "compiled" / f"{task_id.replace('-', '_')}.py").write_text("print('compiled')\n")
    return {"exit_code": 0, "timed_out": False, "stdout": "ok\n",
            "stderr": "", "log_truncated": False}


def _runtime_command(command, cwd, _timeout, **_kwargs):
    output = cwd / "outputs" / (hashlib.sha256(b"test_output").hexdigest()[:16] + ".wav")
    with wave.open(str(output), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(48000)
        samples = [int(10000 * math.sin(2 * math.pi * 1000 * n / 48000)) for n in range(4800)]
        stream.writeframes(struct.pack("<" + "h" * len(samples), *samples))
    return {"exit_code": 0, "timed_out": False, "stdout": "",
            "stderr": "", "log_truncated": False}


@unittest.skipUnless(_installed_grc(), "requires installed GNU Radio GRC")
class DspExperimentTests(unittest.TestCase):
    def _workflow(self, root: Path, hardware: bool = False) -> tuple[DspExperimentWorkflow, dict]:
        runner, original_grc = _fixture(root, hardware_required=hardware)
        original_grc.unlink()
        workflow = DspExperimentWorkflow(runner.state_dir, runner.task_id,
                                         runner.block_index, runner.environment)
        _approve_core(workflow)
        return workflow, _document(workflow)

    def test_core_review_is_required_before_fixture_generation(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = self._workflow(Path(directory))
            core = workflow.core_context()["core"]
            self.assertEqual(["envelope"], [node["id"] for node in core["core"]["nodes"]])
            self.assertEqual(workflow.core_context()["task_spec"]["task_spec_id"],
                             core["artifact"]["task_spec_id"])
            (workflow.state_dir / "dsp-core-review.json").unlink()
            with self.assertRaisesRegex(ValueError, "core has not received an independent review"):
                workflow.submit(document)
            self.assertFalse((workflow.state_dir / "dsp-experiments").exists())
            selection = core["document"]
            rejection = _core_review_after_read(workflow, {
                "schema_version": "dsp-core-review/v1",
                "flowgraph_ir_id": selection["flowgraph_ir_id"],
                "core_id": core["artifact"]["core_id"],
                "verdict": "revise_analyst", "summary": "Boundary is incomplete",
                "findings": [{"code": "BOUNDARY", "evidence": "boundary_inputs",
                              "reason": "The selected boundary needs review"}],
            })
            with self.assertRaisesRegex(ValueError, "core has not been approved"):
                workflow.submit(document)
            self.assertFalse((workflow.state_dir / "dsp-experiments").exists())
            approved = _core_review_after_read(workflow, {
                "schema_version": "dsp-core-review/v1",
                "flowgraph_ir_id": selection["flowgraph_ir_id"],
                "core_id": core["artifact"]["core_id"],
                "verdict": "approved", "summary": "Core boundaries checked", "findings": [],
            })
            self.assertNotEqual(rejection["core_review_id"], approved["core_review_id"])
            document["core_review_id"] = approved["core_review_id"]
            receipt = workflow.submit(document)
            self.assertEqual("awaiting_independent_review", receipt["status"])
            with self.assertRaisesRegex(ValueError, "not received an independent review"):
                workflow.generate()

    def test_core_review_change_invalidates_experiment_and_stale_reference(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = self._workflow(Path(directory))
            first = workflow.submit(document)
            _review_after_read(workflow, _review(document, first["experiment_id"]))
            core = workflow.core_context()["core"]
            updated = _core_review_after_read(workflow, {
                "schema_version": "dsp-core-review/v1",
                "flowgraph_ir_id": document["flowgraph_ir_id"],
                "core_id": core["artifact"]["core_id"],
                "verdict": "approved", "summary": "Independent second core judgment",
                "findings": [],
            })
            self.assertFalse((workflow.state_dir / "dsp-experiment.json").exists())
            self.assertFalse((workflow.state_dir / "dsp-experiment-review.json").exists())
            with self.assertRaisesRegex(ValueError, "current approved core review"):
                workflow.submit(document)
            document["core_review_id"] = updated["core_review_id"]
            second = workflow.submit(document)
            self.assertNotEqual(first["experiment_id"], second["experiment_id"])
            self.assertTrue(workflow.context()["review_required"])

    def test_user_followup_invalidates_core_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = self._workflow(Path(directory))
            spec = TaskSpecStore().load(workflow.state_dir)
            TaskSpecStore().record(
                workflow.state_dir, spec["source_session_id"],
                [*spec["messages"], {"message_id": "later-user-followup",
                                     "text": "Use AM envelope containing 1 kHz audio"}],
            )
            TaskSpecStore().update(workflow.state_dir, spec["task_spec_id"], ["later-user-followup"])
            for name in ("reviewer-clearance.json", "dsp-core.json", "dsp-core-review.json"):
                self.assertFalse((workflow.state_dir / name).exists())
            with self.assertRaises(FileNotFoundError):
                workflow.submit(document)

    def test_input_basis_requires_trusted_prompt_and_answer_references(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = self._workflow(Path(directory))
            original = workflow.original()[0]
            task_spec = workflow.core_context()["task_spec"]
            bad = copy.deepcopy(document)
            bad["simulation_plan"]["input_basis"]["task_spec_id"] = "task-spec-0000000000000000"
            with self.assertRaisesRegex(ValueError, "current TaskSpec"):
                workflow.submit(bad)
            bad = copy.deepcopy(document)
            bad["simulation_plan"]["input_basis"]["claims"][0]["source_ref"] = "missing-message"
            with self.assertRaisesRegex(ValueError, "unknown user message"):
                workflow.submit(bad)
            spec_with_followup = copy.deepcopy(task_spec)
            spec_with_followup["messages"].append({
                "message_id": "latest-correction", "text": "The modulation is FM, not AM",
                "attachments": [],
            })
            with self.assertRaisesRegex(ValueError, "latest user message"):
                check_input_basis(document, original, spec_with_followup)
            spec_with_answer = copy.deepcopy(task_spec)
            spec_with_answer["clarifications"] = [{
                "message_id": "planner-question", "call_id": "question-call",
                "questions": [{"question": "Which modulation?"}],
                "answers": [["AM"]],
            }]
            with self.assertRaisesRegex(ValueError, "each answered Planner clarification"):
                check_input_basis(document, original, spec_with_answer)
            document["simulation_plan"]["input_basis"]["claims"].append({
                "statement": "The user chose AM modulation", "source_kind": "clarification_answer",
                "source_ref": "planner-question:question-call:0",
            })
            check_input_basis(document, original, spec_with_answer)
            document["simulation_plan"]["input_basis"]["claims"][-1]["source_ref"] = "question-call:0"
            with self.assertRaisesRegex(ValueError, "unknown clarification answer"):
                check_input_basis(document, original, spec_with_answer)

    def test_core_cli_actions_return_persisted_artifacts(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = self._workflow(Path(directory))
            common = ["--state-dir", str(workflow.state_dir), "--task-id", workflow.task_id,
                      "--index", str(workflow.block_index),
                      "--environment", str(workflow.environment)]

            def invoke(action: str, payload: dict | None = None) -> dict:
                args = [action, *common]
                if payload is not None:
                    args.extend(["--document", json.dumps(payload)])
                if action == "core-review" and payload["verdict"] == "approved":
                    proof = evidence_args(workflow, "core")
                    args.extend(["--reviewer-session", proof["reviewer_session"],
                                 "--evidence-receipt", proof["evidence_receipt"]])
                stdout, stderr = io.StringIO(), io.StringIO()
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    status = dsp_main(args)
                self.assertEqual(0, status, stderr.getvalue())
                return json.loads(stdout.getvalue())

            selection = workflow.core_context()["core"]["document"]
            submitted = invoke("core-submit", selection)
            self.assertEqual(document["core_id"], submitted["core_id"])
            context = invoke("core-context")
            self.assertEqual(document["core_id"], context["core"]["artifact"]["core_id"])
            self.assertEqual(document["core_review_id"], context["core_review"]["core_review_id"])
            reviewed = invoke("core-review", context["core_review"]["document"])
            self.assertEqual(document["core_review_id"], reviewed["core_review_id"])

    def test_stale_current_ir_cannot_reuse_earlier_clearance(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = self._workflow(Path(directory))
            original = workflow.original()[0]
            write_pointer(workflow.state_dir / "flowgraph-ir.json", original)
            write_pointer(workflow.state_dir / "active-ir.json", {
                "schema_version": "active-ir/v1",
                "flowgraph_ir_id": original["artifact"]["ir_id"], "epoch": 1,
            })
            self.assertEqual(original["artifact"]["ir_id"],
                             workflow.original()[0]["artifact"]["ir_id"])
            experiment = workflow.submit(document)
            _review_after_read(workflow, _review(document, experiment["experiment_id"]))
            replacement_draft = copy.deepcopy(original)
            replacement_draft.pop("artifact")
            replacement_draft["assumptions"].append("New active design for stale-clearance test")
            replacement = FlowgraphIrRecorder().record(
                replacement_draft,
                json.loads(workflow.block_index.read_text()),
                json.loads(workflow.environment.read_text()),
            )
            write_pointer(workflow.state_dir / "flowgraph-ir.json", replacement)
            write_pointer(workflow.state_dir / "active-ir.json", {
                "schema_version": "active-ir/v1",
                "flowgraph_ir_id": replacement["artifact"]["ir_id"], "epoch": 2,
            })
            with self.assertRaisesRegex(ValueError, "stale"):
                workflow.original()
            with self.assertRaisesRegex(ValueError, "stale"):
                workflow.experiment()
            with self.assertRaisesRegex(ValueError, "stale"):
                GrcCompiler(workflow.state_dir, workflow.task_id,
                            workflow.block_index, workflow.environment)._prepare()

    def test_execution_stages_require_exact_handoff_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = self._workflow(Path(directory))
            receipt = workflow.submit(document)
            review = _review_after_read(workflow, _review(document, receipt["experiment_id"]))
            basic = (workflow.state_dir, workflow.task_id, workflow.block_index,
                     workflow.environment)
            with self.assertRaisesRegex(ValueError, "expected IR ID"):
                DspExperimentWorkflow(*basic,
                    expected_ir_id="flowgraph-ir-0000000000000000",
                    expected_experiment_id=receipt["experiment_id"],
                    expected_review_id=review["review_id"]).generate()
            with self.assertRaisesRegex(ValueError, "expected experiment ID"):
                DspExperimentWorkflow(*basic,
                    expected_ir_id=document["flowgraph_ir_id"],
                    expected_experiment_id="dsp-experiment-0000000000000000",
                    expected_review_id=review["review_id"]).generate()
            with self.assertRaisesRegex(ValueError, "expected review ID"):
                DspExperimentWorkflow(*basic,
                    expected_ir_id=document["flowgraph_ir_id"],
                    expected_experiment_id=receipt["experiment_id"],
                    expected_review_id="dsp-experiment-review-0000000000000000").generate()
            err = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err):
                code = dsp_main(["generate", "--state-dir", str(workflow.state_dir),
                                 "--task-id", workflow.task_id,
                                 "--index", str(workflow.block_index),
                                 "--environment", str(workflow.environment)])
            self.assertEqual(2, code)
            self.assertIn("require expected IR, experiment, and review IDs", err.getvalue())
            self.assertFalse((workflow.state_dir / "dsp-experiments" /
                              receipt["experiment_id"] / "generated").exists())

    def test_a_b_a_reapproval_uses_new_experiment_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = self._workflow(Path(directory))
            original, old_clearance, index, environment = workflow.original()
            old_receipt = workflow.submit(document)
            _review_after_read(workflow, _review(document, old_receipt["experiment_id"]))
            original_draft = copy.deepcopy(original)
            original_draft.pop("artifact")
            common = ["--state-dir", str(workflow.state_dir),
                      "--index", str(workflow.block_index),
                      "--environment", str(workflow.environment)]

            def rebase(snapshot: str) -> None:
                next_environment = copy.deepcopy(environment)
                next_environment["snapshot_id"] = snapshot
                workflow.environment.write_text(json.dumps(next_environment), encoding="utf-8")
                changed = copy.deepcopy(original_draft)
                changed["provenance"]["environment_snapshot_id"] = snapshot
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = flowgraph_main(["--document", json.dumps(changed), *common])
                self.assertEqual(0, code, err.getvalue())

            rebase("environment-intermediate")
            rebase(environment["snapshot_id"])
            self.assertEqual(3, read_active_ir(workflow.state_dir)["epoch"])
            self.assertFalse((workflow.state_dir / "reviewer-clearance.json").exists())
            current = json.loads((workflow.state_dir / "flowgraph-ir.json").read_text())
            self.assertEqual(original["artifact"]["ir_id"], current["artifact"]["ir_id"])
            spec = TaskSpecStore().load(workflow.state_dir)
            active = read_active_ir(workflow.state_dir)
            draft = review_document(current["artifact"]["ir_id"])
            draft["verdict"] = "plausible"
            context = ReviewContextBuilder().build(current, index, environment, spec, active)
            draft.update({key: context[key] for key in
                          ("task_spec_id", "active_ir_epoch", "review_state_id")})
            new_review = DspReviewRecorder().record(draft, current, index, environment,
                                                    spec, active)
            new_clearance = ReviewerClearanceRecorder().record(
                current, new_review, index, environment, spec, active,
            )
            write_pointer(workflow.state_dir / "reviews" /
                          f"{new_review['artifact']['review_id']}.json", new_review)
            write_pointer(workflow.state_dir / "reviewer-clearance.json", new_clearance)
            self.assertNotEqual(old_clearance["artifact"]["clearance_id"],
                                new_clearance["artifact"]["clearance_id"])
            _approve_core(workflow)
            document = _document(workflow)
            new_receipt = workflow.submit(document)
            self.assertNotEqual(old_receipt["experiment_id"], new_receipt["experiment_id"])
            self.assertTrue(workflow.context()["review_required"])
            self.assertFalse((workflow.state_dir / "dsp-experiments" /
                              new_receipt["experiment_id"] / "simulation" / "report.json").exists())

    def test_verbatim_projection_review_gate_and_hardware_boundary(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = self._workflow(Path(directory), hardware=True)
            self.assertIsNone(workflow.context()["experiment"])
            receipt = workflow.submit(document)
            context = workflow.context()
            self.assertTrue(context["original_ir"]["hardware_binding"]["required"])
            self.assertEqual(["envelope"], [node["id"] for node in context["experiment"]["core"]["nodes"]])
            self.assertFalse(context["experiment"]["simulation_flowgraph"]["hardware_binding"]["required"])
            self.assertEqual(1, len(context["experiment"]["core"]["boundary_inputs"]))
            self.assertEqual(1, len(context["experiment"]["core"]["boundary_outputs"]))
            with self.assertRaisesRegex(ValueError, "not received an independent review"):
                workflow.generate()
            _review_after_read(workflow, _review(document, receipt["experiment_id"], "revise_analyst"))
            with self.assertRaisesRegex(ValueError, "not been approved"):
                workflow.generate()
            _review_after_read(workflow, _review(document, receipt["experiment_id"]))
            self.assertFalse(workflow.context()["review_required"])
            self.assertEqual("dsp_simulation", workflow.generate()["stage"])

    def test_new_experiment_invalidates_old_second_review(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = self._workflow(Path(directory))
            first = workflow.submit(document)
            _review_after_read(workflow, _review(document, first["experiment_id"]))
            changed = copy.deepcopy(document)
            changed["simulation_plan"]["predictions"][0]["maximum"] = 1006
            second = workflow.submit(changed)
            self.assertNotEqual(first["experiment_id"], second["experiment_id"])
            self.assertTrue(workflow.context()["review_required"])
            self.assertFalse((workflow.state_dir / "dsp-experiment-review.json").exists())
            with self.assertRaisesRegex(ValueError, "not received an independent review"):
                workflow.generate()

    def test_rejects_external_input_even_when_original_ir_declares_it(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workflow, document = self._workflow(root)
            original = workflow.original()[0]
            declared = next(asset["path"] for asset in original["assets"]
                            if asset["direction"] == "input")
            document["simulation_plan"]["assets"][0]["path"] = declared
            with self.assertRaisesRegex(ValueError, "Analyst-generated fixture"):
                workflow.submit(document)
            alternate = root / "other.cf32"
            alternate.write_bytes((root / "tone.cf32").read_bytes())
            document["simulation_plan"]["assets"][0]["path"] = str(alternate)
            with self.assertRaisesRegex(ValueError, "Analyst-generated fixture"):
                workflow.submit(document)

    def test_requires_declared_generated_input_before_review(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = self._workflow(Path(directory))
            missing = copy.deepcopy(document)
            del missing["simulation_plan"]["fixtures"]
            with self.assertRaisesRegex(Exception, "fixtures"):
                workflow.submit(missing)
            missing = copy.deepcopy(document)
            missing["simulation_plan"]["fixtures"] = []
            with self.assertRaises(Exception):
                workflow.submit(missing)
            mismatch = copy.deepcopy(document)
            mismatch["simulation_plan"]["fixtures"][0]["asset_id"] = "unknown_input"
            with self.assertRaisesRegex(ValueError, "every simulation input"):
                workflow.submit(mismatch)
            unrepresentable = copy.deepcopy(document)
            unrepresentable["simulation_plan"]["fixtures"][0].update(
                {"sample_format": "f32_le", "offset_imag": 0.25})
            with self.assertRaisesRegex(ValueError, "cannot represent an imaginary offset"):
                workflow.submit(unrepresentable)

    def test_analyst_declared_tone_fixture_is_generated_and_frozen(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = self._workflow(Path(directory), hardware=True)
            document["simulation_plan"]["fixtures"][0]["sample_count"] = 9600
            document["simulation_plan"]["fixtures"][0]["offset_imag"] = 0.25
            receipt = workflow.submit(document)
            experiment = workflow.context()["experiment"]
            generated = experiment["simulation_flowgraph"]["assets"][0]
            self.assertTrue(Path(generated["path"]).is_file())
            self.assertEqual(9600 * 8, Path(generated["path"]).stat().st_size)
            self.assertEqual(generated["sha256"], hashlib.sha256(Path(generated["path"]).read_bytes()).hexdigest())
            values = struct.unpack("<ff", Path(generated["path"]).read_bytes()[:8])
            self.assertAlmostEqual(0.8, values[0], places=6)
            self.assertAlmostEqual(0.25, values[1], places=6)
            self.assertEqual(receipt["experiment_id"], workflow.submit(document)["experiment_id"])
            _review_after_read(workflow, _review(document, receipt["experiment_id"]))
            self.assertEqual("dsp_simulation", workflow.generate()["stage"])
            Path(generated["path"]).write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError, "fixture missing or modified"):
                workflow.context()

    def test_detected_hardware_original_can_generate_headless_core_experiment(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            session_id = "test-dsp-hardware-session"
            state = root / TaskSpecStore.task_id_for_session(session_id)
            (state / "flowgraphs").mkdir(parents=True)
            (state / "reviews").mkdir()
            index = copy.deepcopy(BLOCK_INDEX)
            index["blocks"][0]["parameters"].append({
                "id": "repeat", "dtype": "enum", "has_default": True,
                "default": "True", "options": ["True", "False"],
            })
            index["blocks"] += [
                {"id": "uhd_usrp_source", "parameters": [], "inputs": [],
                 "outputs": [{"id": "0", "domain": "stream", "dtype": "complex"}],
                 "semantics": {"hardware_related": True}},
                {"id": "uhd_usrp_sink", "parameters": [],
                 "inputs": [{"id": "0", "domain": "stream", "dtype": "float"}],
                 "outputs": [], "semantics": {"hardware_related": True}},
            ]
            environment = copy.deepcopy(ENVIRONMENT)
            environment["devices"] = [{
                "device_id": "device-uhd-test", "kind": "sdr", "driver": "uhd",
                "direction_status": "verified",
                "capabilities": ["rx", "tx"],
            }]
            original = flowgraph_document()
            original["hardware_binding"] = {
                "required": True, "devices": [{"device_id": "device-uhd-test"}],
            }
            original["assets"] = []
            original["variables"] = []
            original["nodes"][0].update({"block_id": "uhd_usrp_source", "parameters": {}})
            original["nodes"][2].update({"block_id": "uhd_usrp_sink", "parameters": {}})
            ir = FlowgraphIrRecorder().record(original, index, environment)
            spec = TaskSpecStore().record(state, session_id, [
                {"message_id": "msg-user-1", "text": "Verify SDR DSP flowgraph with known IQ"},
            ])
            active = {"schema_version": "active-ir/v1",
                      "flowgraph_ir_id": ir["artifact"]["ir_id"], "epoch": 1}
            write_pointer(state / "flowgraph-ir.json", ir)
            write_pointer(state / "active-ir.json", active)
            draft = review_document(ir["artifact"]["ir_id"])
            draft["verdict"] = "plausible"
            context = ReviewContextBuilder().build(ir, index, environment, spec, active)
            draft.update({key: context[key] for key in
                          ("task_spec_id", "active_ir_epoch", "review_state_id")})
            review = DspReviewRecorder().record(draft, ir, index, environment, spec, active)
            clearance = ReviewerClearanceRecorder().record(ir, review, index, environment,
                                                           spec, active)
            for path, value in (
                (root / "index.json", index), (root / "environment.json", environment),
                (state / "flowgraphs" / f"{ir['artifact']['ir_id']}.json", ir),
                (state / "reviews" / f"{review['artifact']['review_id']}.json", review),
                (state / "reviewer-clearance.json", clearance),
            ):
                path.write_text(json.dumps(value))
            workflow = DspExperimentWorkflow(state, state.name, root / "index.json",
                                             root / "environment.json")
            _approve_core(workflow)
            document = _document(workflow)
            document["simulation_plan"]["fixtures"][0]["sample_count"] = 9600
            receipt = workflow.submit(document)
            _review_after_read(workflow, _review(document, receipt["experiment_id"]))
            generated = workflow.generate()
            self.assertEqual("no_gui", generated["generate_options"])
            self.assertFalse((state / "generated" / ir["artifact"]["ir_id"] /
                              f"{state.name}.grc").exists())

    def test_planner_revision_lineage_verifies_second_review(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = self._workflow(Path(directory))
            original, clearance, _, _ = workflow.original()
            original_review = json.loads((workflow.state_dir / "reviews" /
                                          f"{clearance['review_id']}.json").read_text())
            (workflow.state_dir / "flowgraph-ir.json").write_text(json.dumps(original))
            (workflow.state_dir / "dsp-review.json").write_text(json.dumps(original_review))
            receipt = workflow.submit(document)
            second = _review_after_read(workflow, _review(document, receipt["experiment_id"], "revise_planner"))
            revised = copy.deepcopy(original)
            revised.pop("artifact")
            revised["assumptions"].append("Corrected after second review.")
            revised["lineage"] = {
                "parent_flowgraph_ir_id": original["artifact"]["ir_id"],
                "source_review_id": original_review["artifact"]["review_id"],
                "addressed_findings": ["BAD_VECTOR"],
                "source_failure": {"kind": "experiment_review",
                                   "artifact_id": second["review_id"]},
            }
            args = ["--state-dir", str(workflow.state_dir), "--index", str(workflow.block_index),
                    "--environment", str(workflow.environment), "--document", json.dumps(revised)]
            with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
                code = flowgraph_main(args)
            self.assertEqual(0, code, out.getvalue())
            self.assertEqual(second["review_id"], json.loads(out.getvalue())["lineage"]["source_failure"]["artifact_id"])

    def test_planner_revision_lineage_verifies_core_review(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = self._workflow(Path(directory))
            original, clearance, _, _ = workflow.original()
            original_review = json.loads((workflow.state_dir / "reviews" /
                                          f"{clearance['review_id']}.json").read_text())
            (workflow.state_dir / "flowgraph-ir.json").write_text(json.dumps(original))
            (workflow.state_dir / "dsp-review.json").write_text(json.dumps(original_review))
            core_review = _core_review_after_read(workflow, {
                "schema_version": "dsp-core-review/v1",
                "flowgraph_ir_id": document["flowgraph_ir_id"],
                "core_id": document["core_id"],
                "verdict": "revise_planner",
                "summary": "The original DSP operation is missing a required correction",
                "findings": [{"code": "CORE_DESIGN", "evidence": "original_ir.nodes.envelope",
                              "reason": "The original computation needs revision"}],
            })
            revised = copy.deepcopy(original)
            revised.pop("artifact")
            revised["assumptions"].append("Corrected after core review.")
            revised["lineage"] = {
                "parent_flowgraph_ir_id": original["artifact"]["ir_id"],
                "source_review_id": original_review["artifact"]["review_id"],
                "addressed_findings": ["CORE_DESIGN"],
                "source_failure": {"kind": "core_review",
                                   "artifact_id": core_review["core_review_id"]},
            }
            args = ["--state-dir", str(workflow.state_dir),
                    "--index", str(workflow.block_index),
                    "--environment", str(workflow.environment),
                    "--document", json.dumps(revised)]
            with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
                code = flowgraph_main(args)
            self.assertEqual(0, code, out.getvalue())
            self.assertEqual(core_review["core_review_id"],
                             json.loads(out.getvalue())["lineage"]["source_failure"]["artifact_id"])

    def test_generated_dsp_grc_compiles_with_installed_grcc(self):
        if not shutil.which("grcc"):
            self.skipTest("grcc unavailable")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workflow, document = self._workflow(root)
            receipt = workflow.submit(document)
            _review_after_read(workflow, _review(document, receipt["experiment_id"]))
            generated = workflow.generate()
            output = root / "grcc-output"
            output.mkdir()
            result = subprocess.run(["grcc", "-o", str(output), generated["grc_output"]],
                                    capture_output=True, text=True, check=False, timeout=30)
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertTrue((output / f"{workflow.task_id.replace('-', '_')}.py").is_file())

    @unittest.skipUnless(shutil.which("grcc"), "requires installed grcc")
    def test_analyst_generated_fixture_runs_directly_on_host(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = self._workflow(Path(directory))
            host_output = Path(directory) / "existing-host-output.wav"
            host_output.write_bytes(b"must remain unchanged")
            document["simulation_plan"]["assets"][1]["path"] = str(host_output)
            document["simulation_plan"]["fixtures"][0]["offset_imag"] = 0.25
            document["simulation_plan"]["predictions"].extend([
                {"asset_id": "test_output", "metric": "peak_amplitude", "value_type": "number",
                 "minimum": 0.837, "maximum": 0.839,
                 "derivation": "peak magnitude = sqrt((0.5+0.3)^2+0.25^2)"},
                {"asset_id": "test_output", "metric": "rms_amplitude", "value_type": "number",
                 "minimum": 0.596, "maximum": 0.600,
                 "derivation": "RMS magnitude = sqrt(0.5^2+0.3^2/2+0.25^2)"},
            ])
            receipt = workflow.submit(document)
            experiment = workflow.context()["experiment"]
            input_asset = experiment["simulation_flowgraph"]["assets"][0]
            output_asset = experiment["simulation_flowgraph"]["assets"][1]
            self.assertIn("/fixtures/", input_asset["path"])
            self.assertTrue(output_asset["path"].startswith("outputs/"))
            self.assertEqual(4800 * 8, Path(input_asset["path"]).stat().st_size)
            _review_after_read(workflow, _review(document, receipt["experiment_id"]))
            workflow.generate()
            compilation = workflow.compile()
            self.assertEqual("compiled", compilation["outcome"], compilation["diagnostic_excerpt"])
            result = workflow.run()
            self.assertEqual("passed", result["outcome"])
            self.assertEqual("host_direct", result["runtime"]["execution_mode"])
            self.assertEqual(b"must remain unchanged", host_output.read_bytes())
            self.assertEqual(output_asset["path"], result["outputs"][0]["runtime_path"])
            self.assertEqual(input_asset["path"], result["inputs"][0]["path"])
            self.assertEqual(input_asset["sha256"], result["inputs"][0]["sha256"])
            self.assertEqual(4800, result["outputs"][0]["metrics"]["frames"])
            self.assertEqual(1000.0, result["outputs"][0]["metrics"]["dominant_frequency_hz"])
            self.assertGreater(result["outputs"][0]["metrics"]["peak_amplitude"], 0.83)
            self.assertEqual("release", workflow.finalize()["route"])

    def test_rejects_missing_boundary_and_core_side_effect(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = self._workflow(Path(directory))
            bad = copy.deepcopy(document)
            bad["simulation_plan"]["adapter_connections"].pop()
            with self.assertRaisesRegex(ValueError, "cover every original DSP boundary"):
                workflow.submit(bad)
            bad = copy.deepcopy(document)
            bad["core_node_ids"] = ["source", "envelope"]
            with self.assertRaisesRegex(ValueError, "approved core unchanged"):
                workflow.submit(bad)
            with self.assertRaisesRegex(ValueError, "side effects"):
                workflow.core_submit({"schema_version": "dsp-core-selection/v1",
                                      "flowgraph_ir_id": document["flowgraph_ir_id"],
                                      "core_node_ids": ["source", "envelope"]})
            bad = copy.deepcopy(document)
            bad["simulation_plan"]["assets"][0]["sha256"] = "0" * 64
            with self.assertRaisesRegex(ValueError, "fixture hash differs"):
                workflow.submit(bad)
            bad = copy.deepcopy(document)
            bad["simulation_plan"]["predictions"][0]["metric"] = "undeclared_analyst_metric"
            with self.assertRaisesRegex(ValueError, "measurement output contract"):
                workflow.submit(bad)

    def test_analyst_may_choose_an_arbitrary_metric_name_with_matching_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = self._workflow(Path(directory))
            missing_program = copy.deepcopy(document)
            missing_program["simulation_plan"].pop("measurement_program")
            with self.assertRaisesRegex(ValueError, "new experiments require an Analyst-defined measurement_program"):
                workflow.submit(missing_program)
            program = document["simulation_plan"]["measurement_program"]
            chosen_name = "envelope_ac_spectral_peak_hz"
            program["source"] = program["source"].replace("dominant_frequency_hz", chosen_name)
            program["outputs"][0]["metrics"][1]["name"] = chosen_name
            document["simulation_plan"]["predictions"][0]["metric"] = chosen_name
            self.assertEqual("awaiting_independent_review", workflow.submit(document)["status"])

    def test_compile_simulate_then_original_compile_and_tamper_detection(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = self._workflow(Path(directory))
            receipt = workflow.submit(document)
            _review_after_read(workflow, _review(document, receipt["experiment_id"]))
            workflow.generate()
            with self.assertRaisesRegex(FileNotFoundError, "report.json"):
                workflow.finalize()
            with mock.patch.object(GrcCompiler, "compile_command", return_value=["grcc"]), \
                    mock.patch.object(GrcCompiler, "command", side_effect=_compiled_command):
                compiled = workflow.compile()
            self.assertEqual("compiled", compiled["outcome"])
            with mock.patch.object(SimulationRunner, "host_command", return_value=["python"]), \
                    mock.patch.object(SimulationRunner, "command", side_effect=_runtime_command):
                simulated = workflow.run()
            self.assertEqual("passed", simulated["outcome"])
            self.assertTrue(simulated["prediction_checks"][0]["passed"])
            with mock.patch.object(GrcCompiler, "compile_command", return_value=["grcc"]), \
                    mock.patch.object(GrcCompiler, "command", side_effect=_compiled_command):
                delivered = workflow.finalize()
            self.assertEqual("release", delivered["route"])
            self.assertTrue(Path(delivered["grc_path"]).is_file())
            self.assertTrue(Path(delivered["python_path"]).is_file())
            analysis = {
                "schema_version": "dsp-analysis/v1", "flowgraph_ir_id": document["flowgraph_ir_id"],
                "experiment_id": receipt["experiment_id"],
                "experiment_review_id": workflow.context()["review"]["review_id"],
                "dsp_compile_report_id": compiled["report_id"],
                "simulation_report_id": simulated["report_id"],
                "prediction_results": simulated["prediction_checks"],
                "original_compile_report_id": delivered["compile_report_id"],
                "route": "release", "stage": "delivery", "summary": "offline test passed",
                "evidence": ["prediction frequency within frozen interval"],
                "self_check": ["verified 48 kHz input and envelope derivation"],
                "remaining_uncertainty": ["SDR hardware not exercised"],
            }
            report_receipt = workflow.report(analysis)
            self.assertEqual("release", report_receipt["route"])
            self.assertEqual(report_receipt["analysis_id"], workflow.analysis_get()["analysis_id"])
            Path(simulated["outputs"][0]["artifact"]).write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError, "output was modified"):
                workflow.run_get()
            with self.assertRaisesRegex(ValueError, "output was modified"):
                workflow.analysis_get()

    def test_prediction_mismatch_blocks_final_original_compile(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = self._workflow(Path(directory))
            document["simulation_plan"]["predictions"][0]["minimum"] = 1995
            document["simulation_plan"]["predictions"][0]["maximum"] = 2005
            receipt = workflow.submit(document)
            _review_after_read(workflow, _review(document, receipt["experiment_id"]))
            workflow.generate()
            with mock.patch.object(GrcCompiler, "compile_command", return_value=["grcc"]), \
                    mock.patch.object(GrcCompiler, "command", side_effect=_compiled_command):
                workflow.compile()
            with mock.patch.object(SimulationRunner, "host_command", return_value=["python"]), \
                    mock.patch.object(SimulationRunner, "command", side_effect=_runtime_command):
                result = workflow.run()
            self.assertEqual("prediction_mismatch", result["outcome"])
            with self.assertRaisesRegex(ValueError, "prediction passes"):
                workflow.finalize()
            analysis = {
                "schema_version": "dsp-analysis/v1", "flowgraph_ir_id": document["flowgraph_ir_id"],
                "experiment_id": receipt["experiment_id"],
                "experiment_review_id": workflow.context()["review"]["review_id"],
                "dsp_compile_report_id": workflow.compile_get()["report_id"],
                "simulation_report_id": result["report_id"],
                "prediction_results": result["prediction_checks"],
                "original_compile_report_id": None, "route": "revise_analyst",
                "stage": "prediction", "summary": "Analyst predicted wrong frequency",
                "evidence": ["1 kHz measured, Analyst predicted 2 kHz"],
                "self_check": [], "remaining_uncertainty": [],
            }
            with self.assertRaisesRegex(ValueError, "Analyst revision"):
                workflow.report(analysis)
            analysis["self_check"] = ["found a 2 kHz error in my own analytic prediction"]
            self.assertEqual("revise_analyst", workflow.report(analysis)["route"])

    def test_original_compile_failure_is_handed_to_planner_with_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = self._workflow(Path(directory))
            receipt = workflow.submit(document)
            _review_after_read(workflow, _review(document, receipt["experiment_id"]))
            workflow.generate()
            with mock.patch.object(GrcCompiler, "compile_command", return_value=["grcc"]), \
                    mock.patch.object(GrcCompiler, "command", side_effect=_compiled_command):
                dsp_compile = workflow.compile()
            with mock.patch.object(SimulationRunner, "host_command", return_value=["python"]), \
                    mock.patch.object(SimulationRunner, "command", side_effect=_runtime_command):
                simulated = workflow.run()
            failed = {"exit_code": 1, "timed_out": False, "stdout": "",
                      "stderr": "original graph has an invalid block parameter",
                      "log_truncated": False}
            with mock.patch.object(GrcCompiler, "compile_command", return_value=["grcc"]), \
                    mock.patch.object(GrcCompiler, "command", return_value=failed):
                delivery = workflow.finalize()
            self.assertEqual("needs_attribution", delivery["route"])
            self.assertEqual("compile_failed", delivery["compile_outcome"])
            self.assertIsNone(delivery["python_path"])
            analysis = {
                "schema_version": "dsp-analysis/v1", "flowgraph_ir_id": document["flowgraph_ir_id"],
                "experiment_id": receipt["experiment_id"],
                "experiment_review_id": workflow.context()["review"]["review_id"],
                "dsp_compile_report_id": dsp_compile["report_id"],
                "simulation_report_id": simulated["report_id"],
                "prediction_results": simulated["prediction_checks"],
                "original_compile_report_id": delivery["compile_report_id"],
                "route": "revise_planner", "stage": "original_compile",
                "summary": "Original graph parameter rejected by grcc",
                "evidence": [delivery["diagnostic_excerpt"]], "self_check": [],
                "remaining_uncertainty": [],
            }
            self.assertEqual("revise_planner", workflow.report(analysis)["route"])
            self.assertEqual("revise_planner", workflow.analysis_get()["document"]["route"])


if __name__ == "__main__":
    unittest.main()
