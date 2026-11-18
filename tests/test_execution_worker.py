import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from pydantic import ValidationError

from gnu_radio_web.models import FinalExecute, HardwarePreflight, PlannerRunRequest


class ExecutionWorkerTests(unittest.TestCase):
    def run_worker(self, gui=False, close=False, completion="window_close"):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        source = root / "graph.py"
        source.write_text(f"""
import threading
from pathlib import Path
{"from PyQt5 import Qt" if gui else ""}
class task_1234567890abcdef({"Qt.QWidget" if gui else "object"}):
    def __init__(self):
        super().__init__()
        self.done = threading.Event()
        {"Qt.QTimer.singleShot(500, self.close)" if close else ""}
    def start(self):
        {"pass" if close else "self.done.set()"}
    def wait(self):
        self.done.wait()
        Path({str(root / "eof")!r}).touch()
    def stop(self):
        self.done.set()
""")
        request = {
            "python_path": str(source),
            "python_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
            "task_id": "task-1234567890abcdef",
            "output": str(root),
            "gui": gui,
            "completion_policy": completion,
            "inputs": [],
            "devices": [],
        }
        path = root / "request.json"
        path.write_text(json.dumps(request))
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "gnu_radio_execution.worker",
                "--request",
                str(path),
            ],
            cwd=root,
            env={
                **os.environ,
                "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
                "QT_QPA_PLATFORM": "offscreen",
            },
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        def cleanup():
            if process.poll() is None:
                process.kill()
                process.wait()

        self.addCleanup(cleanup)
        return root, process

    def test_offline_eof_exits_and_records_clean_lifecycle(self):
        root, process = self.run_worker()
        self.assertEqual(0, process.wait(timeout=5))
        lifecycle = json.loads((root / "lifecycle.json").read_text())
        self.assertTrue(lifecycle["wait_completed"])
        self.assertTrue(lifecycle["stop_called"])

    def test_qt_eof_keeps_window_until_operator_stop_without_screenshot(self):
        root, process = self.run_worker(gui=True)
        deadline = time.monotonic() + 5
        while not (root / "eof").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue((root / "eof").exists())
        self.assertIsNone(process.poll(), "EOF must not close the Qt window")
        process.terminate()
        self.assertEqual(0, process.wait(timeout=5))
        lifecycle = json.loads((root / "lifecycle.json").read_text())
        self.assertTrue(lifecycle["window_opened"])
        self.assertTrue(lifecycle["stop_called"] and lifecycle["wait_completed"])
        self.assertFalse(list(root.glob("*.png")))

    def test_qt_finite_eof_closes_window_and_finishes_without_operator_stop(self):
        root, process = self.run_worker(gui=True, completion="eof")
        self.assertEqual(0, process.wait(timeout=5))
        lifecycle = json.loads((root / "lifecycle.json").read_text())
        self.assertTrue(lifecycle["window_opened"])
        self.assertTrue(lifecycle["wait_completed"] and lifecycle["stop_called"])

    def test_window_close_stops_continuous_graph_without_screenshot(self):
        root, process = self.run_worker(gui=True, close=True)
        self.assertEqual(0, process.wait(timeout=5))
        lifecycle = json.loads((root / "lifecycle.json").read_text())
        self.assertTrue(lifecycle["started"] and lifecycle["wait_completed"])
        self.assertTrue(lifecycle["stop_called"])
        self.assertFalse(list(root.glob("*.png")))

    def test_run_duration_is_optional_and_accepts_only_finite_positive_seconds(self):
        identities = {"base_ir_id": "ir", "experiment_id": "exp", "review_id": "review"}
        for model, args in (
            (FinalExecute, identities),
            (HardwarePreflight, identities),
            (PlannerRunRequest, {"action": "preflight", "session_id": "session"}),
        ):
            self.assertIsNone(model(**args).duration_seconds)
            self.assertEqual(2.5, model(**args, duration_seconds=2.5).duration_seconds)
            for bad in (0, -1, True, "10", float("inf"), float("nan")):
                with (
                    self.subTest(model=model.__name__, duration=bad),
                    self.assertRaises(ValidationError),
                ):
                    model(**args, duration_seconds=bad)
            for field in ("timeout_seconds", "gui_duration_seconds"):
                with (
                    self.subTest(model=model.__name__, field=field),
                    self.assertRaises(ValidationError),
                ):
                    model(**args, **{field: 10})
