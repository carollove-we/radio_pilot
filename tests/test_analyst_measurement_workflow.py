
import io
import json
import math
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from gnu_radio_dsp_experiment import DspExperimentWorkflow
from gnu_radio_dsp_experiment.cli import main as experiment_cli
from gnu_radio_flowgraph_ir.current import task_binding
from gnu_radio_review.reader import main as context_cli
from tests.test_dsp_experiment import (
    _document,
    _ready_original,
    _review,
    _review_after_read,
)
from tests.test_simulation import _fixture, _installed_grc

from .current_workflow import submit_current


@unittest.skipUnless(_installed_grc(), "requires installed GNU Radio")
class AnalystMeasurementWorkflowTests(unittest.TestCase):
    def test_new_submission_cannot_fall_back_to_fixed_legacy_metrics(self):
        with tempfile.TemporaryDirectory() as directory:
            runner, _ = _fixture(Path(directory))
            workflow = DspExperimentWorkflow(
                runner.state_dir, runner.task_id, runner.block_index, runner.environment
            )
            _ready_original(workflow)
            document = _document(workflow)
            document["simulation_plan"].pop("measurement_program", None)
            with self.assertRaisesRegex(ValueError, "measurement_program.*required"):
                submit_current(workflow, document)
            self.assertFalse((workflow.state_dir / "dsp-experiment.json").exists())

    def test_rejected_capture_mutation_reaches_agent_with_persisted_diagnostics(self):
        with tempfile.TemporaryDirectory() as directory:
            runner, _ = _fixture(Path(directory))
            workflow = DspExperimentWorkflow(runner.state_dir, runner.task_id, runner.block_index, runner.environment)
            document = _document(workflow)
            plan = document["simulation_plan"]
            plan["measurement_program"]["source"] = """import sys
def measure(captures):
    print('capture mutation diagnostic', file=sys.stderr, flush=True)
    with open(captures['test_output']['path'], 'ab') as stream:
        stream.write(b'changed')
    return {'test_output': {'frames': 0, 'dominant_frequency_hz': 0,
                           'peak_amplitude': 0, 'rms_amplitude': 0}}
"""
            receipt = submit_current(workflow, document)
            review = _review_after_read(workflow, _review(document, receipt["experiment_id"]))
            workflow.generate()
            self.assertEqual("compiled", workflow.compile()["outcome"])
            err, output = io.StringIO(), io.StringIO()
            with redirect_stderr(err), redirect_stdout(output):
                code = experiment_cli([
                    "run", "--expected-epoch", str(task_binding(workflow.state_dir)["epoch"]),
                    "--state-dir", str(workflow.state_dir), "--task-id", workflow.task_id,
                    "--index", str(workflow.block_index), "--environment", str(workflow.environment),
                    "--expect-ir-id", document["flowgraph_ir_id"],
                    "--expect-experiment-id", receipt["experiment_id"],
                    "--expect-review-id", review["review_id"],
                ])
            self.assertEqual(0, code, err.getvalue())
            report=json.loads(output.getvalue())
            self.assertEqual('measurement_failed',report['outcome'])
            self.assertIn('Read-only file system',report['measurement']['error'])
            from gnu_radio_dsp_experiment.failures import current_failure
            from gnu_radio_dsp_experiment.failures import feedback as fault_feedback
            failure=current_failure(workflow.state_dir)
            feedback=fault_feedback(workflow.state_dir,failure)
            self.assertIn('revise_analyst',feedback['allowed_routes'])
            self.assertEqual('MEASUREMENT_FAILED',feedback['failure_code'])
            case_dir = Path(report["outputs"][0]["artifact"]).parent.parent
            self.assertTrue((case_dir / "runtime.log").is_file())
            self.assertTrue((case_dir.parents[1] / "report.json").is_file())
            response = io.StringIO()
            # This is the same reader used by gnu-radio-context_read, with no
            # context_id: the error's artifact can be fetched directly.
            with redirect_stdout(response), redirect_stderr(io.StringIO()):
                code = context_cli([
                    "--state-dir", str(workflow.state_dir), "--session-id", "analyst-failure",
                    "--agent", "simulation-analyst", "--artifact-id", feedback["failure_id"],
                ])
            self.assertEqual(0, code)
            diagnostic = json.loads(response.getvalue())
            self.assertIn("capture mutation diagnostic", json.dumps(diagnostic))
            self.assertIn("Read-only file system", json.dumps(diagnostic))

    def test_custom_typed_measurement_is_reviewed_executed_and_delivered(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runner, _ = _fixture(root, str(root / "final.wav"))
            workflow = DspExperimentWorkflow(
                runner.state_dir, runner.task_id, runner.block_index, runner.environment
            )
            _ready_original(workflow)
            document = _document(workflow)
            plan = document["simulation_plan"]
            names = {
                "envelope_dc": "number",
                "first_samples": "array",
                "geometry": "object",
                "positive_envelope": "boolean",
                "encoding": "string",
                "unknown_tag": "null",
            }
            plan["measurement_program"] = {
                "language": "python",
                "source": """import wave
import numpy as np
def measure(captures):
    with wave.open(captures['test_output']['path'], 'rb') as wav:
        frames, channels = wav.getnframes(), wav.getnchannels()
        x = np.frombuffer(wav.readframes(frames), dtype='<i2').astype(float)/32768
    return {'test_output': {'envelope_dc': float(x.mean()), 'first_samples': x[:3].tolist(),
        'geometry': {'frames':frames,'channels':channels}, 'positive_envelope': bool(x.min()>0.1),
        'encoding':'PCM16','unknown_tag':None}}
""",
                "outputs": [
                    {
                        "asset_id": "test_output",
                        "metrics": [
                            {"name": name, "value_type": kind}
                            for name, kind in names.items()
                        ],
                    }
                ],
            }
            expected = {
                "envelope_dc": 0.5,
                "first_samples": [
                    0.5 + 0.3 * math.cos(2 * math.pi * 1000 * n / 48000)
                    for n in range(3)
                ],
                "geometry": {"frames": 4800, "channels": 1},
                "positive_envelope": True,
                "encoding": "PCM16",
                "unknown_tag": None,
            }
            plan["cases"][0]["predictions"] = [
                {
                    "asset_id": "test_output",
                    "metric": name,
                    "value_type": kind,
                    "expected": expected[name],
                    "abs_tolerance": 0.0001,
                    "derivation": "Positive known envelope preserves the 0.5 DC and 0.3 cosine; header geometry follows finite input",
                }
                for name, kind in names.items()
            ]
            receipt = submit_current(workflow, document)
            with self.assertRaises(ValueError):
                workflow.generate()
            review = _review_after_read(workflow, _review(document, receipt["experiment_id"]))
            workflow.generate()
            compiled = workflow.compile()
            result = workflow.run()
            self.assertEqual("passed", result["outcome"])
            self.assertEqual(6, len(result["prediction_checks"]))
            self.assertTrue(
                all(check["passed"] for check in result["prediction_checks"])
            )
            self.assertEqual(None, result["outputs"][0]["metrics"]["unknown_tag"])
            self.assertEqual(result, workflow.run_get())
            delivery = workflow.finalize()
            analysis = {
                "schema_version": "dsp-analysis/v1",
                "flowgraph_ir_id": document["flowgraph_ir_id"],
                "experiment_id": receipt["experiment_id"],
                "experiment_review_id": review["review_id"],
                "dsp_compile_report_id": compiled["report_id"],
                "simulation_report_id": result["report_id"],
                "original_compile_report_id": delivery["compile_report_id"],
                "route": "release",
                "stage": "delivery",
                "summary": "Custom typed observations passed",
                "evidence": ["Six measured quantities matched"],
                "self_check": ["Actual PCM samples were read"],
                "remaining_uncertainty": [],
            }
            workflow.report(analysis)
            self.assertNotIn("prediction_results", analysis)
            with self.assertRaisesRegex(ValueError, "predicted types/values"):
                workflow.report({**analysis, "prediction_results": []})
            self.assertEqual(
                result["prediction_checks"],
                workflow.analysis_get()["document"]["prediction_results"],
            )
            state = (
                workflow.state_dir
                / "dsp-experiments"
                / receipt["experiment_id"]
                / "simulation"
            )
            from gnu_radio_artifacts.attempts import attempt_directory
            case = result["cases"][0]
            directory = attempt_directory(state, result) / "cases" / case["id"]
            measured = directory / case["report"]["measurement"]["outputs_path"]
            content = json.loads(measured.read_text())
            content["test_output"]["envelope_dc"] = 0.6
            measured.write_text(json.dumps(content))
            with self.assertRaisesRegex(ValueError, "modified"):
                workflow.run_get()

    def test_changed_measurement_source_requires_new_experiment_review(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runner, _ = _fixture(root, str(root / "final.wav"))
            workflow = DspExperimentWorkflow(
                runner.state_dir, runner.task_id, runner.block_index, runner.environment
            )
            _ready_original(workflow)
            document = _document(workflow)
            plan = document["simulation_plan"]
            plan["measurement_program"] = {
                "language": "python",
                "source": "def measure(captures):\n return {'test_output':{'custom':0.5}}\n",
                "outputs": [
                    {
                        "asset_id": "test_output",
                        "metrics": [{"name": "custom", "value_type": "number"}],
                    }
                ],
            }
            plan["cases"][0]["predictions"] = [
                {
                    "asset_id": "test_output",
                    "metric": "custom",
                    "value_type": "number",
                    "minimum": 0.4,
                    "maximum": 0.6,
                    "derivation": "Test revision identity only",
                }
            ]
            receipt = submit_current(workflow, document)
            _review_after_read(workflow, _review(document, receipt["experiment_id"]))
            plan["measurement_program"]["source"] += "# revised measurement source\n"
            revised = submit_current(workflow, document)
            self.assertNotEqual(receipt["experiment_id"], revised["experiment_id"])
            with self.assertRaises(ValueError):
                workflow.generate()
