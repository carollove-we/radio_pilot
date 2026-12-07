import tempfile
import unittest
from pathlib import Path

from gnu_radio_artifacts import read_object
from gnu_radio_artifacts.attempts import ExecutionCancelled, attempt_workspace, new_attempt
from gnu_radio_review.reads import load_item


class AttemptDiagnosticsTests(unittest.TestCase):
    def test_failed_promotion_keeps_original_workspace_and_error_feedback(self):
        with tempfile.TemporaryDirectory() as folder:
            stage = Path(folder)
            _, destination = new_attempt(stage)
            # A nonempty destination makes rename fail without mocking the
            # atomic writes used for markers and evidence objects.
            destination.mkdir()
            (destination / "occupied").write_text("existing evidence")
            with self.assertRaisesRegex(ValueError, "validation failed") as raised:
                with attempt_workspace(
                    destination, prefix=".run-", state=stage
                ) as workspace:
                    (workspace / "runtime.log").write_text("preserve me")
                    raise ValueError("validation failed")
            detail = raised.exception.details
            self.assertEqual(str(workspace), detail["diagnostic_directory"])
            self.assertIn("workspace_promotion_error", detail)
            self.assertEqual("preserve me", (workspace / "runtime.log").read_text())

    def test_exception_is_persisted_before_agent_receives_it(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "task-1234567890abcdef"
            stage = state / "simulation"
            identity, destination = new_attempt(stage)
            with self.assertRaisesRegex(ValueError, "capture changed") as raised:
                with attempt_workspace(
                    destination, prefix=".run-", state=state
                ) as workspace:
                    (workspace / "runtime.log").write_text("actual runtime output\n")
                    (workspace / "measurement-stderr.log").write_text(
                        "measurement diagnostic\n"
                    )
                    raise ValueError("capture changed")
            detail = raised.exception.details
            marker = read_object(stage / "attempts" / f"{identity}.lifecycle.json")
            self.assertEqual("failed", marker["status"])
            self.assertFalse((stage / "report.json").exists())
            self.assertFalse(list(destination.parent.glob(".run-*")))
            for name in ("runtime.log", "measurement-stderr.log"):
                self.assertTrue((destination / name).is_file())
            diagnostic = load_item(state, detail["failure_artifact_id"])
            self.assertIn("ValueError: capture changed", diagnostic["traceback"])
            self.assertIn(
                "measurement diagnostic",
                diagnostic["log_excerpts"]["measurement-stderr.log"],
            )
            self.assertEqual(state.name, detail["read_with"]["task_id"])
            self.assertEqual(
                detail["failure_artifact_id"], marker["failure_artifact_id"]
            )

    def test_cancellation_keeps_partial_logs(self):
        with tempfile.TemporaryDirectory() as folder:
            stage = Path(folder)
            identity, destination = new_attempt(stage)
            with self.assertRaises(KeyboardInterrupt):
                with attempt_workspace(destination, prefix=".run-") as workspace:
                    (workspace / "runtime.log").write_text("partial output")
                    raise KeyboardInterrupt()
            marker = read_object(stage / "attempts" / f"{identity}.lifecycle.json")
            self.assertEqual("cancelled", marker["status"])
            self.assertEqual(
                "partial output", (destination / "runtime.log").read_text()
            )

    def test_execution_cancelled_records_exact_status_and_case_details(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "task-1234567890abcdef"
            stage = state / "simulation"
            for kind in ("cancelled", "interrupted"):
                identity, destination = new_attempt(stage)
                with self.assertRaises(ExecutionCancelled) as raised:
                    with attempt_workspace(
                        destination, prefix=".run-", state=state
                    ) as workspace:
                        case_dir = workspace / "cases" / "noise-only"
                        case_dir.mkdir(parents=True)
                        (case_dir / "runtime.log").write_text(f"{kind} case log\n")
                        raise ExecutionCancelled(
                            f"simulation {kind} during case noise-only",
                            failure_kind=kind,
                            details={
                                "failure_kind": kind,
                                "case_id": "noise-only",
                                "completed_case_ids": ["ideal"],
                                "remaining_case_ids": ["third"],
                            },
                        )
                self.assertNotIsInstance(raised.exception, OSError)
                detail = raised.exception.details
                self.assertEqual(kind, detail["failure_kind"])
                self.assertEqual("noise-only", detail["case_id"])
                self.assertEqual(["ideal"], detail["completed_case_ids"])
                self.assertEqual(["third"], detail["remaining_case_ids"])
                marker = read_object(stage / "attempts" / f"{identity}.lifecycle.json")
                self.assertEqual(kind, marker["status"])
                self.assertEqual("noise-only", marker["case_id"])
                self.assertEqual(["ideal"], marker["completed_case_ids"])
                self.assertEqual(["third"], marker["remaining_case_ids"])
                diagnostic = load_item(state, detail["failure_artifact_id"])
                self.assertEqual(kind, diagnostic["status"])
                self.assertEqual("noise-only", diagnostic["case_id"])
                self.assertIn(
                    f"{kind} case log",
                    diagnostic["log_excerpts"]["cases/noise-only/runtime.log"],
                )
