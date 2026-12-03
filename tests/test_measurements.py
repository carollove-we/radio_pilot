import os
import tempfile
import unittest
from pathlib import Path

from gnu_radio_dsp_experiment.measurements import (
    MAX_SOURCE_BYTES,
    measure_program,
    prediction_check,
    validate_measurement_program,
    verify_measurement_evidence,
)


def plan_for(source, metrics=None, predictions=None, timeout=10):
    return {
        "measurement_program": {
            "language": "python",
            "source": source,
            "outputs": [
                {
                    "asset_id": "out",
                    "metrics": metrics or [{"name": "custom", "value_type": "number"}],
                }
            ],
            "timeout_seconds": timeout,
        },
        "predictions": predictions or [],
    }


class MeasurementTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        (self.root / "capture.cf32").write_bytes(b"capture")
        self.captures = {
            "out": {
                "path": "capture.cf32",
                "format": "raw_cf32",
                "metadata": {"bytes": 7},
            }
        }

    def tearDown(self):
        self.temporary.cleanup()

    def test_arbitrary_phase_measurement_and_all_json_types(self):
        import numpy as np

        np.exp(0.3j * np.arange(32)).astype("<c8").tofile(self.root / "capture.cf32")
        source = """import numpy as np
def measure(captures):
    assert set(captures['out']) == {'path', 'format', 'metadata'}
    assert 'expected' not in captures['out']['metadata']
    x = np.fromfile(captures['out']['path'], dtype='<c8')
    increments = np.angle(x[1:] * np.conj(x[:-1]))
    return {'out': {
        'phase_increment_rad': float(np.mean(increments)),
        'first_phases': [float(value) for value in np.angle(x[:3])],
        'positive_rotation': bool(np.all(increments > 0)),
        'sample_count': int(len(x)), 'label': 'measured',
        'details': {'unit': 'rad', 'first': float(increments[0])},
        'optional': None}}
"""
        types = {
            "phase_increment_rad": "number",
            "first_phases": "array",
            "positive_rotation": "boolean",
            "sample_count": "integer",
            "label": "string",
            "details": "object",
            "optional": "null",
        }
        plan = plan_for(
            source,
            [
                {"name": name, "value_type": value_type}
                for name, value_type in types.items()
            ],
            [
                {
                    "asset_id": "out",
                    "metric": "phase_increment_rad",
                    "value_type": "number",
                    "expected": 0.3,
                    "abs_tolerance": 1e-6,
                }
            ],
        )
        # Outer prediction-looking fields never reach the measurement process.
        self.captures["out"]["expected"] = 99
        values, evidence = measure_program(plan, self.captures, self.root)
        self.assertEqual("passed", evidence["status"])
        self.assertAlmostEqual(0.3, values["out"]["phase_increment_rad"], places=6)
        self.assertTrue(
            prediction_check(
                plan["predictions"][0], values["out"]["phase_increment_rad"]
            )
        )
        self.assertEqual(
            values,
            verify_measurement_evidence(plan, self.captures, self.root, evidence),
        )
        self.assertFalse(Path(evidence["source_path"]).is_absolute())

    def test_evidence_survives_workspace_rename(self):
        stage = self.root / "stage"
        stage.mkdir()
        (stage / "capture.cf32").write_bytes(b"data")
        captures = {"out": {"path": str(stage / "capture.cf32")}}
        plan = plan_for("def measure(captures):\n    return {'out': {'custom': 4}}\n")
        metrics, evidence = measure_program(plan, captures, stage)
        final = self.root / "final"
        stage.rename(final)
        captures["out"]["path"] = str(final / "capture.cf32")
        self.assertEqual(
            metrics, verify_measurement_evidence(plan, captures, final, evidence)
        )

    def test_recursive_predictions_boolean_array_object_and_null(self):
        prediction = {
            "value_type": "object",
            "expected": {"bins": [1, 2], "found": True, "label": "peak", "none": None},
            "abs_tolerance": 0.01,
        }
        self.assertTrue(
            prediction_check(
                prediction,
                {"bins": [1.001, 1.995], "found": True, "label": "peak", "none": None},
            )
        )
        self.assertFalse(
            prediction_check(
                prediction,
                {"bins": [1.001, 1.995], "found": 1, "label": "peak", "none": None},
            )
        )
        self.assertFalse(
            prediction_check(
                prediction,
                {"bins": [1.001], "found": True, "label": "peak", "none": None},
            )
        )
        self.assertTrue(
            prediction_check({"value_type": "null", "expected": None}, None)
        )
        self.assertFalse(
            prediction_check({"value_type": "integer", "expected": 1}, 1.0)
        )
        self.assertTrue(prediction_check({"minimum": -1, "maximum": 1}, 0.5))
        self.assertFalse(prediction_check({"minimum": -1, "maximum": 1}, True))
        self.assertFalse(prediction_check({"expected": [0]}, [float("nan")]))
        self.assertFalse(prediction_check({"expected": 0, "abs_tolerance": -1}, 0))

    def test_output_contract_rejects_missing_extra_wrong_type_and_nan(self):
        sources = [
            "def measure(captures): return {'out': {}}",
            "def measure(captures): return {'out': {'custom': 1, 'extra': 2}}",
            "def measure(captures): return {'out': {'custom': True}}",
            "def measure(captures): return {'out': {'custom': float('nan')}}",
            "def measure(captures): print('noise'); return {'out': {'custom': 1}}",
            'import sys\ndef measure(captures): sys.stdout.write(\'{"out":{"custom":1,"custom":2}}\'); raise SystemExit(0)',
        ]
        for source in sources:
            with self.subTest(source=source):
                plan = plan_for(source)
                values, evidence = measure_program(plan, self.captures, self.root)
                self.assertEqual({}, values)
                self.assertEqual("failed", evidence["status"])
                self.assertIn("error", evidence)
                self.assertEqual(
                    {},
                    verify_measurement_evidence(
                        plan, self.captures, self.root, evidence
                    ),
                )

    def test_runtime_failure_retains_traceback(self):
        plan = plan_for(
            "def measure(captures):\n    raise RuntimeError('cannot calculate phase')"
        )
        values, evidence = measure_program(plan, self.captures, self.root)
        self.assertEqual({}, values)
        self.assertIn("cannot calculate phase", evidence["error"])
        self.assertNotEqual(0, evidence["exit_code"])
        self.assertEqual(
            {}, verify_measurement_evidence(plan, self.captures, self.root, evidence)
        )

    def test_timeout_terminates_measurement_process_group(self):
        source = """import os, subprocess, sys, time
def measure(captures):
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])
    open('child.pid', 'w').write(str(child.pid))
    open('child.namespace', 'w').write(os.readlink('/proc/self/ns/pid'))
    time.sleep(120)
"""
        plan = plan_for(source, timeout=1)
        values, evidence = measure_program(plan, self.captures, self.root)
        self.assertEqual({}, values)
        self.assertTrue(evidence["timed_out"])
        self.assertLess(evidence["elapsed_seconds"], 5)
        folder=(self.root/evidence["worker_path"]).parent
        self.assertTrue((folder/"child.pid").is_file())
        namespace=(folder/"child.namespace").read_text()
        for process in Path('/proc').iterdir():
            if not process.name.isdigit():continue
            try:
                if (process/'ns/pid').readlink().as_posix()==namespace:
                    self.assertIn('Z (zombie)',(process/'status').read_text())
            except (FileNotFoundError,PermissionError,ProcessLookupError):pass
        self.assertEqual(
            {}, verify_measurement_evidence(plan, self.captures, self.root, evidence)
        )

    def test_source_and_result_tampering_are_detected(self):
        plan = plan_for("def measure(captures): return {'out': {'custom': 2}}")
        _, evidence = measure_program(plan, self.captures, self.root)
        source = self.root / evidence["source_path"]
        original = source.read_bytes()
        source.write_text("changed")
        with self.assertRaisesRegex(ValueError, "source evidence was modified"):
            verify_measurement_evidence(plan, self.captures, self.root, evidence)
        source.write_bytes(original)
        (self.root / evidence["outputs_path"]).write_text('{"out":{"custom":3}}')
        with self.assertRaisesRegex(ValueError, "outputs evidence was modified"):
            verify_measurement_evidence(plan, self.captures, self.root, evidence)

    def test_capture_and_log_tampering_are_detected(self):
        plan = plan_for("def measure(captures): return {'out': {'custom': 2}}")
        _, evidence = measure_program(plan, self.captures, self.root)
        (self.root / "capture.cf32").write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "captures or metadata were modified"):
            verify_measurement_evidence(plan, self.captures, self.root, evidence)
        (self.root / "capture.cf32").write_bytes(b"capture")
        (self.root / evidence["stderr_path"]).write_text("changed log")
        with self.assertRaisesRegex(ValueError, "stderr evidence was modified"):
            verify_measurement_evidence(plan, self.captures, self.root, evidence)

    def test_invalid_programs_and_prediction_contracts_are_rejected(self):
        validate_measurement_program({})
        invalid = [
            {"measurement_program": {"language": "shell"}},
            plan_for("x" * (MAX_SOURCE_BYTES + 1)),
            plan_for("def broken("),
            plan_for("pass", timeout=0),
            plan_for("pass", [{"name": "a", "value_type": "complex"}]),
            plan_for(
                "pass",
                predictions=[{"asset_id": "out", "metric": "other", "expected": 1}],
            ),
            plan_for(
                "pass",
                predictions=[
                    {
                        "asset_id": "out",
                        "metric": "custom",
                        "value_type": "boolean",
                        "expected": True,
                    }
                ],
            ),
            plan_for(
                "pass",
                predictions=[
                    {"asset_id": "out", "metric": "custom", "expected": float("inf")}
                ],
            ),
        ]
        for plan in invalid:
            with self.subTest(plan=plan), self.assertRaises(ValueError):
                validate_measurement_program(plan)

    def test_no_prediction_values_or_secret_environment_reach_worker(self):
        source = """import os
def measure(captures):
    assert 'DEEPSEEK_API_KEY' not in os.environ
    return {'out': {'custom': int('expected' in captures['out'])}}
"""
        plan = plan_for(
            source,
            predictions=[{"asset_id": "out", "metric": "custom", "expected": 100}],
        )
        old = os.environ.get("DEEPSEEK_API_KEY")
        os.environ["DEEPSEEK_API_KEY"] = "fake-only-for-test"
        try:
            values, evidence = measure_program(plan, self.captures, self.root)
        finally:
            if old is None:
                os.environ.pop("DEEPSEEK_API_KEY", None)
            else:
                os.environ["DEEPSEEK_API_KEY"] = old
        self.assertEqual(0, values["out"]["custom"])
        self.assertEqual("passed", evidence["status"])
        self.captures["out"]["metadata"]["expected"] = 3
        with self.assertRaisesRegex(ValueError, "without predictions"):
            measure_program(plan, self.captures, self.root)


if __name__ == "__main__":
    unittest.main()
