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
from gnu_radio_dsp_experiment.runtime import ExperimentRunner
from gnu_radio_flowgraph_ir import FlowgraphIrRecorder
from gnu_radio_flowgraph_ir.cli import main as flowgraph_main
from gnu_radio_flowgraph_ir.current import (
    advance_active_ir,
    read_active_ir,
    task_binding,
    write_pointer,
)
from gnu_radio_review import (
    DspReviewRecorder,
    ReviewContextBuilder,
    ReviewerClearanceRecorder,
)
from gnu_radio_review.task_spec import TaskSpecStore

from .current_workflow import submit_current
from .fixture_specs import set_tone, tone_fixture
from .review_evidence import evidence_args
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


def _document(workflow, frequency=1000):
    original = json.loads((workflow.state_dir / "flowgraph-ir.json").read_text())
    task_spec = workflow.design_context()["task_spec"]
    document = {
        "schema_version": "dsp-experiment/v3",
        "flowgraph_ir_id": original["artifact"]["ir_id"],
        "simulation_plan": {
            "input_basis": {
                "task_spec_id": task_spec["task_spec_id"],
                "claims": [{"statement": "The original user request calls for a DSP test input",
                            "source_kind": "requirement",
                            "source_ref": "goal"}],
                "assumptions": ["A deterministic 1 kHz tone exercises the selected envelope path"],
            },
            "assets": [
                {"id": "test_input", "kind": "file", "direction": "input",
                 "path": "fixture://test_input", "format": "complex-f32-le"},
                {"id": "test_output", "kind": "file", "direction": "output",
                 "path": "captures/analyst-output.wav", "format": "wav"},
            ],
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
            "cases": [{
                "id": "tone",
                "fixtures": [tone_fixture("test_input", count=4800, frequency=frequency,
                    amplitude=.3, real=True, offset=.5)],
                "predictions": [{"asset_id": "test_output", "metric": "dominant_frequency_hz",
                                 "value_type": "number",
                                 "minimum": frequency - 5, "maximum": frequency + 5,
                                 "derivation": f"The {frequency} Hz deterministic input produces a dominant AC component at {frequency} Hz"}],
            }],
        },
    }
    plan = document["simulation_plan"]
    graph = {k: copy.deepcopy(v) for k,v in original.items() if k != "artifact"}
    graph.update(hardware_binding={"required":False,"devices":[]},
                 assets=plan.pop("assets"),variables=plan.pop("variables"),
                 nodes=plan.pop("adapter_nodes") + [copy.deepcopy(next(n for n in original["nodes"] if n["id"] == "envelope"))],
                 connections=plan.pop("adapter_connections"))
    document["simulation_flowgraph"] = graph
    return document


def _review_after_read(workflow, document):
    kwargs = evidence_args(workflow, "experiment") if document["verdict"] == "approved" else {}
    return workflow.review(document, **kwargs)


