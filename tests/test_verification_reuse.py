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
    current_application,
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

    def original_review(self, decision):
        original = read_object(self.workflow.state_dir / "flowgraph-ir.json")
        draft = review_document(original["artifact"]["ir_id"])
        draft.update(
            verdict="plausible",
            contradictions=[],
            questions=[],
            provenance=original["provenance"],
            experiment_action={
                "decision": decision,
                "experiment_id": self.receipt["experiment_id"],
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
        prior_analysis = (state / "dsp-analysis.json").read_bytes()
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
        self.assertEqual(prior_analysis, (state / "dsp-analysis.json").read_bytes())
        self.assertEqual(self.source, self.workflow.run_get())
        delivery = read_object(
            self.workflow.experiment_directory(self.workflow.experiment())
            / "delivery.json"
        )
        self.assertEqual(original["artifact"]["ir_id"], delivery["flowgraph_ir_id"])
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
        self.assertEqual("compiled", handoff["delivery"]["compile"])
        from gnu_radio_web.recorded import results

        self.assertIsNotNone(results(self.workflow)["delivery"])
        executor = FinalFlowgraphExecutor(
            state,
            state.name,
            self.workflow.block_index,
            self.workflow.environment,
            expected_epoch=3,
            expected_ir_id=original["artifact"]["ir_id"],
            expected_experiment_id=self.receipt["experiment_id"],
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
                    self.receipt["experiment_id"],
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
                    self.receipt["experiment_id"],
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
        with self.assertRaisesRegex(ValueError, "cannot release"):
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
            self.workflow.experiment_directory(self.workflow.experiment())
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
        self.assertIsNone(delivery["verification_reuse"]["source_analysis_id"])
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

        original = self.edit(rename_output)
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
        draft["simulation_plan"]["fixtures"][0]["amplitude"] = 0.5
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
        with self.assertRaisesRegex(ValueError, "changed captured output"):
            self.workflow.execute()
        self.assertEqual(before, source.read_bytes())


class ScopeDependencyTests(unittest.TestCase):
    def test_new_original_approval_is_not_inferred_from_matching_ir_and_epoch(self):
        from types import SimpleNamespace

        binding = {"session_id": "s", "task_id": "t", "epoch": 2}
        artifact = {
            "document": {"flowgraph_ir_id": "ir", "simulation_plan": {}},
            "artifact": {"task_binding": binding, "original_clearance_id": "previous"},
        }
        clearance = {
            "artifact": {"clearance_id": "current"},
            "experiment_action": {"decision": "revalidate"},
        }
        with (
            patch(
                "gnu_radio_dsp_experiment.verification.task_binding",
                return_value=binding,
            ),
            self.assertRaisesRegex(RevalidationRequired, "explicitly approve"),
        ):
            current_application(
                SimpleNamespace(state_dir=Path("/unused")),
                artifact,
                {"artifact": {"ir_id": "ir"}},
                clearance,
            )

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

    def test_deleted_input_asset_invalidates_verification_subject(self):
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
                before = subject(graph, SCOPE, {"blocks": []}, {}, {})
                asset_file.unlink()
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
