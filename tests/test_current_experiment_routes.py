import contextlib
import copy
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from gnu_radio_artifact_schema import validate_dsp_experiment
from gnu_radio_artifacts import read_object
from gnu_radio_artifacts.storage import write_pointer
from gnu_radio_dsp_experiment.cli import main as experiment_cli
from gnu_radio_review.planner_stage import stage_context
from gnu_radio_review.reader import load_reader
from gnu_radio_web.activity import ActivityEvidence
from gnu_radio_web.artifacts import Artifacts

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

    def test_retired_record_returns_to_experiment_design_and_can_be_replaced(self):
        for retired in ("plan_fields", "reassessment"):
            with self.subTest(retired=retired), tempfile.TemporaryDirectory() as folder:
                workflow, document = complete_fixture(Path(folder))
                original = workflow.submit(document, expected_epoch=2)
                state = workflow.state_dir
                pointer = state / "dsp-experiment.json"
                recorded = read_object(pointer)
                if retired == "plan_fields":
                    plan = recorded["document"]["simulation_plan"]
                    case, = plan.pop("cases")
                    plan.update(fixtures=case["fixtures"], predictions=case["predictions"])
                else:
                    recorded["artifact"]["execution_source"] = {"experiment_id": original["experiment_id"]}
                write_pointer(pointer, recorded)
                write_pointer(state / "dsp-experiment-review.json", {
                    "document": {"verdict": "approved", "experiment_id": original["experiment_id"]},
                })

                context = stage_context(state)
                self.assertEqual("experiment_design", context["phase"])
                self.assertEqual(original["experiment_id"], context["retained_experiment_id"])
                self.assertNotIn("experiment_id", context["artifact_refs"])
                reader = load_reader(state, "experiment", workflow.block_index, workflow.environment)
                self.assertIsNone(reader.content["experiment"])
                self.assertIn("simulation_plan.cases", reader.content["retained_reason"])
                self.assertEqual(original["experiment_id"], reader.content["retained_experiment_id"])

                activity = ActivityEvidence(Artifacts(SimpleNamespace(runs=state.parent)))
                records = dict(activity.collect(state.name))
                self.assertNotIn(f"artifact:{original['experiment_id']}", records)
                self.assertNotIn("dsp-experiment.json", {item["path"] for item in activity.diagnostics[state.name]})
                self.assertEqual(recorded, read_object(pointer))

                replacement = workflow.submit(
                    document, expected_epoch=2, expected_experiment_id=original["experiment_id"],
                )
                self.assertNotEqual(original["experiment_id"], replacement["experiment_id"])
                self.assertEqual("experiment_review", stage_context(state)["phase"])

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
