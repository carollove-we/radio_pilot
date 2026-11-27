from .current_workflow import submit_current
import copy
import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from gnu_radio_dsp_experiment import DspExperimentWorkflow
from gnu_radio_artifacts import content_id as _id
from gnu_radio_flowgraph_ir import FlowgraphIrRecorder
from gnu_radio_execution.records import RunRecord
from gnu_radio_web.activity import ActivityEvidence, message_activity
from gnu_radio_web.artifacts import Artifacts

from .test_dsp_experiment import _ready_original, _document, _review, _review_after_read
from .test_flowgraph_ir import BLOCK_INDEX, ENVIRONMENT, flowgraph_document
from .test_simulation import _fixture

WHEN = "2020-01-02T03:04:05.123456+00:00"
TASK = "task-1234567890abcdef"


class ActivityEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.state = self.root / TASK
        self.state.mkdir()
        (self.state / "task-spec.json").write_text(
            json.dumps({"source_session_id": "activity-test"})
        )
        self.artifacts = Artifacts(SimpleNamespace(runs=self.root))
        self.evidence = ActivityEvidence(self.artifacts)

    def write(self, name, value):
        path = self.state / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def ir(self):
        return FlowgraphIrRecorder(clock=lambda: datetime.fromisoformat(WHEN)).record(
            flowgraph_document(), BLOCK_INDEX, ENVIRONMENT
        )

    def hardware_report(self, *, kind="runtime", when=WHEN, task=TASK):
        report = {
            "schema_version": f"hardware-{kind}/v1",
            "task_id": task,
            "recorded_at": when,
            "binding": {},
            "files": {},
        }
        if kind == "preflight":
            report.update(
                preflight_id="preflight-1234567890abcdef", checks=[], passed=False
            )
        else:
            report.update(
                run_id="hardware-run-1234567890abcdef",
                runtime={},
                outputs=[],
                outcome="executed",
            )
        report["report_id"] = _id("hardware-" + kind, report)
        return report

    def test_restart_duplicates_and_mtime_do_not_change_source_time(self):
        ir = self.ir()
        self.write("flowgraph-ir.json", ir)
        history = self.write(f"flowgraphs/{ir['artifact']['ir_id']}.json", ir)
        expected = [(f"artifact:{ir['artifact']['ir_id']}", WHEN)]
        self.assertEqual(expected, self.evidence.collect(TASK))
        signature = self.evidence.signature(TASK)
        os.utime(
            history,
            ns=(history.stat().st_atime_ns, history.stat().st_mtime_ns + 1000000),
        )
        self.assertNotEqual(signature, self.evidence.signature(TASK))
        self.assertEqual(expected, ActivityEvidence(self.artifacts).collect(TASK))

    def test_pointer_cannot_redefine_original_time(self):
        original = self.ir()
        self.write(f"flowgraphs/{original['artifact']['ir_id']}.json", original)
        pointer = copy.deepcopy(original)
        pointer["artifact"]["recorded_at"] = "2021-01-01T00:00:00Z"
        self.write("flowgraph-ir.json", pointer)
        self.assertEqual(
            [(f"artifact:{original['artifact']['ir_id']}", WHEN)],
            self.evidence.collect(TASK),
        )

    def test_dated_graph_journal_recovers_edit_even_when_ir_is_reused(self):
        ir = self.ir()
        ir_id = ir["artifact"]["ir_id"]
        self.write(f"flowgraphs/{ir_id}.json", ir)
        journal = {
            "schema_version": "graph-operations/v1",
            "parent_ir_id": ir_id,
            "ir_id": ir_id,
            "recorded_at": "2021-01-01T00:00:00Z",
            "operations": [
                {
                    "op": "set_variable",
                    "variable_id": "gain",
                    "value_type": "number",
                    "value": 2,
                }
            ],
        }
        name = f"graph-operations/3-{ir_id}.json"
        self.write(name, journal)
        records = dict(self.evidence.collect(TASK))
        self.assertEqual(
            "2021-01-01T00:00:00.000000+00:00", records[f"graph-operation:{name}"]
        )

    def test_new_offline_report_is_detected_without_binary_or_log_reads(self):
        before = self.evidence.signature(TASK)
        self.write(
            "dsp-experiments/dsp-experiment-1234567890abcdef/delivery.json",
            {"recorded_at": WHEN},
        )
        (self.state / "large.cf32").write_bytes(b"test samples")
        (self.state / "runtime.log").write_text("not activity")
        self.assertEqual(before, self.evidence.signature(TASK))
        report = self.hardware_report()
        record = RunRecord(self.state)
        record.directory.mkdir()
        (record.directory / "report.json").write_text(
            json.dumps({**report, "mode": "hardware"})
        )
        report["mode"] = "hardware"
        report["report_id"] = _id(
            "hardware-runtime", {k: v for k, v in report.items() if k != "report_id"}
        )
        (record.directory / "report.json").write_text(json.dumps(report))
        self.assertNotEqual(before, self.evidence.signature(TASK))
        with patch.object(self.artifacts, "read", wraps=self.artifacts.read) as reads:
            self.assertEqual(
                [(f"artifact:{report['report_id']}", WHEN)], self.evidence.collect(TASK)
            )
        self.assertTrue(
            all(
                str(call.args[1]).endswith("report.json")
                for call in reads.call_args_list
            )
        )

    def test_malformed_future_and_naive_times_are_not_activity(self):
        for time in ("not a date", "2020-01-02T00:00:00", "2999-01-01T00:00:00Z", None):
            with self.subTest(time=time):
                report = self.hardware_report(when=time)
                self.write("hardware-runtime.json", report)
                self.assertEqual([], self.evidence.collect(TASK))

    def test_schema_content_and_path_identity_mismatches_are_rejected(self):
        cases = []
        ir = self.ir()
        wrong_hash = copy.deepcopy(ir)
        wrong_hash["intent"] = "changed after recording"
        cases.append(wrong_hash)
        wrong_schema = copy.deepcopy(ir)
        wrong_schema["schema_version"] = "flowgraph-ir/v9"
        cases.append(wrong_schema)
        missing_contract = copy.deepcopy(ir)
        missing_contract.pop("connections")
        cases.append(missing_contract)
        for value in cases:
            with self.subTest(value=value):
                self.write("flowgraph-ir.json", value)
                self.assertEqual([], self.evidence.collect(TASK))
        (self.state / "flowgraph-ir.json").unlink()
        self.write("flowgraphs/flowgraph-ir-0000000000000000.json", ir)
        self.assertEqual([], self.evidence.collect(TASK))

    def test_cross_task_reports_and_symlinks_are_rejected(self):
        self.write(
            "hardware-runtime.json", self.hardware_report(task="task-0000000000000000")
        )
        self.assertEqual([], self.evidence.collect(TASK))
        (self.state / "hardware-runtime.json").unlink()
        outside = self.root / "external.json"
        outside.write_text(json.dumps(self.hardware_report()))
        (self.state / "hardware-runtime.json").symlink_to(outside)
        self.assertEqual((), self.evidence.signature(TASK))
        self.assertEqual([], self.evidence.collect(TASK))
        (self.state / "hardware-runtime.json").unlink()
        external_dir = self.root / "external"
        external_dir.mkdir()
        (external_dir / "report.json").write_text(json.dumps(self.hardware_report()))
        (self.state / "hardware-runs").mkdir()
        (self.state / "hardware-runs/hardware-run-1234567890abcdef").symlink_to(
            external_dir, target_is_directory=True
        )
        self.assertEqual([], self.evidence.collect(TASK))

    def test_bad_json_and_oversized_artifacts_do_not_break_collection(self):
        self.write("flowgraph-ir.json", self.ir())
        (self.state / "hardware-runtime.json").write_text("{")
        (self.state / "dsp-review.json").write_text(" " * 2000001)
        self.assertEqual(1, len(self.evidence.collect(TASK)))

    def test_task_spec_active_pointer_delivery_and_unrecognized_json_are_excluded(self):
        for name in (
            "task-spec.json",
            "active-ir.json",
            "environment.json",
            "notes.json",
            "generated/a/report.json",
        ):
            self.write(name, {"recorded_at": WHEN})
        self.assertEqual((), self.evidence.signature(TASK))
        self.assertEqual([], self.evidence.collect(TASK))

    def test_current_experiment_has_no_duplicate_history_copy(self):
        runner, grc = _fixture(self.root / "workflow")
        grc.unlink()
        workflow = DspExperimentWorkflow(
            runner.state_dir, runner.task_id, runner.block_index, runner.environment
        )
        with (
            patch("gnu_radio_dsp_experiment.workflow._now", return_value=WHEN),
            patch("gnu_radio_dsp_experiment.complete.utc_now", return_value=WHEN),
        ):
            _ready_original(workflow)
            document = _document(workflow)
            receipt = submit_current(workflow, document)
            _review_after_read(workflow, _review(document, receipt["experiment_id"]))
        artifacts = Artifacts(SimpleNamespace(runs=runner.state_dir.parent))
        evidence = ActivityEvidence(artifacts)
        records = dict(evidence.collect(runner.task_id))
        self.assertIn("artifact:" + receipt["experiment_id"], records)
        self.assertEqual(WHEN, records["artifact:" + receipt["experiment_id"]])
        self.assertEqual(
            5, len(records)
        )  # IR, original review, clearance, experiment, experiment review.
        for pointer in (
            "flowgraph-ir.json",
            "active-ir.json",
            "dsp-experiment.json",
            "dsp-experiment-review.json",
        ):
            (runner.state_dir / pointer).unlink()
        records.pop("artifact:" + receipt["experiment_id"])
        self.assertEqual(records, dict(evidence.collect(runner.task_id)))

    def test_approval_uses_approved_at_and_later_failed_preflight_counts(self):
        approval = {
            "schema_version": "hardware-approval/v1",
            "task_id": TASK,
            "approval_id": "approval-1234567890abcdef",
            "preflight_id": "preflight-1234567890abcdef",
            "confirmed": True,
            "approved_at": WHEN,
            "expires_at": 1600000000,
        }
        approval["report_id"] = _id("hardware-approval", approval)
        self.write("hardware-approval.json", approval)
        failed = self.hardware_report(
            kind="preflight", when="2020-01-02T06:05:00+03:00"
        )
        self.write("hardware-preflight.json", failed)
        records = dict(self.evidence.collect(TASK))
        self.assertEqual(WHEN, records["artifact:" + approval["report_id"]])
        self.assertEqual(
            "2020-01-02T03:05:00.000000+00:00",
            records["artifact:" + failed["report_id"]],
        )


