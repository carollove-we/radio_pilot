import copy
import tempfile
import unittest
from pathlib import Path

from gnu_radio_artifacts import content_id
from gnu_radio_artifacts.attempts import attempt_directory
from gnu_radio_flowgraph_ir.paths import absolute_path
from gnu_radio_flowgraph_ir.current import write_pointer

from .review_evidence import evidence_args
from .test_complete_experiment import complete_fixture
from .test_simulation import _installed_grc


def _case_fixture(root, *, wrong_prediction=False):
    workflow, document = complete_fixture(root)
    plan = document["simulation_plan"]
    ideal = {"id": "ideal", "fixtures": plan.pop("fixtures"), "predictions": plan.pop("predictions")}
    noise = copy.deepcopy(ideal)
    noise["id"] = "noise-only"
    fixture = noise["fixtures"][0]
    fixture.update(seed=42, output="noise", nodes=[
        {"id": "noise", "op": "noise", "args": {"count": 128, "std": 0.02}}
    ])
    noise["predictions"][1].update(expected=0.023, abs_tolerance=0.01,
                                  derivation="Mean magnitude of seeded complex Gaussian noise.")
    if wrong_prediction:
        ideal["predictions"][0]["expected"] = 129
    plan["cases"] = [ideal, noise]
    return workflow, document


def _approve(workflow, document):
    receipt = workflow.submit(document, expected_epoch=2)
    workflow.review(
        {"schema_version": "dsp-experiment-review/v1", "flowgraph_ir_id": document["flowgraph_ir_id"],
         "experiment_id": receipt["experiment_id"], "verdict": "approved",
         "summary": "Reviewed the ideal signal and noise cases", "findings": []},
        **evidence_args(workflow, "experiment"),
    )
    return receipt


@unittest.skipUnless(_installed_grc(), "requires installed GNU Radio")
class ExperimentCasesTests(unittest.TestCase):
    def test_one_compilation_runs_both_fixtures_and_requires_complete_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            workflow, document = _case_fixture(Path(tmp))
            receipt = _approve(workflow, document)
            self.assertEqual({"ideal", "noise-only"}, set(workflow.context()["fixture_contract"]["analysis"]))
            simulation = workflow.execute()["simulation"]
            self.assertEqual("passed", simulation["outcome"])
            self.assertEqual({"passed": 4, "total": 4}, simulation["predictions"])
            report = workflow.run_get()
            ideal, noise = [case["report"] for case in report["cases"]]
            self.assertEqual(ideal["compile_report_id"], noise["compile_report_id"])
            self.assertNotEqual(ideal["inputs"][0]["sha256"], noise["inputs"][0]["sha256"])
            self.assertNotEqual(ideal["outputs"][0]["sha256"], noise["outputs"][0]["sha256"])
            for result in (ideal, noise):
                self.assertTrue(absolute_path(result["outputs"][0]["artifact"]).is_file())
            self.assertEqual("release", workflow.finalize()["route"])

            stage = workflow.state_dir / "dsp-experiments" / receipt["experiment_id"] / "simulation"
            destination = attempt_directory(stage, report)
            tampered = copy.deepcopy(report)
            tampered["cases"].pop()
            del tampered["report_id"]
            tampered["report_id"] = content_id("dsp-simulation-report", tampered)
            write_pointer(stage / "report.json", tampered)
            write_pointer(destination / "report.json", tampered)
            with self.assertRaisesRegex(ValueError, "exactly the approved cases"):
                workflow.run_get()
            write_pointer(stage / "report.json", report)
            write_pointer(destination / "report.json", report)
            (destination / "cases/noise-only/runtime.log").write_text("modified")
            with self.assertRaisesRegex(ValueError, "report was modified"):
                workflow.run_get()

    def test_a_failed_case_blocks_delivery_after_remaining_cases_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            workflow, document = _case_fixture(Path(tmp), wrong_prediction=True)
            _approve(workflow, document)
            result = workflow.execute()
            self.assertEqual("needs_attribution", result["route"])
            report = workflow.run_get()
            self.assertEqual("prediction_mismatch", report["outcome"])
            self.assertEqual(["prediction_mismatch", "passed"],
                             [case["report"]["outcome"] for case in report["cases"]])
            self.assertEqual(["ideal"], [check["case_id"] for check in report["prediction_checks"]
                                         if not check["passed"]])
            self.assertFalse((workflow.experiment_directory(workflow.experiment()) / "delivery.json").exists())

    def test_unique_ids_and_complete_predictions_are_required_before_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            workflow, document = _case_fixture(Path(tmp))
            cases = document["simulation_plan"]["cases"]
            cases[1]["id"] = cases[0]["id"]
            with self.assertRaisesRegex(ValueError, "case IDs must be unique"):
                workflow.submit(document, expected_epoch=2)
            cases[1]["id"] = "noise-only"
            cases[1]["predictions"][0]["asset_id"] = "unknown"
            with self.assertRaisesRegex(ValueError, "case noise-only: prediction names an unknown output"):
                workflow.submit(document, expected_epoch=2)
