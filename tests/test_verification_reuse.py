from .fixture_specs import set_tone

"""Two reviews have different subjects; reuse never renews an old approval."""

import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from gnu_radio_artifacts import read_object
from gnu_radio_dsp_experiment.runtime import ExperimentRunner
from gnu_radio_dsp_experiment.verification import (
    RevalidationRequired,
    design_diff,
    execution_basis,
    subject,
)
from gnu_radio_execution import FinalFlowgraphExecutor
from gnu_radio_flowgraph_ir.cli import main as ir_main
from gnu_radio_flowgraph_ir.current import task_binding
from gnu_radio_review.cli import main as review_main
from gnu_radio_review.planner_stage import persisted_result, stage_context
from gnu_radio_review.reader import load_reader
from tests.review_evidence import cli_evidence_args, evidence_args
from tests.test_complete_experiment import complete_fixture
from tests.test_dsp_experiment import _review
from tests.test_review import review_document
from tests.test_simulation import _installed_grc

SCOPE = {
    "claims": ["Magnitude conversion and frame-preserving WAV output"],
    "assumptions": ["48 kHz complex input with the declared format"],
    "limitations": ["Synthetic inputs do not establish RF performance"],
}


@unittest.skipUnless(_installed_grc(), "requires installed GNU Radio")
class VerificationReuseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workflow, self.document = complete_fixture(Path(self.temp.name))
        self.document["verification_scope"] = copy.deepcopy(SCOPE)
        self.receipt = self.workflow.submit(self.document, expected_epoch=2)
        self.review(self.document, self.receipt)
        self.workflow.execute()
        self.workflow.report(
            {
                "schema_version": "dsp-analysis/v1",
                "route": "release",
                "stage": "delivery",
                "summary": "Declared magnitude and frame count verified",
                "evidence": [self.workflow.run_get()["report_id"]],
                "self_check": ["Measured captured data"],
                "remaining_uncertainty": ["Synthetic input coverage only"],
            }
        )
        self.source = self.workflow.run_get()

    def review(self, document, receipt):
        return self.workflow.review(
            _review(document, receipt["experiment_id"]),
            **evidence_args(self.workflow, "experiment"),
        )

    def edit(self, change=None, expected_epoch=2):
        raw = read_object(self.workflow.state_dir / "flowgraph-ir.json")
        raw.pop("artifact")
        if change:
            change(raw)
        else:
            raw["intent"] += " Clarified description; DSP unchanged."
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = ir_main(
                [
                    "--state-dir",
                    str(self.workflow.state_dir),
                    "--index",
                    str(self.workflow.block_index),
                    "--environment",
                    str(self.workflow.environment),
                    "--expected-epoch",
                    str(expected_epoch),
                    "--document",
                    json.dumps(raw),
                ]
            )
        self.assertEqual(0, result, err.getvalue())
        return read_object(self.workflow.state_dir / "flowgraph-ir.json")

    def original_review(self, decision, experiment_id=None):
        original = read_object(self.workflow.state_dir / "flowgraph-ir.json")
        draft = review_document(original["artifact"]["ir_id"])
        draft.update(
            verdict="plausible",
            contradictions=[],
            questions=[],
            provenance=original["provenance"],
            experiment_action={
                "decision": decision,
                "experiment_id": experiment_id or self.receipt["experiment_id"],
                "reason": "Current requirements and design were checked against the approved verification scope",
            },
        )
        args = cli_evidence_args(
            self.workflow.state_dir,
            self.workflow.block_index,
            self.workflow.environment,
        )
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = review_main(
                [
                    "submit",
                    "--state-dir",
                    str(self.workflow.state_dir),
                    "--index",
                    str(self.workflow.block_index),
                    "--environment",
                    str(self.workflow.environment),
                    "--document",
                    json.dumps(draft),
                    *args,
                ]
            )
        return result, out.getvalue(), err.getvalue()

    def test_new_first_review_reuses_evidence_and_compiles_current_delivery(self):
        state = self.workflow.state_dir
        original = self.edit()
        self.assertEqual(3, task_binding(state)["epoch"])
        self.assertFalse((state / "reviewer-clearance.json").exists())
        reader = load_reader(
            state, "original", self.workflow.block_index, self.workflow.environment
        )
        self.assertTrue(
            reader.content["verification_candidate"]["eligible"],
            reader.content["verification_candidate"],
        )
        with patch.object(
            ExperimentRunner,
            "host_command",
            side_effect=AssertionError("simulation must not rerun"),
        ):
            code, _, error = self.original_review("reuse")
        self.assertEqual(0, code, error)
        reused_exp = self.workflow.experiment()
        reused_exp_id = reused_exp["artifact"]["experiment_id"]
        self.assertNotEqual(self.receipt["experiment_id"], reused_exp_id)
        self.assertEqual(original["artifact"]["ir_id"], reused_exp["document"]["flowgraph_ir_id"])
        self.assertEqual("reuse", reused_exp["artifact"]["approved_method"]["mode"])
        self.assertEqual(
            self.receipt["experiment_id"],
            reused_exp["artifact"]["approved_method"]["simulation_experiment_id"],
        )
        self.assertEqual(self.source, self.workflow.run_get())
        analysis = self.workflow.analysis_get()
        self.assertEqual(original["artifact"]["ir_id"], analysis["document"]["flowgraph_ir_id"])
        self.assertEqual(reused_exp_id, analysis["document"]["experiment_id"])
        delivery = read_object(
            self.workflow.experiment_directory(reused_exp) / "delivery.json"
        )
        self.assertEqual(original["artifact"]["ir_id"], delivery["flowgraph_ir_id"])
        self.assertEqual(reused_exp_id, delivery["experiment_id"])
        self.assertIn("verification_reuse", delivery)
        self.assertEqual("release", stage_context(state)["phase"])
        review_id = read_object(state / "dsp-review.json")["artifact"]["review_id"]
        proof = read_object(state / "review-evidence/approvals" / f"{review_id}.json")
        handoff = persisted_result(
            state,
            "original_review",
            proof["reviewer_session_id"],
            index=self.workflow.block_index,
            environment=self.workflow.environment,
        )
        self.assertNotIn("error", handoff)
        self.assertEqual("release", handoff["next_stage"]["stage"])
        self.assertEqual(reused_exp_id, handoff["artifact_refs"]["experiment_id"])
        self.assertEqual("compiled", handoff["delivery"]["compile"])
        from types import SimpleNamespace

        from gnu_radio_web.activity import ActivityEvidence
        from gnu_radio_web.artifacts import Artifacts
        from gnu_radio_web.recorded import results

        evidence = ActivityEvidence(Artifacts(SimpleNamespace(runs=state.parent)))
        records = dict(evidence.collect(state.name))
        self.assertIn(f"artifact:{reused_exp_id}", records)
        self.assertNotIn("dsp-experiment.json", {item["path"] for item in evidence.diagnostics[state.name]})
        self.assertIsNotNone(results(self.workflow)["delivery"])
        executor = FinalFlowgraphExecutor(
            state,
            state.name,
            self.workflow.block_index,
            self.workflow.environment,
            expected_epoch=3,
            expected_ir_id=original["artifact"]["ir_id"],
            expected_experiment_id=reused_exp_id,
            expected_review_id=self.workflow.experiment_review_artifact()["review_id"],
        )
        executor.prepare()
        executor.expected_epoch = 2
        with self.assertRaisesRegex(ValueError, "expected_epoch"):
            executor.prepare()
        from gnu_radio_dsp_experiment.cli import main as experiment_main

        error = io.StringIO()
        with redirect_stderr(error):
            code = experiment_main(
                [
                    "execute",
                    "--state-dir",
                    str(state),
                    "--task-id",
                    state.name,
                    "--index",
                    str(self.workflow.block_index),
                    "--environment",
                    str(self.workflow.environment),
                    "--expect-ir-id",
                    original["artifact"]["ir_id"],
                    "--expect-experiment-id",
                    reused_exp_id,
                    "--expect-review-id",
                    self.workflow.experiment_review_artifact()["review_id"],
                    "--expected-epoch",
                    "2",
                ]
            )
        self.assertEqual(2, code)
        self.assertIn("expected_epoch", error.getvalue())
        error = io.StringIO()
        with (
            redirect_stdout(io.StringIO()),
            redirect_stderr(error),
            patch.object(
                ExperimentRunner,
                "host_command",
                side_effect=AssertionError("must not rerun simulation"),
            ),
        ):
            code = experiment_main(
                [
                    "execute",
                    "--state-dir",
                    str(state),
                    "--task-id",
                    state.name,
                    "--index",
                    str(self.workflow.block_index),
                    "--environment",
                    str(self.workflow.environment),
                    "--expect-ir-id",
                    original["artifact"]["ir_id"],
                    "--expect-experiment-id",
                    reused_exp_id,
                    "--expect-review-id",
                    self.workflow.experiment_review_artifact()["review_id"],
                    "--expected-epoch",
                    "3",
                ]
            )
        self.assertEqual(0, code, error.getvalue())

    def test_reused_simulation_does_not_release_a_failed_current_compilation(self):
        from gnu_radio_compile.compiler import GrcCompiler
        from gnu_radio_web.recorded import results

        state = self.workflow.state_dir
        self.edit()
        with patch.object(
            GrcCompiler,
            "command",
            return_value={
                "exit_code": 1,
                "timed_out": False,
                "stdout": "",
                "stderr": "test-only current compilation failure",
                "log_truncated": False,
            },
        ):
            code, output, error = self.original_review("reuse")
        self.assertEqual(0, code, error)
        self.assertIn("execution_failure", json.loads(output))
        review_id = read_object(state / "dsp-review.json")["artifact"]["review_id"]
        proof = read_object(state / "review-evidence/approvals" / f"{review_id}.json")
        handoff = persisted_result(
            state,
            "original_review",
            proof["reviewer_session_id"],
            index=self.workflow.block_index,
            environment=self.workflow.environment,
        )
        self.assertNotIn("error", handoff)
        self.assertEqual("experiment_execution", handoff["next_stage"]["stage"])
        self.assertIn("execution_failure", handoff)
        self.assertEqual("experiment_execution", stage_context(state)["phase"])
        self.assertIsNone(results(self.workflow)["delivery"])
        self.assertEqual(self.source, self.workflow.run_get())
        with self.assertRaises((FileNotFoundError, ValueError)):
            self.workflow.analysis_get()
        compilation = GrcCompiler(
            state, state.name, self.workflow.block_index, self.workflow.environment
        ).get()
        with self.assertRaisesRegex(ValueError, "original compile report ID"):
            self.workflow.report(
                {
                    "schema_version": "dsp-analysis/v1",
                    "route": "blocked",
                    "stage": "original_compile",
                    "summary": "Bogus compile report ID must be rejected",
                    "evidence": [compilation["report_id"]],
                    "self_check": ["Checked current compiler log"],
                    "remaining_uncertainty": [],
                    "original_compile_report_id": "compile-report-" + "0" * 16,
                    "blockage": {
                        "reason_code": "execution_environment",
                        "reason": "Temporary compiler failure",
                        "conditions": [
                            {"kind": "executable", "value": "/usr/bin/python3"}
                        ],
                    },
                }
            )
        blocked = self.workflow.report(
            {
                "schema_version": "dsp-analysis/v1",
                "route": "blocked",
                "stage": "original_compile",
                "summary": "Current compiler failed transiently; source simulation is still valid",
                "evidence": [compilation["report_id"]],
                "self_check": ["Checked current compiler log"],
                "remaining_uncertainty": [],
                "original_compile_report_id": compilation["report_id"],
                "blockage": {
                    "reason_code": "execution_environment",
                    "reason": "Temporary compiler failure",
                    "conditions": [{"kind": "executable", "value": "/usr/bin/python3"}],
                },
            }
        )
        from gnu_radio_review.workflow_control import resume

        recovery = resume(
            state,
            blocked["analysis_id"],
            expected_epoch=3,
            index=self.workflow.block_index,
            environment=self.workflow.environment,
        )
        self.assertEqual("resumable", recovery["status"])
        generation_report = (
            state
            / "dsp-experiments"
            / self.receipt["experiment_id"]
            / "generation"
            / "report.json"
        )
        prior_generation = generation_report.read_bytes()
        with patch.object(
            ExperimentRunner,
            "host_command",
            side_effect=AssertionError("must reuse simulation"),
        ):
            self.workflow.execute(retry=True)
        self.assertEqual(prior_generation, generation_report.read_bytes())
        delivery = read_object(
            self.workflow.experiment_directory(self.workflow.experiment())
            / "delivery.json"
        )
        self.assertEqual(
            self.receipt["experiment_id"],
            delivery["verification_reuse"]["simulation_experiment_id"],
        )
        self.workflow.report(
            {
                "schema_version": "dsp-analysis/v1",
                "route": "release",
                "stage": "delivery",
                "summary": "Current compiler recovered; retained simulation remains verified",
                "evidence": [self.source["report_id"]],
                "self_check": ["Verified current compilation"],
                "remaining_uncertainty": [],
            }
        )
        self.assertEqual("release", self.workflow.analysis_get()["document"]["route"])
        self.assertEqual(self.source, self.workflow.run_get())
        self.assertEqual("release", stage_context(state)["phase"])

    def test_changed_dsp_dependencies_cannot_be_overridden_by_reviewer(self):
        def change(graph):
            graph["variables"][0]["value"] *= 2

        self.edit(change)
        reader = load_reader(
            self.workflow.state_dir,
            "original",
            self.workflow.block_index,
            self.workflow.environment,
        )
        self.assertFalse(reader.content["verification_candidate"]["eligible"])
        code, _, error = self.original_review("reuse")
        self.assertEqual(2, code)
        self.assertIn("outside", error)
        code, _, error = self.original_review("revalidate")
        self.assertEqual(0, code, error)
        self.assertEqual(
            "experiment_design", stage_context(self.workflow.state_dir)["phase"]
        )
        self.assertIsNone(self.workflow.context()["experiment"])

    def test_modified_capture_cannot_support_reuse(self):
        Path(self.source["outputs"][0]["artifact"]).write_bytes(b"modified")
        self.edit()
        reader = load_reader(
            self.workflow.state_dir,
            "original",
            self.workflow.block_index,
            self.workflow.environment,
        )
        self.assertFalse(reader.content["verification_candidate"]["eligible"])
        self.assertEqual(2, self.original_review("reuse")[0])

    def test_prediction_change_remeasures_without_rerunning_simulation(self):
        draft = copy.deepcopy(self.document)
        draft["simulation_plan"]["predictions"][0]["expected"] = 127
        receipt = self.workflow.submit(
            draft,
            expected_epoch=2,
            expected_experiment_id=self.receipt["experiment_id"],
        )
        self.assertIn("execution_source", self.workflow.experiment()["artifact"])
        with self.assertRaisesRegex(ValueError, "independent review"):
            self.workflow.execute()
        self.review(draft, receipt)
        with patch.object(
            ExperimentRunner,
            "host_command",
            side_effect=AssertionError("must reuse raw capture"),
        ):
            self.workflow.execute()
        report = self.workflow.run_get()
        self.assertEqual("remeasured", report["execution_reuse"]["mode"])
        self.assertEqual("prediction_mismatch", report["outcome"])
        self.assertEqual(128, report["prediction_checks"][0]["observed"])
        self.assertEqual(
            self.source["outputs"][0]["sha256"], report["outputs"][0]["sha256"]
        )
        from gnu_radio_web.recorded import results

        self.assertEqual(
            report["report_id"], results(self.workflow)["simulation"]["report_id"]
        )

    def test_reuse_after_remeasurement_preserves_raw_evidence(self):
        from gnu_radio_web.recorded import results

        draft = copy.deepcopy(self.document)
        draft["simulation_plan"]["predictions"][0]["derivation"] += " Count captured frames."
        receipt = self.workflow.submit(
            draft,
            expected_epoch=2,
            expected_experiment_id=self.receipt["experiment_id"],
        )
        self.review(draft, receipt)
        self.workflow.execute()
        measured = self.workflow.run_get()
        self.assertEqual("remeasured", measured["execution_reuse"]["mode"])
        self.workflow.report(
            {
                "schema_version": "dsp-analysis/v1",
                "route": "release",
                "stage": "delivery",
                "summary": "Saved captures satisfy the revised predictions",
                "evidence": [measured["report_id"]],
                "self_check": ["Remeasured the saved captures"],
                "remaining_uncertainty": ["Synthetic input coverage only"],
            }
        )
        self.edit()
        code, _, error = self.original_review("reuse", receipt["experiment_id"])
        self.assertEqual(0, code, error)
        self.assertEqual(measured, self.workflow.run_get())
        self.assertEqual(measured, results(self.workflow)["simulation"])

    def test_rereview_can_switch_experiment_action_on_same_state(self):
        state = self.workflow.state_dir
        self.edit()
        code, _, error = self.original_review("revalidate")
        self.assertEqual(0, code, error)
        self.assertEqual("experiment_design", stage_context(state)["phase"])

        with patch.object(
            ExperimentRunner,
            "host_command",
            side_effect=AssertionError("simulation must not rerun"),
        ):
            code, _, error = self.original_review("reuse")
        self.assertEqual(0, code, error)
        self.assertEqual("release", stage_context(state)["phase"])

        code, _, error = self.original_review("revalidate")
        self.assertEqual(0, code, error)
        self.assertEqual("experiment_design", stage_context(state)["phase"])

    def test_revalidate_does_not_attach_prior_ir_as_execution_source(self):
        original = self.edit()
        code, _, error = self.original_review("revalidate")
        self.assertEqual(0, code, error)
        draft = copy.deepcopy(self.document)
        draft["flowgraph_ir_id"] = original["artifact"]["ir_id"]
        receipt = self.workflow.submit(
            draft,
            expected_epoch=3,
            expected_experiment_id=self.receipt["experiment_id"],
        )
        self.assertNotIn("execution_source", self.workflow.experiment()["artifact"])
        review_id = read_object(self.workflow.state_dir / "dsp-review.json")["artifact"]["review_id"]
        self.assertTrue(self.workflow.evidence_reader("original").covered(review_id))
        self.assertNotEqual(self.receipt["experiment_id"], receipt["experiment_id"])

    def test_renaming_output_asset_filename_remains_eligible_for_reuse(self):
        state = self.workflow.state_dir

        def rename_output(graph):
            for asset in graph["assets"]:
                if asset["direction"] == "output":
                    original_path = Path(asset["path"])
                    asset["path"] = str(
                        original_path.with_name(
                            original_path.stem + "_v2" + original_path.suffix
                        )
                    )

        # Simulate a real design_requirements update that produces a new task_spec_id
        # before emitting the renamed IR (historical frozen experiments still cite the
        # old task_spec_id and must remain eligible for reuse).
        from gnu_radio_artifacts.storage import write_pointer
        from gnu_radio_review.task_spec import TaskSpecStore

        spec = read_object(state / "task-spec.json")
        spec["summary"] = spec.get("summary", "") + " (renamed output paths)"
        spec["task_spec_id"] = TaskSpecStore.content_id(spec)
        write_pointer(state / "task-spec.json", spec)

        original = self.edit(rename_output)
        reader = load_reader(
            state, "original", self.workflow.block_index, self.workflow.environment
        )
        cand = reader.content["verification_candidate"]
        self.assertTrue(cand["eligible"], cand)
        self.assertFalse(cand["rerun_eligible"], cand)
        # Mutual exclusivity: when exact subject matches (eligible=True),
        # rerun_method must be rejected so Reviewer cannot waste a rerun.
        bad_code, _, bad_err = self.original_review("rerun_method")
        self.assertEqual(2, bad_code)
        self.assertIn("reuse", bad_err)
        with patch.object(
            ExperimentRunner,
            "host_command",
            side_effect=AssertionError("simulation must not rerun"),
        ):
            code, _, error = self.original_review("reuse")
        self.assertEqual(0, code, error)
        handoff = persisted_result(
            state,
            "original_review",
            "test-independent-reviewer",
            index=self.workflow.block_index,
            environment=self.workflow.environment,
        )
        self.assertEqual("release", handoff["next_stage"]["stage"])
        self.assertIn("end this turn", handoff["instruction"])
        self.assertIn("gnu-radio-runner_run", handoff["instruction"])
        delivery = read_object(
            self.workflow.experiment_directory(self.workflow.experiment())
            / "delivery.json"
        )
        self.assertEqual(original["artifact"]["ir_id"], delivery["flowgraph_ir_id"])
        self.assertEqual("release", stage_context(state)["phase"])

    def test_hardware_binding_notes_edit_remains_eligible_for_reuse(self):
        state = self.workflow.state_dir

        def edit_notes(graph):
            graph["hardware_binding"]["notes"] = "Updated descriptive hardware note only."

        first = self.edit(edit_notes)
        reader = load_reader(
            state, "original", self.workflow.block_index, self.workflow.environment
        )
        self.assertTrue(
            reader.content["verification_candidate"]["eligible"],
            reader.content["verification_candidate"],
        )

        def edit_device(graph):
            graph["hardware_binding"]["devices"] = [{"device_id": "sdr-1"}]
            graph["lineage"] = {"parent_flowgraph_ir_id": first["artifact"]["ir_id"]}

        self.edit(edit_device, expected_epoch=3)
        reader = load_reader(
            state, "original", self.workflow.block_index, self.workflow.environment
        )
        self.assertFalse(reader.content["verification_candidate"]["eligible"])

    def test_revise_original_review_does_not_freeze_stale_candidate(self):
        state = self.workflow.state_dir
        original = self.edit()
        draft = review_document(original["artifact"]["ir_id"])
        draft.update(provenance=original["provenance"])
        args = cli_evidence_args(
            state, self.workflow.block_index, self.workflow.environment
        )
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = review_main(
                [
                    "submit",
                    "--state-dir",
                    str(state),
                    "--index",
                    str(self.workflow.block_index),
                    "--environment",
                    str(self.workflow.environment),
                    "--document",
                    json.dumps(draft),
                    *args,
                ]
            )
        self.assertEqual(0, code, err.getvalue())
        Path(self.source["outputs"][0]["artifact"]).write_bytes(b"corrupted")
        reader = load_reader(
            state, "original", self.workflow.block_index, self.workflow.environment
        )
        self.assertFalse(reader.content["verification_candidate"]["eligible"])

    def test_reassess_uses_project_relative_artifact_paths(self):
        from gnu_radio_flowgraph_ir.paths import project_root

        cache_dir = project_root() / ".cache"
        cache_dir.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache_dir) as folder:
            workflow, doc = complete_fixture(Path(folder))
            doc["verification_scope"] = copy.deepcopy(SCOPE)
            first = workflow.submit(doc, expected_epoch=2)
            workflow.review(
                _review(doc, first["experiment_id"]),
                **evidence_args(workflow, "experiment"),
            )
            workflow.execute()

            draft = copy.deepcopy(doc)
            draft["simulation_plan"]["predictions"][0]["abs_tolerance"] = 5
            second = workflow.submit(
                draft,
                expected_epoch=2,
                expected_experiment_id=first["experiment_id"],
            )
            workflow.review(
                _review(draft, second["experiment_id"]),
                **evidence_args(workflow, "experiment"),
            )
            with patch.object(
                ExperimentRunner,
                "host_command",
                side_effect=AssertionError("must reuse raw capture"),
            ):
                workflow.execute()
            report = workflow.run_get()
            self.assertEqual("passed", report["outcome"])
            self.assertEqual("remeasured", report["execution_reuse"]["mode"])
            self.assertFalse(Path(report["outputs"][0]["artifact"]).is_absolute())

    def test_measurement_change_remeasures_saved_capture(self):
        draft = copy.deepcopy(self.document)
        draft["simulation_plan"]["measurement_program"]["source"] += (
            "\n# independently reviewed measurement correction\n"
        )
        receipt = self.workflow.submit(
            draft,
            expected_epoch=2,
            expected_experiment_id=self.receipt["experiment_id"],
        )
        self.review(draft, receipt)
        with patch.object(
            ExperimentRunner,
            "host_command",
            side_effect=AssertionError("must reuse raw capture"),
        ):
            self.workflow.execute()
        report = self.workflow.run_get()
        self.assertEqual("passed", report["outcome"])
        self.assertEqual("remeasured", report["execution_reuse"]["mode"])

    def test_fixture_or_freshness_change_requires_new_simulation(self):
        draft = copy.deepcopy(self.document)
        draft["simulation_plan"]["fresh_execution_required"] = True
        draft["simulation_plan"]["predictions"][0]["derivation"] += (
            " Fresh execution is required."
        )
        receipt = self.workflow.submit(
            draft,
            expected_epoch=2,
            expected_experiment_id=self.receipt["experiment_id"],
        )
        self.assertNotIn("execution_source", self.workflow.experiment()["artifact"])
        self.review(draft, receipt)
        with patch.object(
            ExperimentRunner, "host_command", wraps=ExperimentRunner.host_command
        ) as command:
            self.workflow.execute()
        self.assertEqual(1, command.call_count)
        self.assertNotIn("execution_reuse", self.workflow.run_get())
        # Dropping the flag in a subsequent method does not retroactively turn
        # a prospective run into reusable observations.
        draft["simulation_plan"].pop("fresh_execution_required")
        draft["simulation_plan"]["predictions"][0]["derivation"] += " Revised again."
        self.workflow.submit(
            draft, expected_epoch=2, expected_experiment_id=receipt["experiment_id"]
        )
        self.assertNotIn("execution_source", self.workflow.experiment()["artifact"])

    def test_new_fixture_cannot_reuse_old_capture(self):
        draft = copy.deepcopy(self.document)
        set_tone(draft["simulation_plan"]["fixtures"][0], amplitude=0.5)
        draft["simulation_plan"]["predictions"][1]["expected"] = 0.5
        receipt = self.workflow.submit(
            draft,
            expected_epoch=2,
            expected_experiment_id=self.receipt["experiment_id"],
        )
        self.assertNotIn("execution_source", self.workflow.experiment()["artifact"])
        self.review(draft, receipt)
        self.workflow.execute()
        self.assertEqual("passed", self.workflow.run_get()["outcome"])

    def test_reassessment_rejects_modified_source_after_review(self):
        draft = copy.deepcopy(self.document)
        draft["simulation_plan"]["measurement_program"]["source"] += (
            "\n# revised method\n"
        )
        receipt = self.workflow.submit(
            draft,
            expected_epoch=2,
            expected_experiment_id=self.receipt["experiment_id"],
        )
        self.review(draft, receipt)
        Path(self.source["outputs"][0]["artifact"]).write_bytes(
            b"modified after approval"
        )
        with (
            patch.object(
                ExperimentRunner,
                "host_command",
                side_effect=AssertionError("must not rerun"),
            ),
            self.assertRaisesRegex(ValueError, "modified"),
        ):
            self.workflow.execute()

    def test_faulty_new_measurement_cannot_corrupt_source_capture(self):
        source = Path(self.source["outputs"][0]["artifact"])
        before = source.read_bytes()
        draft = copy.deepcopy(self.document)
        draft["simulation_plan"]["measurement_program"]["source"] += """
previous_measure = measure
def measure(captures):
    result = previous_measure(captures)
    with open(next(iter(captures.values()))["path"], "ab") as stream:
        stream.write(b"changed")
    return result
"""
        receipt = self.workflow.submit(
            draft,
            expected_epoch=2,
            expected_experiment_id=self.receipt["experiment_id"],
        )
        self.review(draft, receipt)
        result = self.workflow.execute()
        self.assertEqual("needs_attribution", result["route"])
        self.assertEqual("measurement_failed", result["simulation"]["outcome"])
        self.assertIn("Read-only file system", self.workflow.run_get()["measurement"]["error"])
        self.assertEqual(before, source.read_bytes())


    def test_chained_reuse_keeps_single_hop_and_cli_rolls_back_on_refresh_error(self):
        state = self.workflow.state_dir
        first = self.edit(expected_epoch=2)
        with patch.object(
            ExperimentRunner,
            "host_command",
            side_effect=AssertionError("simulation must not rerun"),
        ):
            code, _, err = self.original_review("reuse")
        self.assertEqual(0, code, err)
        first_reused_id = self.workflow.experiment()["artifact"]["experiment_id"]

        # Second consecutive rename edit: candidate points to first_reused_id,
        # and deriving reuse keeps 1-hop simulation_experiment_id == root.
        def rename_again(graph):
            graph["lineage"] = {"parent_flowgraph_ir_id": first["artifact"]["ir_id"]}
            for asset in graph["assets"]:
                if asset["direction"] == "output":
                    p = Path(asset["path"])
                    asset["path"] = str(p.with_name(p.stem + "_v3" + p.suffix))

        second = self.edit(rename_again, expected_epoch=3)
        reader = load_reader(
            state, "original", self.workflow.block_index, self.workflow.environment
        )
        cand = reader.content["verification_candidate"]
        self.assertTrue(cand["eligible"], cand)
        self.assertFalse(cand["rerun_eligible"], cand)
        self.assertEqual(first_reused_id, cand["experiment_id"])

        # If refresh_delivery raises unexpectedly, cli submit must roll back
        # dsp-review.json and reviewer-clearance.json rather than leaving dirty state.
        review_before = (
            (state / "dsp-review.json").read_bytes()
            if (state / "dsp-review.json").exists()
            else None
        )
        clearance_before = (
            (state / "reviewer-clearance.json").read_bytes()
            if (state / "reviewer-clearance.json").exists()
            else None
        )
        with patch(
            "gnu_radio_dsp_experiment.verification.refresh_delivery",
            side_effect=RevalidationRequired("simulated refresh failure"),
        ):
            fail_code, _, fail_err = self.original_review(
                "reuse", experiment_id=first_reused_id
            )
        self.assertEqual(2, fail_code)
        self.assertIn("simulated refresh failure", fail_err)
        if review_before is None:
            self.assertFalse((state / "dsp-review.json").exists())
        else:
            self.assertEqual(review_before, (state / "dsp-review.json").read_bytes())
        if clearance_before is None:
            self.assertFalse((state / "reviewer-clearance.json").exists())
        else:
            self.assertEqual(
                clearance_before, (state / "reviewer-clearance.json").read_bytes()
            )

        with patch.object(
            ExperimentRunner,
            "host_command",
            side_effect=AssertionError("simulation must not rerun"),
        ):
            code2, _, err2 = self.original_review(
                "reuse", experiment_id=first_reused_id
            )
        self.assertEqual(0, code2, err2)
        second_reused = self.workflow.experiment()
        self.assertEqual(
            second["artifact"]["ir_id"], second_reused["document"]["flowgraph_ir_id"]
        )
        self.assertEqual(
            self.receipt["experiment_id"],
            second_reused["artifact"]["approved_method"]["simulation_experiment_id"],
        )
        self.assertEqual(
            self.receipt["experiment_id"],
            second_reused["artifact"]["approved_method"]["source_experiment_id"],
        )
        self.assertEqual(self.source, self.workflow.run_get())
        self.assertEqual("release", stage_context(state)["phase"])


