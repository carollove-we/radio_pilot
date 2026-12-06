import contextlib
import copy
import io
import tempfile
import unittest
from pathlib import Path

from gnu_radio_artifact_schema import validate_dsp_experiment
from gnu_radio_dsp_experiment.cli import main as experiment_cli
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

    def test_submission_requires_cases_and_rejects_retired_fields(self):
        with tempfile.TemporaryDirectory() as folder:
            workflow, document = complete_fixture(Path(folder))
            legacy = copy.deepcopy(document)
            legacy_plan = legacy["simulation_plan"]
            case, = legacy_plan.pop("cases")
            legacy_plan.update(fixtures=case["fixtures"], predictions=case["predictions"])

            with self.assertRaisesRegex(ValueError, "fixtures.*predictions|cases"):
                validate_dsp_experiment(legacy)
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
            with self.assertRaisesRegex(ValueError, "fresh_execution_required"):
                validate_dsp_experiment(retired_option)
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
