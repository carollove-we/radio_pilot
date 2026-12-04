
import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from gnu_radio_dsp_experiment import DspExperimentWorkflow
from gnu_radio_execution import FinalFlowgraphExecutor
from gnu_radio_execution.executor import execution_outcome, host_process
from tests.test_dsp_experiment import (
    _document,
    _ready_original,
    _review,
    _review_after_read,
)
from tests.test_simulation import _fixture, _installed_grc

from .current_workflow import submit_current


class HostProcessTests(unittest.TestCase):
    def test_timed_flowgraph_starts_clock_after_construction_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "graph.py"
            source.write_text("""
import threading
import time

class task_1234567890abcdef:
    def __init__(self):
        time.sleep(0.4)
        self.done = threading.Event()
    def start(self):
        pass
    def wait(self):
        self.done.wait()
    def stop(self):
        self.done.set()
""")
            request = root / "request.json"
            request.write_text(json.dumps({
                "python_path": str(source),
                "python_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                "task_id": "task-1234567890abcdef", "gui": False,
                "output": str(root), "inputs": [], "duration_seconds": 0.2,
            }))
            result = host_process(
                [sys.executable, "-m", "gnu_radio_execution.worker", "--request", str(request)],
                root, 6, threading.Event(), duration_seconds=0.2,
            )
            lifecycle = json.loads((root / "lifecycle.json").read_text())
            self.assertEqual("duration_reached", execution_outcome(result, lifecycle), result)
            self.assertGreaterEqual(result["elapsed_seconds"], 0.6)
            self.assertTrue(lifecycle["stop_called"] and lifecycle["wait_completed"])
            self.assertEqual(
                "runtime_failed",
                execution_outcome(result, {**lifecycle, "error": "cleanup failed"}),
            )

    def test_timeout_kills_the_process_and_records_logs(self):
        with tempfile.TemporaryDirectory() as directory:
            result = host_process(
                [
                    sys.executable,
                    "-c",
                    "import time;print('started',flush=True);time.sleep(30)",
                ],
                Path(directory),
                0.3,
                threading.Event(),
            )
            self.assertTrue(result["timed_out"])
            self.assertNotEqual(0, result["exit_code"])
            self.assertIn("started", Path(result["stdout_log"]).read_text())

    def test_separate_startup_and_input_deadlines_publish_the_active_phase(self):
        cases = [
            ("input_validation", "running", "pending", "pending", "input_validation"),
            ("device_readback", "passed", "passed", "running", "startup"),
        ]
        for phase, inputs, construction, readback, deadline in cases:
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                startup = {
                    "phase": phase,
                    "input_validation": inputs,
                    "graph_construction": construction,
                    "device_readback": readback,
                }
                if inputs == "passed":
                    startup["inputs_verified_monotonic"] = time.monotonic()
                (root / "lifecycle.json").write_text(json.dumps({
                    "started": False, "startup": startup
                }))
                result = host_process(
                    [sys.executable, "-c", "import time;time.sleep(30)"],
                    root,
                    None,
                    threading.Event(),
                    startup_timeout=0.5,
                    input_timeout=0.8,
                    has_devices=True,
                )
                self.assertTrue(result["timed_out"])
                self.assertFalse(result["duration_reached"])
                self.assertEqual({
                    "phase": phase,
                    "deadline": deadline,
                    "limit_seconds": 0.8 if deadline == "input_validation" else 0.5,
                    "input_validation": inputs,
                    "graph_construction": construction,
                    "device_readback": readback,
                }, result["startup_timeout"])

    def test_stop_interrupts_execution_without_waiting_for_timeout(self):
        with tempfile.TemporaryDirectory() as directory:
            stop = threading.Event()
            timer = threading.Timer(0.3, stop.set)
            timer.start()
            try:
                result = host_process(
                    [sys.executable, "-c", "import time;time.sleep(30)"],
                    Path(directory),
                    None,
                    stop,
                )
            finally:
                timer.cancel()
            self.assertTrue(result["stopped"])
            self.assertFalse(result["timed_out"])
            self.assertLess(result["elapsed_seconds"], 3)


@unittest.skipUnless(_installed_grc(), "requires installed GNU Radio GRC")
class FinalExecutionTests(unittest.TestCase):
    def test_gates_real_final_graph_execution_and_rejects_tampered_python_or_logs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runner, _ = _fixture(root, str(root / "final.wav"))
            workflow = DspExperimentWorkflow(
                runner.state_dir, runner.task_id, runner.block_index, runner.environment
            )
            _ready_original(workflow)
            plan = _document(workflow)
            receipt = submit_current(workflow, plan)
            executor = FinalFlowgraphExecutor(
                runner.state_dir,
                runner.task_id,
                runner.block_index,
                runner.environment,
                expected_epoch=2, expected_ir_id=plan["flowgraph_ir_id"],
                expected_experiment_id=receipt["experiment_id"],
                expected_review_id="dsp-experiment-review-" + "0" * 16,
            )
            with self.assertRaises(ValueError):
                executor.prepare()
            review = _review_after_read(
                workflow, _review(plan, receipt["experiment_id"])
            )
            executor.workflow.expected_review_id = review["review_id"]
            workflow.generate()
            compiled = workflow.compile()
            simulation = workflow.run()
            self.assertEqual("passed", simulation["outcome"])
            delivery = workflow.finalize()
            with self.assertRaises(OSError):
                executor.prepare()
            workflow.report(
                {
                    "schema_version": "dsp-analysis/v1",
                    "flowgraph_ir_id": plan["flowgraph_ir_id"],
                    "experiment_id": receipt["experiment_id"],
                    "experiment_review_id": review["review_id"],
                    "dsp_compile_report_id": compiled["report_id"],
                    "simulation_report_id": simulation["report_id"],
                    "original_compile_report_id": delivery["compile_report_id"],
                    "route": "release",
                    "stage": "delivery",
                    "summary": "Exact fixture predictions passed and original graph compiled",
                    "evidence": ["Frozen 1 kHz metric passed"],
                    "self_check": ["Verbatim magnitude core"],
                    "remaining_uncertainty": [],
                }
            )
            stored = workflow.analysis_get()["document"]
            self.assertEqual(
                simulation["prediction_checks"], stored["prediction_results"]
            )
            invalid = dict(stored, prediction_results=[{"observed": "invented"}])
            with self.assertRaisesRegex(ValueError, "prediction_results"):
                workflow.report(invalid)
            result = executor.run()
            self.assertEqual("executed", result["outcome"])
            self.assertEqual(9600, result["outputs"][0]["metrics"]["frames"])
            self.assertEqual(
                1000, result["outputs"][0]["metrics"]["dominant_frequency_hz"]
            )
            self.assertEqual(result, FinalFlowgraphExecutor.read(runner.state_dir))
            self.assertEqual(
                result,
                FinalFlowgraphExecutor.read(Path(os.path.relpath(runner.state_dir))),
            )
            python = Path(delivery["python_path"])
            python.write_text(python.read_text() + "\n# tampered\n")
            with self.assertRaisesRegex(ValueError, "modified"):
                executor.prepare()
            Path(result["runtime"]["stdout_log"]).write_text("modified log")
            with self.assertRaisesRegex(ValueError, "log was modified"):
                FinalFlowgraphExecutor.read(runner.state_dir)