class ScopeDependencyTests(unittest.TestCase):
    def test_new_original_approval_is_not_inferred_from_matching_ir_and_epoch(self):
        from types import SimpleNamespace

        from gnu_radio_dsp_experiment.complete import experiment as load_experiment

        binding = {"session_id": "s", "task_id": "t", "epoch": 2}
        artifact = {
            "document": {"flowgraph_ir_id": "ir", "simulation_plan": {}},
            "artifact": {"task_binding": binding, "original_clearance_id": "previous"},
        }
        clearance = {
            "artifact": {"clearance_id": "current"},
            "experiment_action": {"decision": "revalidate"},
        }
        fake_workflow = SimpleNamespace(
            state_dir=Path("/unused"),
            frozen_source=None,
            original=lambda: ({"artifact": {"ir_id": "ir"}}, clearance, {}, {}),
        )
        with (
            patch(
                "gnu_radio_dsp_experiment.complete.task_binding",
                return_value=binding,
            ),
            self.assertRaisesRegex(RevalidationRequired, "prior design or original approval"),
        ):
            load_experiment(fake_workflow, artifact)

    def test_templates_and_runtime_affect_execution_but_predictions_do_not(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "test.block.yml"
            source.write_text("source v1")
            index = {"blocks": [{"id": "test", "source": str(source)}]}
            graph = {"nodes": [{"id": "n", "block_id": "test", "parameters": {}}]}
            document = {"simulation_plan": {"fixtures": [], "predictions": ["first"]}}
            before = execution_basis(graph, document, {"runtime": "v1"}, index)
            document["simulation_plan"]["predictions"] = ["changed"]
            document["simulation_plan"]["measurement_program"] = {"source": "new"}
            self.assertEqual(
                before, execution_basis(graph, document, {"runtime": "v1"}, index)
            )
            self.assertNotEqual(
                before, execution_basis(graph, document, {"runtime": "v2"}, index)
            )
            source.write_text("source v2")
            self.assertNotEqual(
                before, execution_basis(graph, document, {"runtime": "v1"}, index)
            )

    def test_hardware_control_exclusion_does_not_hide_shared_dsp_dependencies(self):
        graph = {
            "target": {"backend": "grc", "gnuradio_version": "test"},
            "hardware_binding": {"required": True},
            "assets": [],
            "variables": [{"id": "center", "value_type": "real", "value": 430e6}],
            "nodes": [
                {
                    "id": "radio",
                    "block_id": "radio_source",
                    "parameters": {
                        "frequency": {"kind": "variable_ref", "variable_id": "center"}
                    },
                }
            ],
            "connections": [],
        }
        index = {
            "blocks": [
                {"id": "radio_source", "semantics": {"hardware_related": True}},
                {"id": "dsp_shift"},
            ]
        }
        scope = {
            **SCOPE,
            "unverified_controls": [
                {
                    "node_id": "radio",
                    "parameter_id": "frequency",
                    "reason": "Only absolute hardware tuning",
                }
            ],
        }
        with (
            patch(
                "gnu_radio_flowgraph_ir.validator.FlowgraphReferenceValidator.resolve_ports",
                return_value={},
            ),
            patch(
                "gnu_radio_hardware.configuration.requests",
                return_value=(
                    [
                        {
                            "node_id": "radio",
                            "direction": "rx",
                            "channels": [0],
                            "sample_rate_hz": 1e6,
                            "cpu_format": "fc32",
                        }
                    ],
                    [],
                ),
            ),
        ):
            before = subject(graph, scope, index, {}, {})
            graph["variables"][0]["value"] = 431e6
            self.assertEqual(before, subject(graph, scope, index, {}, {}))
            graph["nodes"].append(
                {
                    "id": "shift",
                    "block_id": "dsp_shift",
                    "parameters": {
                        "offset": {"kind": "variable_ref", "variable_id": "center"}
                    },
                }
            )
            before = subject(graph, scope, index, {}, {})
            graph["variables"][0]["value"] = 432e6
            self.assertNotEqual(before, subject(graph, scope, index, {}, {}))
            scope["unverified_controls"].append(
                {
                    "node_id": "shift",
                    "parameter_id": "offset",
                    "reason": "invalid omission",
                }
            )
            with self.assertRaisesRegex(ValueError, "native hardware"):
                subject(graph, scope, index, {}, {})

    def test_verification_subject_uses_declared_input_without_reading_file(self):
        with tempfile.TemporaryDirectory() as folder:
            asset_file = Path(folder) / "in.cf32"
            asset_file.write_bytes(b"\x00" * 16)
            from gnu_radio_validation import file_digest

            graph = {
                "target": {"backend": "grc", "gnuradio_version": "test"},
                "hardware_binding": {"required": False, "devices": []},
                "assets": [
                    {
                        "id": "src",
                        "direction": "input",
                        "path": str(asset_file),
                        "sha256": file_digest(asset_file),
                    }
                ],
                "variables": [],
                "nodes": [],
                "connections": [],
            }
            with patch(
                "gnu_radio_flowgraph_ir.validator.FlowgraphReferenceValidator.resolve_ports",
                return_value={},
            ):
                with patch("gnu_radio_dsp_experiment.verification.file_digest") as digest:
                    before = subject(graph, SCOPE, {"blocks": []}, {}, {})
                    asset_file.unlink()
                    self.assertEqual(before, subject(graph, SCOPE, {"blocks": []}, {}, {}))
                    digest.assert_not_called()
                graph["assets"][0]["sha256"] = "f" * 64
                after = subject(graph, SCOPE, {"blocks": []}, {}, {})
            self.assertNotEqual(before, after)

    def test_output_asset_stem_change_preserves_subject_but_suffix_or_format_change_invalidates(self):
        graph = {
            "target": {"backend": "grc", "gnuradio_version": "test"},
            "hardware_binding": {"required": False, "devices": []},
            "assets": [
                {
                    "id": "capture",
                    "direction": "output",
                    "kind": "file",
                    "format": "cf32_le",
                    "path": "outputs/capture_0.1.cf32",
                    "metadata": {"channels": 1},
                }
            ],
            "variables": [],
            "nodes": [],
            "connections": [],
        }
        with patch(
            "gnu_radio_flowgraph_ir.validator.FlowgraphReferenceValidator.resolve_ports",
            return_value={},
        ):
            baseline = subject(graph, SCOPE, {"blocks": []}, {}, {})
            renamed = copy.deepcopy(graph)
            renamed["assets"][0]["path"] = "other_dir/capture_0.2.cf32"
            self.assertEqual(baseline, subject(renamed, SCOPE, {"blocks": []}, {}, {}))

            changed_suffix = copy.deepcopy(graph)
            changed_suffix["assets"][0]["path"] = "outputs/capture_0.1.wav"
            self.assertNotEqual(
                baseline, subject(changed_suffix, SCOPE, {"blocks": []}, {}, {})
            )

            changed_format = copy.deepcopy(graph)
            changed_format["assets"][0]["format"] = "f32_le"
            self.assertNotEqual(
                baseline, subject(changed_format, SCOPE, {"blocks": []}, {}, {})
            )

            changed_metadata = copy.deepcopy(graph)
            changed_metadata["assets"][0]["metadata"]["channels"] = 2
            self.assertNotEqual(
                baseline, subject(changed_metadata, SCOPE, {"blocks": []}, {}, {})
            )

    def test_forged_clearance_experiment_action_is_rejected_by_resolver(self):
        from gnu_radio_review.clearance import ReviewerClearanceRecorder
        from gnu_radio_review.resolver import ReviewerClearanceResolver

        with tempfile.TemporaryDirectory() as folder:
            workflow, _ = complete_fixture(Path(folder))
            original, clearance, index, environment = workflow.original()
            review = read_object(workflow.state_dir / "dsp-review.json")
            forged = copy.deepcopy(clearance)
            forged["experiment_action"] = {
                "decision": "reuse",
                "experiment_id": "dsp-experiment-" + "a" * 16,
                "reason": "forged",
            }
            forged["artifact"]["clearance_id"] = ReviewerClearanceRecorder.content_id(
                forged
            )
            with self.assertRaisesRegex(ValueError, "experiment_action"):
                ReviewerClearanceResolver().resolve(
                    forged,
                    original,
                    review,
                    index,
                    environment,
                    read_object(workflow.state_dir / "task-spec.json"),
                    read_object(workflow.state_dir / "active-ir.json"),
                )

    def test_hardware_binding_tuning_fields_ignored_but_device_identity_fingerprinted(self):
        graph = {
            "target": {"backend": "grc", "gnuradio_version": "test"},
            "hardware_binding": {
                "required": True,
                "devices": [
                    {
                        "device_id": "device-1",
                        "driver": "iio",
                        "kind": "sdr",
                        "serial": "abc123",
                        "tx_attenuation_db": 10,
                        "rx_gain_db": 20,
                        "center_frequency_hz": 430000000,
                        "loopback": "40 dB pad",
                    }
                ],
                "notes": "initial run",
            },
            "assets": [],
            "variables": [],
            "nodes": [],
            "connections": [],
        }
        with patch(
            "gnu_radio_flowgraph_ir.validator.FlowgraphReferenceValidator.resolve_ports",
            return_value={},
        ):
            baseline = subject(graph, SCOPE, {"blocks": []}, {}, {})
            tuned = copy.deepcopy(graph)
            tuned["hardware_binding"]["devices"][0]["tx_attenuation_db"] = 20
            tuned["hardware_binding"]["devices"][0]["rx_gain_db"] = 30
            tuned["hardware_binding"]["devices"][0]["center_frequency_hz"] = 435000000
            tuned["hardware_binding"]["notes"] = "updated notes"
            self.assertEqual(baseline, subject(tuned, SCOPE, {"blocks": []}, {}, {}))

            changed_serial = copy.deepcopy(graph)
            changed_serial["hardware_binding"]["devices"][0]["serial"] = "xyz999"
            self.assertNotEqual(
                baseline, subject(changed_serial, SCOPE, {"blocks": []}, {}, {})
            )

            changed_required = copy.deepcopy(graph)
            changed_required["hardware_binding"]["required"] = False
            self.assertNotEqual(
                baseline, subject(changed_required, SCOPE, {"blocks": []}, {}, {})
            )

    def test_design_diff_reports_parameter_and_epb_source_changes(self):
        old_ir = {
            "artifact": {"ir_id": "flowgraph-ir-" + "a" * 16},
            "target": {"backend": "grc", "gnuradio_version": "3.10"},
            "hardware_binding": {
                "required": True,
                "devices": [{"device_id": "dev-1", "tx_attenuation_db": 10}],
            },
            "variables": [{"id": "atten", "value_type": "number", "value": 10}],
            "assets": [
                {"id": "out", "direction": "output", "path": "outputs/run1.cf32"}
            ],
            "nodes": [
                {
                    "id": "tx",
                    "block_id": "iio_fmcomms2_sink",
                    "parameters": {
                        "attenuation1": {"kind": "variable_ref", "variable_id": "atten"}
                    },
                },
                {
                    "id": "analyzer",
                    "block_id": "epy_block",
                    "parameters": {
                        "tx_atten_db": {"kind": "variable_ref", "variable_id": "atten"}
                    },
                    "embedded_python": {
                        "source": "title = '10 dB'\n",
                        "inputs": [],
                        "outputs": [],
                    },
                },
            ],
            "connections": [],
        }
        new_ir = copy.deepcopy(old_ir)
        new_ir["artifact"]["ir_id"] = "flowgraph-ir-" + "b" * 16
        new_ir["variables"][0]["value"] = 20
        new_ir["hardware_binding"]["devices"][0]["tx_attenuation_db"] = 20
        new_ir["assets"][0]["path"] = "outputs/run2.cf32"
        new_ir["nodes"][1]["embedded_python"]["source"] = "title = '20 dB'\n"
        scope = {
            **SCOPE,
            "unverified_controls": [
                {"node_id": "tx", "parameter_id": "attenuation1", "reason": "rf"}
            ],
        }
        diff = design_diff(old_ir, new_ir, scope)
        self.assertEqual(2, diff["summary"]["parameter_changes"])
        self.assertEqual(1, diff["summary"]["epb_source_changes"])
        self.assertEqual(1, diff["summary"]["asset_changes"])
        self.assertFalse(diff["hardware_binding_changes"]["identity_changed"])
        by_key = {
            (c["node_id"], c["parameter_id"]): c for c in diff["parameter_changes"]
        }
        self.assertTrue(by_key[("tx", "attenuation1")]["unverified_control"])
        self.assertFalse(by_key[("analyzer", "tx_atten_db")]["unverified_control"])
        self.assertTrue(by_key[("analyzer", "tx_atten_db")]["is_epb"])
        self.assertIn("-title = '10 dB'", diff["epb_source_diffs"][0]["diff"])
        self.assertIn("+title = '20 dB'", diff["epb_source_diffs"][0]["diff"])


@unittest.skipUnless(_installed_grc(), "requires installed GNU Radio")
class MethodRerunTests(unittest.TestCase):
    EPB_SOURCE = (
        "import numpy as np\n"
        "from gnuradio import gr\n"
        "class blk(gr.sync_block):\n"
        "    def __init__(self, label='run1', gain=1.0):\n"
        "        gr.sync_block.__init__(self, name='epb_pass', in_sig=[np.float32], out_sig=[np.float32])\n"
        "        self.label = str(label)\n"
        "        self.gain = float(gain)\n"
        "    def work(self, input_items, output_items):\n"
        "        # label note: initial\n"
        "        output_items[0][:] = input_items[0] * self.gain\n"
        "        return len(output_items[0])\n"
    )

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        def add_epb(ir):
            ir["nodes"].append(
                {
                    "id": "epb_pass",
                    "block_id": "epy_block",
                    "description": "Metadata-tagged passthrough EPB",
                    "parameters": {
                        "label": {
                            "kind": "literal",
                            "value_type": "string",
                            "value": "run1",
                        },
                        "gain": {
                            "kind": "literal",
                            "value_type": "number",
                            "value": 1.0,
                        },
                    },
                    "embedded_python": {
                        "source": self.EPB_SOURCE,
                        "inputs": [
                            {"id": "0", "domain": "stream", "dtype": "float", "vlen": 1}
                        ],
                        "outputs": [
                            {"id": "0", "domain": "stream", "dtype": "float", "vlen": 1}
                        ],
                    },
                }
            )
            for conn in ir["connections"]:
                if conn["to"]["node"] == "sink":
                    conn["to"] = {"node": "epb_pass", "port": "0"}
            ir["connections"].append(
                {
                    "from": {"node": "epb_pass", "port": "0"},
                    "to": {"node": "sink", "port": "0"},
                }
            )

        self.workflow, self.document = complete_fixture(
            Path(self.temp.name), edit_ir=add_epb
        )
        for node in self.document["simulation_flowgraph"]["nodes"]:
            if node["id"] == "epb_pass":
                node.pop("embedded_python", None)
                node["parameters"] = {}
                node["original_epb"] = "epb_pass"
        self.document["verification_scope"] = copy.deepcopy(SCOPE)
        self.receipt = self.workflow.submit(self.document, expected_epoch=2)
        self.workflow.review(
            _review(self.document, self.receipt["experiment_id"]),
            **evidence_args(self.workflow, "experiment"),
        )
        self.workflow.execute()
        self.workflow.report(
            {
                "schema_version": "dsp-analysis/v1",
                "route": "release",
                "stage": "delivery",
                "summary": "EPB passthrough and magnitude verified",
                "evidence": [self.workflow.run_get()["report_id"]],
                "self_check": ["Observed values came from captured WAV samples"],
                "remaining_uncertainty": ["Synthetic input coverage only"],
            }
        )

    def edit_ir(self, change, expected_epoch=2, parent_ir_id=None):
        raw = read_object(self.workflow.state_dir / "flowgraph-ir.json")
        raw.pop("artifact")
        if parent_ir_id:
            raw["lineage"] = {"parent_flowgraph_ir_id": parent_ir_id}
        change(raw)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = ir_main(
                [
                    "--state-dir",
                    str(self.workflow.state_dir),
                    "--index",
                    str(self.workflow.block_index),
                    "--environment",
                    str(self.workflow.environment),
                    "--expected-epoch",
                    str(expected_epoch),
                    "--document",
                    json.dumps(raw),
                ]
            )
        self.assertEqual(0, result, err.getvalue())
        return read_object(self.workflow.state_dir / "flowgraph-ir.json")

    def submit_original_review(self, decision, experiment_id):
        original = read_object(self.workflow.state_dir / "flowgraph-ir.json")
        draft = review_document(original["artifact"]["ir_id"])
        draft.update(
            verdict="plausible",
            contradictions=[],
            questions=[],
            provenance=original["provenance"],
            experiment_action={
                "decision": decision,
                "experiment_id": experiment_id,
                "reason": "Checked design_diff against current requirements and approved method",
            },
        )
        args = cli_evidence_args(
            self.workflow.state_dir,
            self.workflow.block_index,
            self.workflow.environment,
        )
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = review_main(
                [
                    "submit",
                    "--state-dir",
                    str(self.workflow.state_dir),
                    "--index",
                    str(self.workflow.block_index),
                    "--environment",
                    str(self.workflow.environment),
                    "--document",
                    json.dumps(draft),
                    *args,
                ]
            )
        return result, out.getvalue(), err.getvalue()

    def test_epb_edit_enables_rerun_method_and_supports_chained_reruns(self):
        from gnu_radio_web.recorded import results as recorded_results

        state = self.workflow.state_dir

        def edit_epb_meta(graph):
            for node in graph["nodes"]:
                if node["id"] == "epb_pass":
                    node["parameters"]["label"]["value"] = "run2_20db"
                    node["embedded_python"]["source"] = node["embedded_python"][
                        "source"
                    ].replace("# label note: initial", "# label note: tx atten 20 dB")

        first_edit = self.edit_ir(edit_epb_meta, expected_epoch=2)
        reader = load_reader(
            state, "original", self.workflow.block_index, self.workflow.environment
        )
        cand = reader.content["verification_candidate"]
        self.assertFalse(cand["eligible"])
        self.assertTrue(cand["rerun_eligible"], cand)
        self.assertIn("design_diff", cand)
        self.assertIn("predictions", cand)
        self.assertEqual(2, len(cand["predictions"]))
        self.assertNotIn("derivation", cand["predictions"][0])
        self.assertEqual(1, cand["design_diff"]["summary"]["epb_source_changes"])
        self.assertIn(
            "+        # label note: tx atten 20 dB",
            cand["design_diff"]["epb_source_diffs"][0]["diff"],
        )

        # Direct reuse must still be rejected because EPB changed.
        code, _, err = self.submit_original_review("reuse", cand["experiment_id"])
        self.assertEqual(2, code)
        self.assertIn("rerun_method", err)

        # Reviewer submit only records review/clearance; it does NOT run simulation.
        code, out, err = self.submit_original_review(
            "rerun_method", cand["experiment_id"]
        )
        self.assertEqual(0, code, err)
        payload = json.loads(out)
        self.assertNotIn("method_rerun", payload)
        self.assertEqual(
            self.receipt["experiment_id"],
            read_object(state / "dsp-experiment.json")["artifact"]["experiment_id"],
        )

        # Host boundary (persisted_result) executes the derived rerun and releases on pass.
        handoff = persisted_result(
            state,
            "original_review",
            "test-independent-reviewer",
            index=self.workflow.block_index,
            environment=self.workflow.environment,
        )
        self.assertEqual("release", handoff["next_stage"]["stage"], handoff)
        self.assertEqual("passed", handoff["delivery"]["simulation"])
        rerun_exp_id = handoff["artifact_refs"]["experiment_id"]
        self.assertNotEqual(self.receipt["experiment_id"], rerun_exp_id)
        self.assertEqual("release", stage_context(state)["phase"])
        analysis = self.workflow.analysis_get()
        self.assertEqual("release", analysis["document"]["route"])
        self.assertEqual(rerun_exp_id, analysis["document"]["experiment_id"])
        recorded = recorded_results(self.workflow)
        self.assertEqual("passed", recorded["simulation"]["outcome"])
        self.assertEqual("release", recorded["delivery"]["route"])

        # Chained second EPB edit also remains rerun_eligible and releases cleanly.
        def edit_epb_again(graph):
            for node in graph["nodes"]:
                if node["id"] == "epb_pass":
                    node["parameters"]["label"]["value"] = "run3_30db"

        self.edit_ir(
            edit_epb_again,
            expected_epoch=3,
            parent_ir_id=first_edit["artifact"]["ir_id"],
        )
        reader2 = load_reader(
            state, "original", self.workflow.block_index, self.workflow.environment
        )
        cand2 = reader2.content["verification_candidate"]
        self.assertFalse(cand2["eligible"])
        self.assertTrue(cand2["rerun_eligible"], cand2)
        self.assertEqual(rerun_exp_id, cand2["experiment_id"])
        code2, _, err2 = self.submit_original_review(
            "rerun_method", cand2["experiment_id"]
        )
        self.assertEqual(0, code2, err2)
        handoff2 = persisted_result(
            state,
            "original_review",
            "test-independent-reviewer",
            index=self.workflow.block_index,
            environment=self.workflow.environment,
        )
        self.assertEqual("release", handoff2["next_stage"]["stage"], handoff2)
        self.assertIn("end this turn", handoff2["instruction"])
        self.assertIn("gnu-radio-runner_run", handoff2["instruction"])
        self.assertEqual("release", stage_context(state)["phase"])
        second_rerun_id = handoff2["artifact_refs"]["experiment_id"]

        # Output-only rename AFTER rerun_method must cleanly take `reuse` (0 simulation)
        # with eligible=True, rerun_eligible=False, and pass Runner prepare().
        def rename_after_rerun(graph):
            for asset in graph["assets"]:
                if asset["direction"] == "output":
                    p = Path(asset["path"])
                    asset["path"] = str(p.with_name(p.stem + "_after_rerun" + p.suffix))

        renamed_ir = self.edit_ir(
            rename_after_rerun,
            expected_epoch=4,
            parent_ir_id=read_object(state / "active-ir.json")["flowgraph_ir_id"],
        )
        reader3 = load_reader(
            state, "original", self.workflow.block_index, self.workflow.environment
        )
        cand3 = reader3.content["verification_candidate"]
        self.assertTrue(cand3["eligible"], cand3)
        self.assertFalse(cand3["rerun_eligible"], cand3)
        self.assertEqual(second_rerun_id, cand3["experiment_id"])
        # Mutual exclusivity still blocks rerun_method after rerun_method.
        bad_code, _, bad_err = self.submit_original_review(
            "rerun_method", cand3["experiment_id"]
        )
        self.assertEqual(2, bad_code)
        self.assertIn("reuse", bad_err)
        with patch.object(
            ExperimentRunner,
            "host_command",
            side_effect=AssertionError("reuse after rerun_method must not rerun simulation"),
        ):
            code3, _, err3 = self.submit_original_review("reuse", cand3["experiment_id"])
        self.assertEqual(0, code3, err3)
        handoff3 = persisted_result(
            state,
            "original_review",
            "test-independent-reviewer",
            index=self.workflow.block_index,
            environment=self.workflow.environment,
        )
        self.assertEqual("release", handoff3["next_stage"]["stage"], handoff3)
        reused_after_rerun_id = handoff3["artifact_refs"]["experiment_id"]
        self.assertEqual("release", stage_context(state)["phase"])
        reused_after_rerun = self.workflow.experiment()
        self.assertEqual(
            second_rerun_id,
            reused_after_rerun["artifact"]["approved_method"]["simulation_experiment_id"],
        )
        self.assertEqual(
            self.receipt["experiment_id"],
            reused_after_rerun["artifact"]["approved_method"]["source_experiment_id"],
        )
        recorded3 = recorded_results(self.workflow)
        self.assertEqual("passed", recorded3["simulation"]["outcome"])
        self.assertEqual("release", recorded3["delivery"]["route"])
        executor = FinalFlowgraphExecutor(
            state,
            state.name,
            self.workflow.block_index,
            self.workflow.environment,
            expected_epoch=5,
            expected_ir_id=renamed_ir["artifact"]["ir_id"],
            expected_experiment_id=reused_after_rerun_id,
            expected_review_id=self.workflow.experiment_review_artifact()["review_id"],
        )
        executor.prepare()

    def test_epb_graph_output_rename_is_reuse_only_not_rerun_eligible(self):
        state = self.workflow.state_dir

        def rename_outputs(graph):
            for asset in graph["assets"]:
                if asset["direction"] == "output":
                    original_path = Path(asset["path"])
                    asset["path"] = str(
                        original_path.with_name(
                            original_path.stem + "_renamed" + original_path.suffix
                        )
                    )

        self.edit_ir(rename_outputs, expected_epoch=2)
        reader = load_reader(
            state, "original", self.workflow.block_index, self.workflow.environment
        )
        cand = reader.content["verification_candidate"]
        self.assertTrue(cand["eligible"], cand)
        self.assertFalse(cand["rerun_eligible"], cand)
        code, _, err = self.submit_original_review(
            "rerun_method", cand["experiment_id"]
        )
        self.assertEqual(2, code)
        self.assertIn("reuse", err)
        code_reuse, _, err_reuse = self.submit_original_review(
            "reuse", cand["experiment_id"]
        )
        self.assertEqual(0, code_reuse, err_reuse)

    def test_non_epb_dsp_change_rejects_rerun_method(self):
        state = self.workflow.state_dir

        def change_dsp(graph):
            graph["variables"][0]["value"] = 44100

        self.edit_ir(change_dsp, expected_epoch=2)
        reader = load_reader(
            state, "original", self.workflow.block_index, self.workflow.environment
        )
        cand = reader.content["verification_candidate"]
        self.assertFalse(cand["eligible"])
        self.assertFalse(cand["rerun_eligible"])
        self.assertIn("design_diff", cand)
        code, _, err = self.submit_original_review(
            "rerun_method", cand["experiment_id"]
        )
        self.assertEqual(2, code)
        self.assertIn("revalidate", err)

    def test_failing_epb_edit_in_rerun_method_rolls_back_cleanly_to_experiment_design(self):
        state = self.workflow.state_dir

        def break_epb_gain(graph):
            for node in graph["nodes"]:
                if node["id"] == "epb_pass":
                    node["parameters"]["gain"]["value"] = 3.0

        edited = self.edit_ir(break_epb_gain, expected_epoch=2)
        reader = load_reader(
            state, "original", self.workflow.block_index, self.workflow.environment
        )
        cand = reader.content["verification_candidate"]
        self.assertTrue(cand["rerun_eligible"])
        code, _, err = self.submit_original_review(
            "rerun_method", cand["experiment_id"]
        )
        self.assertEqual(0, code, err)
        handoff = persisted_result(
            state,
            "original_review",
            "test-independent-reviewer",
            index=self.workflow.block_index,
            environment=self.workflow.environment,
        )
        self.assertEqual("experiment_design", handoff["next_stage"]["stage"], handoff)
        self.assertEqual(
            "fallback_to_experiment_design", handoff["method_rerun"]["status"]
        )
        self.assertEqual("prediction", handoff["method_rerun"]["failed_stage"])
        self.assertTrue(handoff["method_rerun"]["failed_checks"])
        # Pointers rolled back cleanly: no deadlocked execution-failure lock,
        # stage_context routes straight to experiment_design, and context shows rerun_fallback.
        self.assertEqual(
            self.receipt["experiment_id"],
            read_object(state / "dsp-experiment.json")["artifact"]["experiment_id"],
        )
        self.assertEqual("experiment_design", stage_context(state)["phase"])
        exp_ctx = self.workflow.context()
        self.assertIsNone(exp_ctx["experiment"])
        self.assertEqual(
            "prediction", exp_ctx["rerun_fallback"]["failed_stage"]
        )
        # Analyst can immediately submit a revised experiment without a wasted attribution turn.
        revised = copy.deepcopy(self.document)
        revised["flowgraph_ir_id"] = edited["artifact"]["ir_id"]
        revised["simulation_plan"]["predictions"][1]["expected"] = 0.75
        submitted = self.workflow.submit(
            revised,
            expected_epoch=3,
            expected_experiment_id=self.receipt["experiment_id"],
        )
        self.assertEqual("awaiting_independent_review", submitted["status"])
        self.assertFalse((state / "method-rerun-fallback.json").exists())

    def test_stale_method_rerun_clearance_does_not_deadlock_stage_context(self):
        from gnu_radio_review.stages import current_artifacts

        ir_id = "flowgraph-ir-" + "a" * 16
        stale_values = {
            "clearance": {
                "flowgraph_ir_id": ir_id,
                "artifact": {"clearance_id": "review-clearance-" + "2" * 16},
                "experiment_action": {
                    "decision": "revalidate",
                    "reason": "Predictions changed",
                },
            },
            "experiment": {
                "document": {"flowgraph_ir_id": ir_id},
                "artifact": {
                    "experiment_id": "dsp-experiment-" + "b" * 16,
                    "original_clearance_id": "review-clearance-" + "1" * 16,
                    "approved_method": {
                        "mode": "rerun_method",
                        "source_experiment_id": "dsp-experiment-" + "0" * 16,
                        "source_experiment_review_id": "dsp-experiment-review-" + "c" * 16,
                    },
                },
            },
            "experiment_review": {
                "review_id": "dsp-experiment-review-" + "c" * 16,
                "document": {
                    "flowgraph_ir_id": "flowgraph-ir-" + "0" * 16,
                    "experiment_id": "dsp-experiment-" + "0" * 16,
                    "verdict": "approved",
                },
            },
        }
        filtered = current_artifacts(stale_values, ir_id)
        self.assertNotIn("experiment", filtered)
        self.assertNotIn("experiment_review", filtered)
        self.assertIn("clearance", filtered)
