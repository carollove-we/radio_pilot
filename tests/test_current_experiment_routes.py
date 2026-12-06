import contextlib
import copy
import io
import tempfile
import unittest
from pathlib import Path

from gnu_radio_artifact_schema import validate_dsp_experiment
from gnu_radio_artifacts import read_object
from gnu_radio_dsp_experiment.cli import main as experiment_cli
from gnu_radio_flowgraph_ir.current import write_pointer
from gnu_radio_review.planner_stage import stage_context
from gnu_radio_review.reader import load_reader

from .test_complete_experiment import complete_fixture
from .test_simulation import _installed_grc


@unittest.skipUnless(_installed_grc(), "requires installed GNU Radio")
class CurrentExperimentRouteTests(unittest.TestCase):
    def test_only_complete_v3_documents_are_accepted(self):
        with tempfile.TemporaryDirectory() as folder:
            workflow, document = complete_fixture(Path(folder))
            validate_dsp_experiment(document)
            for version in ("v1", "v2"):
                with self.subTest(version=version):
                    old = copy.deepcopy(document)
                    old["schema_version"] = "dsp-experiment/" + version
                    with self.assertRaises(ValueError):
                        validate_dsp_experiment(old)
            with self.assertRaisesRegex(ValueError, "scope"):
                load_reader(
                    workflow.state_dir,
                    "core",
                    workflow.block_index,
                    workflow.environment,
                )

    def test_submission_requires_cases_and_existing_records_keep_their_shape(self):
        with tempfile.TemporaryDirectory() as folder:
            workflow, document = complete_fixture(Path(folder))
            legacy = copy.deepcopy(document)
            legacy_plan = legacy["simulation_plan"]
            case, = legacy_plan.pop("cases")
            legacy_plan.update(fixtures=case["fixtures"], predictions=case["predictions"])
            before_validation = copy.deepcopy(legacy)

            validate_dsp_experiment(legacy, allow_legacy=True)
            self.assertEqual(before_validation, legacy)
            with self.assertRaisesRegex(ValueError, "fixtures.*predictions"):
                workflow.submit(legacy, expected_epoch=2)
            missing = copy.deepcopy(document)
            del missing["simulation_plan"]["cases"]
            with self.assertRaisesRegex(ValueError, "cases"):
                workflow.submit(missing, expected_epoch=2)

            mixed = copy.deepcopy(document)
            mixed["simulation_plan"]["fixtures"] = case["fixtures"]
            with self.assertRaisesRegex(ValueError, "fixtures"):
                workflow.submit(mixed, expected_epoch=2)

            retired_option = copy.deepcopy(document)
            retired_option["simulation_plan"]["fresh_execution_required"] = True
            validate_dsp_experiment(retired_option, allow_legacy=True)
            self.assertTrue(retired_option["simulation_plan"]["fresh_execution_required"])
            with self.assertRaisesRegex(ValueError, "fresh_execution_required"):
                workflow.submit(retired_option, expected_epoch=2)

            empty = copy.deepcopy(document)
            empty["simulation_plan"]["cases"] = []
            with self.assertRaisesRegex(ValueError, "simulation_plan.cases"):
                workflow.submit(empty, expected_epoch=2)

            receipt = workflow.submit(document, expected_epoch=2)
            self.assertEqual(receipt["experiment_id"], workflow.experiment()["artifact"]["experiment_id"])
            self.assertEqual(["tone"], [case["id"] for case in
                                       workflow.experiment()["document"]["simulation_plan"]["cases"]])

    def test_retired_capture_reassessment_returns_to_experiment_design(self):
        with tempfile.TemporaryDirectory() as folder:
            workflow, document = complete_fixture(Path(folder))
            original = workflow.submit(document, expected_epoch=2)
            pointer = workflow.state_dir / "dsp-experiment.json"
            recorded = read_object(pointer)
            recorded["artifact"]["execution_source"] = {"experiment_id": "dsp-experiment-" + "a" * 16}
            write_pointer(pointer, recorded)
            write_pointer(workflow.state_dir / "dsp-experiment-review.json", {
                "document": {"verdict": "approved", "experiment_id": original["experiment_id"]},
            })
            write_pointer(workflow.experiment_directory(recorded) / "execution-failure.json", {
                "failure_id": "a-retired-failure",
            })

            status = stage_context(workflow.state_dir)
            self.assertEqual("experiment_design", status["phase"])
            self.assertEqual(original["experiment_id"], status["retained_experiment_id"])
            context = workflow.recorded_context()
            self.assertIsNone(context["experiment"])
            self.assertIn("retired capture reassessment", context["retained_reason"])

            replacement = workflow.submit(
                document, expected_epoch=2, expected_experiment_id=original["experiment_id"],
            )
            self.assertNotEqual(original["experiment_id"], replacement["experiment_id"])
            self.assertEqual("experiment_review", stage_context(workflow.state_dir)["phase"])

    def test_removed_core_action_is_rejected_at_the_cli_boundary(self):
        with (
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as raised,
        ):
            experiment_cli(
                [
                    "core-submit",
                    "--state-dir",
                    "/tmp/unused",
                    "--task-id",
                    "task-1234567890abcdef",
                ]
            )
        self.assertEqual(2, raised.exception.code)
