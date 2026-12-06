"""State-transition regressions: current pointers never reuse superseded decisions."""

import copy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from gnu_radio_artifacts import read_object
from gnu_radio_artifacts.attempts import (
    attempt_directory,
    clear_report,
    new_attempt,
    publish_attempt,
)
from gnu_radio_artifacts.storage import write_pointer
from gnu_radio_compile import GrcCompiler
from gnu_radio_dsp_experiment.runtime import ExperimentRunner
from gnu_radio_flowgraph_ir.current import task_binding, task_state_lock
from gnu_radio_review.planner_stage import stage_context
from gnu_radio_review.stages import release_ready
from gnu_radio_web.artifacts import Artifacts
from gnu_radio_web.graph import GraphService
from gnu_radio_web.models import GraphOperations
from gnu_radio_web.tasks import Tasks

from . import test_dsp_experiment as fixtures
from .current_workflow import submit_current
from .test_simulation import _installed_grc

FAILED = {
    "exit_code": 1,
    "timed_out": False,
    "stdout": "",
    "stderr": "temporary failure",
    "log_truncated": False,
}


@unittest.skipUnless(_installed_grc(), "requires installed GNU Radio GRC")
class WorkflowTransitionsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.workflow, self.document = fixtures.DspExperimentTests()._workflow(
            Path(self.tmp.name)
        )
        self.receipt = submit_current(self.workflow, self.document)
        fixtures._review_after_read(
            self.workflow,
            fixtures._review(self.document, self.receipt["experiment_id"]),
        )
        self.base = self.workflow.experiment_directory(self.workflow.experiment())

    def analysis(
        self,
        *,
        route="blocked",
        stage="dsp_compile",
        compiled=None,
        simulation=None,
        original=None,
    ):
        return self.workflow.report(
            {
                "schema_version": "dsp-analysis/v1",
                "blockage": {"reason_code": "execution_environment", "reason": "Temporary failure", "conditions": [{"kind": "executable", "value": "/usr/bin/python3"}]},
                "flowgraph_ir_id": self.document["flowgraph_ir_id"],
                "experiment_id": self.receipt["experiment_id"],
                "experiment_review_id": self.workflow.experiment_review_artifact()[
                    "review_id"
                ],
                "dsp_compile_report_id": compiled,
                "simulation_report_id": simulation,
                "original_compile_report_id": original,
                "route": route,
                "stage": stage,
                "summary": "Verified evidence",
                "evidence": ["current report"],
                "self_check": ["checked frozen predictions"],
                "remaining_uncertainty": [],
            }
        )

    def test_rejected_design_and_blocked_analysis_do_not_follow_new_experiment(self):
        self.workflow.review(
            fixtures._review(
                self.document, self.receipt["experiment_id"], "revise_analyst"
            )
        )
        self.assertEqual(
            "experiment_design", stage_context(self.workflow.state_dir)["phase"]
        )
        revised = copy.deepcopy(self.document)
        revised["simulation_plan"]["cases"][0]["predictions"][0]["maximum"] += 1
        second = submit_current(self.workflow, revised)
        self.assertEqual(
            "experiment_review", stage_context(self.workflow.state_dir)["phase"]
        )
        fixtures._review_after_read(
            self.workflow, fixtures._review(revised, second["experiment_id"])
        )
        self.receipt = second
        prior = self.analysis()
        self.assertEqual("blocked", stage_context(self.workflow.state_dir)["phase"])
        revised["simulation_plan"]["cases"][0]["predictions"][0]["maximum"] += 1
        third = submit_current(self.workflow, revised)
        self.assertFalse((self.workflow.state_dir / "dsp-analysis.json").exists())
        self.assertFalse(Path(prior["artifact_path"]).exists())
        fixtures._review_after_read(
            self.workflow, fixtures._review(revised, third["experiment_id"])
        )
        self.assertEqual(
            "experiment_execution", stage_context(self.workflow.state_dir)["phase"]
        )

    def test_compile_retry_preserves_failed_attempt_and_clears_blocked_analysis(self):
        self.workflow.generate()
        with patch.object(GrcCompiler, "command", return_value=FAILED) as command:
            first = self.workflow.compile()
            path = attempt_directory(self.base / "compilation", first) / "report.json"
            before = path.read_bytes()
            self.assertEqual(first, self.workflow.compile_get())
            with self.assertRaisesRegex(ValueError, "recorded failure"):
                self.workflow.compile()
            self.assertEqual(1, command.call_count)
        blocked = self.analysis(compiled=first["report_id"])
        from gnu_radio_review.workflow_control import resume
        resume(
            self.workflow.state_dir,
            blocked["analysis_id"],
            expected_epoch=task_binding(self.workflow.state_dir)["epoch"],
            index=self.workflow.block_index,
            environment=self.workflow.environment,
        )
        with patch.object(
            GrcCompiler, "command", side_effect=fixtures._compiled_command
        ) as command:
            second = self.workflow.compile(retry=True)
            self.assertEqual("compiled", second["outcome"])
            self.assertEqual(second, self.workflow.compile(retry=True))
            self.assertEqual(1, command.call_count)
        self.assertNotEqual(first["attempt_id"], second["attempt_id"])
        self.assertEqual(before, path.read_bytes())
        self.assertFalse((self.workflow.state_dir / "dsp-analysis.json").exists())
        self.assertEqual(
            "experiment_execution", stage_context(self.workflow.state_dir)["phase"]
        )

    def test_runtime_retry_and_review_change_preserve_attempts(self):
        self.workflow.generate()
        with patch.object(
            GrcCompiler, "command", side_effect=fixtures._compiled_command
        ):
            self.workflow.compile()
        with patch.object(ExperimentRunner, "command", return_value=FAILED) as command:
            first = self.workflow.run()
            self.assertEqual(first, self.workflow.run_get())
            self.assertEqual(1, command.call_count)
        old = attempt_directory(self.base / "simulation", first) / "report.json"
        before = old.read_bytes()
        self.recover(stage="dsp_runtime", compiled=self.workflow.compile_get()["report_id"],
                     simulation=first["report_id"])
        with patch.object(
            ExperimentRunner, "command", side_effect=fixtures._runtime_command
        ) as command:
            second = self.workflow.run(retry=True)
            self.assertEqual("passed", second["outcome"])
            self.assertEqual(second, self.workflow.run(retry=True))
            self.assertEqual(1, command.call_count)
        review = fixtures._review(self.document, self.receipt["experiment_id"])
        review["summary"] = "Rechecked the complete method"
        fixtures._review_after_read(self.workflow, review)
        self.assertFalse((self.base / "compilation/report.json").exists())
        self.assertFalse((self.base / "simulation/report.json").exists())
        self.assertEqual(before, old.read_bytes())
        with patch.object(
            GrcCompiler, "command", side_effect=fixtures._compiled_command
        ):
            self.assertEqual("compiled", self.workflow.compile()["outcome"])

    def test_execute_stops_at_failure_and_retries_original_without_rerunning_dsp(self):
        with (
            patch.object(GrcCompiler, "command", return_value=FAILED),
            patch.object(ExperimentRunner, "command") as runtime,
        ):
            failed = self.workflow.execute()
            self.assertEqual("dsp_compile", failed["stage"])
            runtime.assert_not_called()
        self.recover(compiled=self.workflow.compile_get()["report_id"])
        # DSP succeeds, but the original graph's compiler fails transiently.
        with (
            patch.object(
                GrcCompiler,
                "command",
                side_effect=lambda *a: (
                    fixtures._compiled_command(*a)
                    if "dsp-experiments" in a[1].parts
                    else FAILED
                ),
            ),
            patch.object(
                ExperimentRunner, "command", side_effect=fixtures._runtime_command
            ),
        ):
            failed = self.workflow.execute(retry=True)
        self.assertEqual("original_compile", failed["stage"])
        compiler = GrcCompiler(
            self.workflow.state_dir,
            self.workflow.task_id,
            self.workflow.block_index,
            self.workflow.environment,
        )
        first = compiler.get()
        before = Path(first["stage"]["log"]).read_bytes()
        self.recover(stage="original_compile", compiled=self.workflow.compile_get()["report_id"],
                     simulation=self.workflow.run_get()["report_id"], original=first["report_id"])
        with (
            patch.object(
                GrcCompiler, "command", side_effect=fixtures._compiled_command
            ) as command,
            patch.object(ExperimentRunner, "command") as runtime,
        ):
            result = self.workflow.execute(retry=True)
            self.assertEqual("awaiting_analysis", result["route"])
            self.assertEqual(1, command.call_count)
            runtime.assert_not_called()
        self.assertEqual(before, Path(first["stage"]["log"]).read_bytes())
        self.assertFalse((self.workflow.state_dir / "dsp-analysis.json").exists())
        self.assertEqual(
            "experiment_execution", stage_context(self.workflow.state_dir)["phase"]
        )

    def recover(self, **reports):
        from gnu_radio_review.workflow_control import resume
        recorded = self.analysis(**reports)
        return resume(self.workflow.state_dir, recorded["analysis_id"],
                      expected_epoch=task_binding(self.workflow.state_dir)["epoch"],
                      index=self.workflow.block_index, environment=self.workflow.environment)

    def tasks(self):
        settings = SimpleNamespace(
            runs=self.workflow.state_dir.parent,
            index=self.workflow.block_index,
            environment=self.workflow.environment,
        )
        repository = SimpleNamespace(
            get=lambda _: {"task_id": self.workflow.task_id}, layout=lambda *_: None,
            view=lambda _: None, save_view=lambda *_: None,
            copy_layout=lambda *_: None,
            activity=lambda *_: None,
        )
        bridge = SimpleNamespace(statuses={}, errors={}, active_tools={})
        artifacts = Artifacts(settings)
        return Tasks(
            settings,
            repository,
            artifacts,
            GraphService(artifacts, repository),
            bridge,
            SimpleNamespace(publish=lambda *_: None),
        )

    def test_web_waits_for_release_and_snapshot_does_not_wait_for_task_lock(self):
        with (
            patch.object(
                GrcCompiler, "command", side_effect=fixtures._compiled_command
            ),
            patch.object(
                ExperimentRunner, "command", side_effect=fixtures._runtime_command
            ),
        ):
            self.workflow.execute()
        tasks = self.tasks()
        snapshot = tasks.snapshot(self.workflow.task_id)
        self.assertIsNone(snapshot["integrity_error"])
        self.assertNotEqual("completed", snapshot["status"])
        self.assertEqual("pending", snapshot["stages"]["delivery"]["status"])
        self.analysis(
            route="release",
            stage="delivery",
            compiled=self.workflow.compile_get()["report_id"],
            simulation=self.workflow.run_get()["report_id"],
            original=read_object(self.base / "delivery.json")["compile_report_id"],
        )
        self.assertEqual("completed", tasks.snapshot(self.workflow.task_id)["status"])
        # A separate nonblocking flock descriptor must immediately take the busy branch.
        with task_state_lock(self.workflow.state_dir):
            with patch.object(
                tasks, "_snapshot_locked", side_effect=AssertionError("waited")
            ):
                task_id = self.workflow.task_id
                tasks.bridge.statuses[task_id] = "running"
                busy = tasks.snapshot(task_id)
                self.assertTrue(busy["snapshot_stale"])
                self.assertEqual("running", busy["status"])
                self.assertTrue(busy["agent_running"])
                self.assertFalse(busy["runtime_running"])

                tasks.bridge.statuses[task_id] = "idle"
                tasks.runtime_running.add(task_id)
                executing = tasks.snapshot(task_id)
                self.assertTrue(executing["snapshot_stale"])
                self.assertFalse(executing["agent_running"])
                self.assertTrue(executing["runtime_running"])
                tasks.runtime_running.remove(task_id)
            tasks.snapshots.clear()
            cached = tasks.snapshot(self.workflow.task_id)
            self.assertTrue(cached["snapshot_stale"])
            self.assertEqual(snapshot["active_ir"], cached["active_ir"])
            tasks.presentation.memory.clear()
            cold = tasks.snapshot(self.workflow.task_id)
            self.assertTrue(cold["snapshot_stale"])
            self.assertIsNone(cold["active_ir"])
        self.assertFalse(tasks.snapshot(self.workflow.task_id)["snapshot_stale"])

    def test_ir_edit_invalidates_only_stages_that_have_results(self):
        tasks = self.tasks()
        before = tasks.snapshot(self.workflow.task_id)
        self.assertEqual("approved", before["stages"]["experiment_review"]["status"])
        tasks.graph.mutate(
            self.workflow.task_id,
            GraphOperations(
                base_ir_id=before["active_ir"]["flowgraph_ir_id"],
                expected_epoch=before["active_ir"]["epoch"],
                operations=[
                    {
                        "op": "set_variable",
                        "variable_id": "audio_rate",
                        "value_type": "integer",
                        "value": 96000,
                    }
                ],
            ),
        )
        after = tasks.snapshot(self.workflow.task_id)
        self.assertIsNone(after["integrity_error"])
        self.assertEqual("invalidated", after["stages"]["original_review"]["status"])
        for stage in ("experiment", "experiment_review"):
            self.assertEqual("retained", after["stages"][stage]["status"])
        for stage in ("simulation", "delivery"):
            self.assertEqual("pending", after["stages"][stage]["status"])

    def test_ir_edit_retains_evidence_and_invalidates_current_delivery(self):
        with (
            patch.object(
                GrcCompiler, "command", side_effect=fixtures._compiled_command
            ),
            patch.object(
                ExperimentRunner, "command", side_effect=fixtures._runtime_command
            ),
        ):
            self.workflow.execute()
        self.analysis(
            route="release",
            stage="delivery",
            compiled=self.workflow.compile_get()["report_id"],
            simulation=self.workflow.run_get()["report_id"],
            original=read_object(self.base / "delivery.json")["compile_report_id"],
        )
        tasks = self.tasks()
        before = tasks.snapshot(self.workflow.task_id)
        self.assertEqual("completed", before["status"])
        tasks.graph.mutate(
            self.workflow.task_id,
            GraphOperations(
                base_ir_id=before["active_ir"]["flowgraph_ir_id"],
                expected_epoch=before["active_ir"]["epoch"],
                operations=[
                    {
                        "op": "set_variable",
                        "variable_id": "audio_rate",
                        "value_type": "integer",
                        "value": 96000,
                    }
                ],
            ),
        )
        after = tasks.snapshot(self.workflow.task_id)
        self.assertIsNone(after["integrity_error"])
        self.assertIsNone(after["simulation"])
        self.assertIsNone(after["delivery"])
        for stage in ("original_review", "delivery"):
            self.assertEqual("invalidated", after["stages"][stage]["status"])
        for stage in ("experiment", "experiment_review", "simulation"):
            self.assertEqual("retained", after["stages"][stage]["status"])


class AttemptTests(unittest.TestCase):
    def test_report_without_attempt_identity_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            stage = Path(folder)
            with self.assertRaisesRegex(ValueError, "invalid execution attempt ID"):
                attempt_directory(stage, {"report_id": "obsolete"})
            identity, path = new_attempt(stage)
            report = {"attempt_id": identity, "report_id": "new"}
            write_pointer(path / "report.json", report)
            publish_attempt(stage, report)
            clear_report(stage)
            self.assertFalse((stage / "report.json").exists())
            self.assertEqual(report, read_object(path / "report.json"))

    def test_release_requires_matching_concrete_evidence(self):
        self.assertFalse(release_ready({"route": "release"}, {"route": "release"}))