def _ready_original(workflow):
    original, clearance, _, _ = workflow.original()
    if not workflow.evidence_reader("original").covered(clearance["review_id"]):
        raise AssertionError("fixture original needs complete independent review evidence")
    return original, clearance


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
        _ready_original(workflow)
        return workflow, _document(workflow)


    def test_stale_current_ir_cannot_reuse_earlier_clearance(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = self._workflow(Path(directory))
            original, clearance, _, _ = workflow.original()
            write_pointer(workflow.state_dir / "flowgraph-ir.json", original)
            self.assertEqual(original["artifact"]["ir_id"],
                             workflow.original()[0]["artifact"]["ir_id"])
            experiment = submit_current(workflow, document)
            stored_experiment = json.loads((workflow.state_dir / "dsp-experiment.json").read_text())
            _review_after_read(workflow, _review(document, experiment["experiment_id"]))
            replacement_draft = copy.deepcopy(original)
            replacement_draft.pop("artifact")
            replacement_draft["assumptions"].append("New active design for stale-clearance test")
            replacement = FlowgraphIrRecorder().record(
                replacement_draft,
                json.loads(workflow.block_index.read_text()),
                json.loads(workflow.environment.read_text()),
            )
            previous = read_active_ir(workflow.state_dir)
            active = advance_active_ir(workflow.state_dir, replacement["artifact"]["ir_id"], changed=True, previous=previous)
            write_pointer(workflow.state_dir / "flowgraph-ir.json", replacement)
            write_pointer(workflow.state_dir / "active-ir.json", active)
            # Simulate a delayed writer restoring its old approval pointer.
            write_pointer(workflow.state_dir / "reviewer-clearance.json", clearance)
            write_pointer(workflow.state_dir / "dsp-experiment.json", stored_experiment)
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
            receipt = submit_current(workflow, document)
            review = _review_after_read(workflow, _review(document, receipt["experiment_id"]))
            basic = (workflow.state_dir, workflow.task_id, workflow.block_index,
                     workflow.environment)
            with self.assertRaisesRegex(ValueError, "expected IR ID"):
                DspExperimentWorkflow(*basic,
                    expected_ir_id="flowgraph-ir-0000000000000000",
                    expected_experiment_id=receipt["experiment_id"],
                    expected_review_id=review["review_id"]).generate()
            with self.assertRaisesRegex(ValueError, "expected experiment"):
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
            old_receipt = submit_current(workflow, document)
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
                    code = flowgraph_main(["--document", json.dumps(changed), "--expected-epoch", str(task_binding(workflow.state_dir)["epoch"]), *common])
                self.assertEqual(0, code, err.getvalue())

            rebase("environment-intermediate")
            rebase(environment["snapshot_id"])
            self.assertEqual(4, read_active_ir(workflow.state_dir)["epoch"])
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
            from .review_evidence import read_all
            reader = workflow.evidence_reader("original")
            proof, _ = read_all(reader)
            reader.bind(new_review["artifact"]["review_id"], reader.approve(proof["reviewer_session"], proof["evidence_receipt"]))
            self.assertNotEqual(old_clearance["artifact"]["clearance_id"],
                                new_clearance["artifact"]["clearance_id"])
            _ready_original(workflow)
            document = _document(workflow)
            new_receipt = submit_current(workflow, document)
            self.assertNotEqual(old_receipt["experiment_id"], new_receipt["experiment_id"])
            self.assertTrue(workflow.context()["review_required"])
            self.assertFalse((workflow.state_dir / "dsp-experiments" /
                              new_receipt["experiment_id"] / "simulation" / "report.json").exists())


    def test_new_experiment_invalidates_old_second_review(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = self._workflow(Path(directory))
            first = submit_current(workflow, document)
            _review_after_read(workflow, _review(document, first["experiment_id"]))
            changed = copy.deepcopy(document)
            changed["simulation_plan"]["cases"][0]["predictions"][0]["maximum"] = 1006
            second = submit_current(workflow, changed)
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
            document["simulation_flowgraph"]["assets"][0]["path"] = declared
            with self.assertRaisesRegex(ValueError, "fixture://"):
                submit_current(workflow, document)
            alternate = root / "other.cf32"
            alternate.write_bytes((root / "tone.cf32").read_bytes())
            document["simulation_flowgraph"]["assets"][0]["path"] = str(alternate)
            with self.assertRaisesRegex(ValueError, "fixture://"):
                submit_current(workflow, document)

    def test_requires_declared_generated_input_before_review(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = self._workflow(Path(directory))
            missing = copy.deepcopy(document)
            del missing["simulation_plan"]["cases"][0]["fixtures"]
            with self.assertRaisesRegex(Exception, "fixtures"):
                submit_current(workflow, missing)
            missing = copy.deepcopy(document)
            missing["simulation_plan"]["cases"][0]["fixtures"] = []
            with self.assertRaises(ValueError):
                submit_current(workflow, missing)
            mismatch = copy.deepcopy(document)
            mismatch["simulation_plan"]["cases"][0]["fixtures"][0]["asset_id"] = "unknown_input"
            with self.assertRaisesRegex(ValueError, "every experiment input"):
                submit_current(workflow, mismatch)
            unrepresentable = copy.deepcopy(document)
            unrepresentable["simulation_plan"]["cases"][0]["fixtures"][0]["sample_format"] = "f32_le"
            set_tone(unrepresentable["simulation_plan"]["cases"][0]["fixtures"][0], offset=[.5,.25])
            with self.assertRaises(ValueError):
                submit_current(workflow, unrepresentable)

    def test_analyst_declared_fixture_is_generated_only_after_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = self._workflow(Path(directory), hardware=True)
            set_tone(document["simulation_plan"]["cases"][0]["fixtures"][0], count=9600, offset=[.5,.25])
            receipt = submit_current(workflow, document)
            experiment = workflow.context()["experiment"]
            generated = experiment["simulation_flowgraph"]["assets"][0]
            self.assertEqual("fixture://test_input", generated["path"])
            fixture = workflow.fixture_path(receipt["experiment_id"], "test_input", "cf32_le", "tone")
            self.assertFalse(fixture.exists())
            self.assertNotIn("sha256", generated)
            self.assertEqual(receipt["experiment_id"], submit_current(workflow, document)["experiment_id"])
            with self.assertRaises(ValueError): workflow.generate()
            self.assertFalse(fixture.exists())
            _review_after_read(workflow, _review(document, receipt["experiment_id"]))
            self.assertEqual("dsp_simulation", workflow.generate()["stage"])
            self.assertEqual(9600 * 8, fixture.stat().st_size)
            real, imag = struct.unpack("<ff", fixture.read_bytes()[:8])
            self.assertAlmostEqual(.8, real, places=6)
            self.assertAlmostEqual(.25, imag, places=6)
            fixture.write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError,"modified"): workflow.context()

    def test_planner_revision_lineage_verifies_second_review(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = self._workflow(Path(directory))
            original, clearance, _, _ = workflow.original()
            original_review = json.loads((workflow.state_dir / "reviews" /
                                          f"{clearance['review_id']}.json").read_text())
            (workflow.state_dir / "flowgraph-ir.json").write_text(json.dumps(original))
            (workflow.state_dir / "dsp-review.json").write_text(json.dumps(original_review))
            receipt = submit_current(workflow, document)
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
                    "--environment", str(workflow.environment),
                    "--expected-epoch", str(__import__("gnu_radio_flowgraph_ir.current",fromlist=["task_binding"]).task_binding(workflow.state_dir)["epoch"]), "--document", json.dumps(revised)]
            with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
                code = flowgraph_main(args)
            self.assertEqual(0, code, out.getvalue())
            self.assertEqual(second["review_id"], json.loads(out.getvalue())["lineage"]["source_failure"]["artifact_id"])


    def test_generated_dsp_grc_compiles_with_installed_grcc(self):
        if not shutil.which("grcc"):
            self.skipTest("grcc unavailable")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workflow, document = self._workflow(root)
            receipt = submit_current(workflow, document)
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
            document["simulation_flowgraph"]["assets"][1]["path"] = str(host_output)
            set_tone(document["simulation_plan"]["cases"][0]["fixtures"][0], offset=[.5,.25])
            document["simulation_plan"]["cases"][0]["predictions"].extend([
                {"asset_id": "test_output", "metric": "peak_amplitude", "value_type": "number",
                 "minimum": 0.837, "maximum": 0.839,
                 "derivation": "peak magnitude = sqrt((0.5+0.3)^2+0.25^2)"},
                {"asset_id": "test_output", "metric": "rms_amplitude", "value_type": "number",
                 "minimum": 0.596, "maximum": 0.600,
                 "derivation": "RMS magnitude = sqrt(0.5^2+0.3^2/2+0.25^2)"},
            ])
            receipt = submit_current(workflow, document)
            experiment = workflow.context()["experiment"]
            input_asset = experiment["simulation_flowgraph"]["assets"][0]
            output_asset = experiment["simulation_flowgraph"]["assets"][1]
            self.assertEqual("fixture://test_input", input_asset["path"])
            self.assertTrue(output_asset["path"].startswith("outputs/"))
            fixture = workflow.fixture_path(receipt["experiment_id"], "test_input", "cf32_le", "tone")
            self.assertFalse(fixture.exists())
            _review_after_read(workflow, _review(document, receipt["experiment_id"]))
            workflow.generate()
            compilation = workflow.compile()
            self.assertEqual("compiled", compilation["outcome"], compilation["diagnostic_excerpt"])
            result = workflow.run()
            self.assertEqual("passed", result["outcome"])
            self.assertEqual("host_direct", result["runtime"]["execution_mode"])
            self.assertEqual(b"must remain unchanged", host_output.read_bytes())
            self.assertEqual(output_asset["path"], result["outputs"][0]["runtime_path"])
            self.assertEqual(fixture, Path(result["inputs"][0]["path"]))
            self.assertEqual(hashlib.sha256(fixture.read_bytes()).hexdigest(), result["inputs"][0]["sha256"])
            self.assertEqual(4800, result["outputs"][0]["metrics"]["frames"])
            self.assertEqual(1000.0, result["outputs"][0]["metrics"]["dominant_frequency_hz"])
            self.assertGreater(result["outputs"][0]["metrics"]["peak_amplitude"], 0.83)
            self.assertEqual("release", workflow.finalize()["route"])


    def test_analyst_may_choose_an_arbitrary_metric_name_with_matching_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = self._workflow(Path(directory))
            missing_program = copy.deepcopy(document)
            missing_program["simulation_plan"].pop("measurement_program")
            with self.assertRaisesRegex(ValueError, "measurement_program.*required"):
                submit_current(workflow, missing_program)
            program = document["simulation_plan"]["measurement_program"]
            chosen_name = "envelope_ac_spectral_peak_hz"
            program["source"] = program["source"].replace("dominant_frequency_hz", chosen_name)
            program["outputs"][0]["metrics"][1]["name"] = chosen_name
            document["simulation_plan"]["cases"][0]["predictions"][0]["metric"] = chosen_name
            self.assertEqual("awaiting_independent_review", submit_current(workflow, document)["status"])

    def test_compile_simulate_then_original_compile_and_tamper_detection(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = self._workflow(Path(directory))
            receipt = submit_current(workflow, document)
            _review_after_read(workflow, _review(document, receipt["experiment_id"]))
            workflow.generate()
            with self.assertRaisesRegex(FileNotFoundError, "report.json"):
                workflow.finalize()
            with mock.patch.object(GrcCompiler, "compile_command", return_value=["grcc"]), \
                    mock.patch.object(GrcCompiler, "command", side_effect=_compiled_command):
                compiled = workflow.compile()
            self.assertEqual("compiled", compiled["outcome"])
            with mock.patch.object(ExperimentRunner, "host_command", return_value=["python"]), \
                    mock.patch.object(ExperimentRunner, "command", side_effect=_runtime_command):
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
            document["simulation_plan"]["cases"][0]["predictions"][0]["minimum"] = 1995
            document["simulation_plan"]["cases"][0]["predictions"][0]["maximum"] = 2005
            receipt = submit_current(workflow, document)
            _review_after_read(workflow, _review(document, receipt["experiment_id"]))
            workflow.generate()
            with mock.patch.object(GrcCompiler, "compile_command", return_value=["grcc"]), \
                    mock.patch.object(GrcCompiler, "command", side_effect=_compiled_command):
                workflow.compile()
            with mock.patch.object(ExperimentRunner, "host_command", return_value=["python"]), \
                    mock.patch.object(ExperimentRunner, "command", side_effect=_runtime_command):
                result = workflow.run()
            self.assertEqual("prediction_mismatch", result["outcome"])
            with self.assertRaisesRegex(ValueError, "recorded failure"):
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
            receipt = submit_current(workflow, document)
            _review_after_read(workflow, _review(document, receipt["experiment_id"]))
            workflow.generate()
            with mock.patch.object(GrcCompiler, "compile_command", return_value=["grcc"]), \
                    mock.patch.object(GrcCompiler, "command", side_effect=_compiled_command):
                dsp_compile = workflow.compile()
            with mock.patch.object(ExperimentRunner, "host_command", return_value=["python"]), \
                    mock.patch.object(ExperimentRunner, "command", side_effect=_runtime_command):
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