class MessageActivityTests(unittest.TestCase):
    def test_host_message_creation_and_completion_have_separate_stable_keys(self):
        info = {
            "id": "msg-test",
            "role": "assistant",
            "sessionID": "ses-child",
            "time": {"created": 1577934245123, "completed": 1577934246123},
        }
        records = message_activity(info)
        self.assertEqual(
            [
                ("message:msg-test:created", "2020-01-02T03:04:05.123000+00:00"),
                ("message:msg-test:completed", "2020-01-02T03:04:06.123000+00:00"),
            ],
            records,
        )
        self.assertEqual(records, message_activity(copy.deepcopy(info)))

    def test_bad_or_missing_message_times_and_tool_times_are_ignored(self):
        for time in (
            {},
            {"created": True},
            {"created": "1577934245123"},
            {"created": float("inf")},
            {"created": -1},
            {"completed": 999999999999999},
        ):
            with self.subTest(time=time):
                self.assertEqual(
                    [],
                    message_activity({"id": "msg-test", "role": "user", "time": time}),
                )
        self.assertEqual(
            [],
            message_activity(
                {
                    "id": "part-test",
                    "type": "tool",
                    "state": {"time": {"end": 1577934245123}},
                }
            ),
        )
        self.assertEqual(
            [], message_activity({"role": "user", "time": {"created": 1577934245123}})
        )
        self.assertEqual([], message_activity(None))


if __name__ == "__main__":
    unittest.main()
