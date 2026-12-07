import copy
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from gnu_radio_artifacts import content_id, read_object
from gnu_radio_artifacts.attempts import ExecutionCancelled, attempt_directory
from gnu_radio_dsp_experiment import workflow as workflow_module
from gnu_radio_dsp_experiment.cli import main as experiment_cli_main
from gnu_radio_dsp_experiment.failures import current_failure
from gnu_radio_dsp_experiment.runtime import ExperimentRunner
from gnu_radio_flowgraph_ir.cli import main as ir_main
from gnu_radio_flowgraph_ir.current import task_binding, write_pointer
from gnu_radio_flowgraph_ir.paths import absolute_path
from gnu_radio_review.cli import main as review_main
from gnu_radio_review.planner_stage import persisted_result, stage_context
from gnu_radio_review.reader import load_reader
from gnu_radio_review.reads import read_report

from .review_evidence import cli_evidence_args, evidence_args
from .test_complete_experiment import complete_fixture
from .test_review import review_document
from .test_simulation import _installed_grc

EPB_PASSTHROUGH_SOURCE = (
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

SCOPE = {
    "claims": ["Magnitude conversion and frame-preserving WAV output across signal and noise cases"],
    "assumptions": ["48 kHz complex input with the declared format"],
    "limitations": ["Synthetic inputs do not establish RF performance"],
}


def _has_usable_bwrap():
    bwrap = shutil.which("bwrap")
    if not bwrap:
        return False
    return subprocess.run(
        [bwrap, "--unshare-net", "--ro-bind", "/", "/", "--", "/usr/bin/true"],
        capture_output=True,
        timeout=5,
        check=False,
    ).returncode == 0


def _case_fixture(root, *, wrong_prediction=False, edit_ir=None, extra_cases=0):
    workflow, document = complete_fixture(root, edit_ir=edit_ir)
    plan = document["simulation_plan"]
    ideal = plan["cases"][0]
    ideal["id"] = "ideal"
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
    cases = [ideal, noise]
    for index in range(extra_cases):
        extra = copy.deepcopy(ideal)
        extra["id"] = f"extra-{index + 1}"
        if wrong_prediction:
            extra["predictions"][0]["expected"] = 128
        cases.append(extra)
    plan["cases"] = cases
    return workflow, document


def _approve(workflow, document, *, expected_epoch=2):
    receipt = workflow.submit(document, expected_epoch=expected_epoch)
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
            sim = result["simulation"]
            self.assertEqual(["ideal"], sim["failed_case_ids"])
            self.assertEqual(["ideal"], [item["case_id"] for item in sim["failed_cases"]])
            self.assertEqual("prediction_mismatch", sim["failed_cases"][0]["outcome"])
            self.assertEqual(["wav_output"], sim["capture_ids"])
            self.assertEqual("ideal", sim["failed_checks"][0]["case_id"])
            self.assertEqual(0, sim["cases"][0]["exit_code"])
            self.assertNotIn("exit_code", sim["cases"][1])
            report = workflow.run_get()
            self.assertEqual("prediction_mismatch", report["outcome"])
            self.assertEqual(["prediction_mismatch", "passed"],
                             [case["report"]["outcome"] for case in report["cases"]])
            self.assertEqual(["ideal"], [check["case_id"] for check in report["prediction_checks"]
                                         if not check["passed"]])
            planner_view = read_report(
                workflow.state_dir, "s1", "gnu-radio-block-planner", report
            )["content"]["report"]
            self.assertEqual(0, planner_view["cases"][0]["exit_code"])
            self.assertNotIn("exit_code", planner_view["cases"][1])
            self.assertFalse((workflow.experiment_directory(workflow.experiment()) / "delivery.json").exists())

    def test_second_case_measurement_failure_reports_case_diagnostic(self):
        with tempfile.TemporaryDirectory() as tmp:
            workflow, document = _case_fixture(Path(tmp))
            source = document["simulation_plan"]["measurement_program"]["source"]
            document["simulation_plan"]["measurement_program"]["source"] = source.replace(
                " return {'wav_output':",
                " mean=sum(values)/len(values)/32768\n"
                " if mean < 0.1:\n"
                "  raise RuntimeError('noise case measurement failed')\n"
                " return {'wav_output':",
            )
            _approve(workflow, document)
            result = workflow.execute()
            self.assertEqual("needs_attribution", result["route"])
            self.assertEqual("dsp_runtime", result["stage"])
            sim = result["simulation"]
            self.assertEqual("measurement_failed", sim["outcome"])
            self.assertEqual(["noise-only"], sim["failed_case_ids"])
            self.assertEqual(["noise-only"], [item["case_id"] for item in sim["failed_cases"]])
            self.assertIn("noise case measurement failed", sim["failed_cases"][0]["measurement_error"])
            self.assertIn("noise case measurement failed", sim["cases"][1]["measurement_error"])
            self.assertNotIn("measurement_error", sim["cases"][0])
            self.assertEqual(["wav_output"], sim["capture_ids"])
            failure = current_failure(workflow.state_dir)
            self.assertIsNotNone(failure)
            self.assertEqual(["noise-only"], failure["diagnostic"]["failed_case_ids"])
            planner_view = read_report(
                workflow.state_dir, "s1", "gnu-radio-block-planner", workflow.run_get()
            )["content"]["report"]
            self.assertIn("noise case measurement failed", planner_view["cases"][1]["measurement_error"])
            self.assertNotIn("measurement_error", planner_view["cases"][0])

    def test_unique_ids_predictions_and_cross_case_input_contracts_are_validated(self):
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
            cases[1]["predictions"][0]["asset_id"] = "wav_output"
            cases[1]["fixtures"][0]["sample_format"] = "f32_le"
            with self.assertRaisesRegex(ValueError, "fixture sample format for each input must be the same in all cases"):
                workflow.submit(document, expected_epoch=2)
            cases[1]["fixtures"][0]["sample_format"] = "cf32_le"
            cases[1]["fixtures"][0]["sample_rate_hz"] = 96000
            with self.assertRaisesRegex(ValueError, "fixture sample rate for each input must be the same in all cases"):
                workflow.submit(document, expected_epoch=2)

    def test_cancelled_case_stops_remaining_cases_without_blocking_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            workflow, document = _case_fixture(Path(tmp), extra_cases=1)
            receipt = _approve(workflow, document)
            workflow.generate()
            workflow.compile()
            real_process_result = workflow_module.process_result
            real_measure_program = workflow_module.measure_program
            calls = []

            def cancel_second_case(*args, **kwargs):
                calls.append(len(calls) + 1)
                if len(calls) == 2:
                    return {
                        "exit_code": 130,
                        "timed_out": False,
                        "stdout": "noise partial stdout\n",
                        "stderr": "cancelled by user\n",
                        "log_truncated": False,
                        "failure_kind": "cancelled",
                    }
                return real_process_result(*args, **kwargs)

            with (
                patch.object(workflow_module, "process_result", side_effect=cancel_second_case),
                patch.object(workflow_module, "measure_program", side_effect=real_measure_program) as measure_spy,
            ):
                with self.assertRaises(ExecutionCancelled) as raised:
                    workflow.run()
            self.assertNotIsInstance(raised.exception, OSError)
            self.assertEqual(2, len(calls))
            self.assertEqual(1, measure_spy.call_count)
            details = raised.exception.details
            self.assertEqual("cancelled", details["failure_kind"])
            self.assertEqual("noise-only", details["case_id"])
            self.assertEqual(["ideal"], details["completed_case_ids"])
            self.assertEqual(["extra-1"], details["remaining_case_ids"])

            stage = workflow.state_dir / "dsp-experiments" / receipt["experiment_id"] / "simulation"
            self.assertFalse((stage / "report.json").exists())
            marker = read_object(stage / "attempts" / f"{details['attempt_id']}.lifecycle.json")
            self.assertEqual("cancelled", marker["status"])
            self.assertEqual("noise-only", marker["case_id"])
            self.assertEqual(["ideal"], marker["completed_case_ids"])
            self.assertEqual(["extra-1"], marker["remaining_case_ids"])

            preserved = Path(details["diagnostic_directory"])
            combined_log = (preserved / "runtime.log").read_text(encoding="utf-8")
            self.assertIn("=== ideal ===", combined_log)
            self.assertIn("=== noise-only ===", combined_log)
            self.assertIn("cancelled by user", combined_log)
            self.assertTrue((preserved / "cases" / "ideal" / "runtime.log").is_file())
            self.assertTrue((preserved / "cases" / "noise-only" / "runtime.log").is_file())
            self.assertFalse((preserved / "cases" / "extra-1").exists())
            self.assertFalse((preserved / "cases" / "ideal" / "inputs").exists())
            self.assertFalse((preserved / "cases" / "noise-only" / "inputs").exists())
            # Cancellation must not persist a blocking execution-failure stop.
            self.assertIsNone(current_failure(workflow.state_dir))

            # CLI reports interrupted cancellation with exit code 130 and structured JSON.
            review_id = workflow.experiment_review_artifact()["review_id"]
            out, err = io.StringIO(), io.StringIO()
            with (
                patch.object(
                    workflow_module,
                    "process_result",
                    return_value={
                        "exit_code": 143,
                        "timed_out": False,
                        "stdout": "",
                        "stderr": "terminated\n",
                        "log_truncated": False,
                        "failure_kind": "interrupted",
                    },
                ),
                redirect_stdout(out),
                redirect_stderr(err),
            ):
                code = experiment_cli_main([
                    "run",
                    "--state-dir", str(workflow.state_dir),
                    "--task-id", workflow.task_id,
                    "--index", str(workflow.block_index),
                    "--environment", str(workflow.environment),
                    "--expected-epoch", "2",
                    "--expect-ir-id", document["flowgraph_ir_id"],
                    "--expect-experiment-id", receipt["experiment_id"],
                    "--expect-review-id", review_id,
                ])
            self.assertEqual(130, code)
            cli_payload = json.loads(err.getvalue())
            self.assertEqual("ExecutionCancelled", cli_payload["error"])
            self.assertEqual("interrupted", cli_payload["failure_kind"])
            self.assertEqual("ideal", cli_payload["case_id"])
            self.assertEqual(["noise-only", "extra-1"], cli_payload["remaining_case_ids"])
            self.assertIsNone(current_failure(workflow.state_dir))

            # Retrying afterwards succeeds cleanly across all 3 cases.
            recovered = workflow.run()
            self.assertEqual("passed", recovered["outcome"])
            self.assertEqual(["ideal", "noise-only", "extra-1"], [c["id"] for c in recovered["cases"]])

    def test_epb_multi_case_bubblewrap_reuse_and_rerun_method_fallback(self):
        if not _has_usable_bwrap():
            self.skipTest("requires usable Bubblewrap namespaces")

        def add_epb(ir):
            ir["nodes"].append({
                "id": "epb_pass",
                "block_id": "epy_block",
                "description": "Metadata-tagged passthrough EPB",
                "parameters": {
                    "label": {"kind": "literal", "value_type": "string", "value": "run1"},
                    "gain": {"kind": "literal", "value_type": "number", "value": 1.0},
                },
                "embedded_python": {
                    "source": EPB_PASSTHROUGH_SOURCE,
                    "inputs": [{"id": "0", "domain": "stream", "dtype": "float", "vlen": 1}],
                    "outputs": [{"id": "0", "domain": "stream", "dtype": "float", "vlen": 1}],
                },
            })
            for conn in ir["connections"]:
                if conn["to"]["node"] == "sink":
                    conn["to"] = {"node": "epb_pass", "port": "0"}
            ir["connections"].append({
                "from": {"node": "epb_pass", "port": "0"},
                "to": {"node": "sink", "port": "0"},
            })

        with tempfile.TemporaryDirectory() as tmp:
            workflow, document = _case_fixture(Path(tmp), edit_ir=add_epb)
            state = workflow.state_dir
            for node in document["simulation_flowgraph"]["nodes"]:
                if node["id"] == "epb_pass":
                    node.pop("embedded_python", None)
                    node["parameters"] = {}
                    node["original_epb"] = "epb_pass"
            document["verification_scope"] = copy.deepcopy(SCOPE)
            initial_receipt = _approve(workflow, document)
            exec_result = workflow.execute()
            self.assertEqual("passed", exec_result["simulation"]["outcome"], exec_result)
            report = workflow.run_get()
            self.assertEqual("bubblewrap", report["runtime"]["execution_mode"])
            self.assertEqual(
                ["bubblewrap", "bubblewrap"],
                [case["report"]["runtime"]["execution_mode"] for case in report["cases"]],
            )
            self.assertEqual(["ideal", "noise-only"], [case["id"] for case in report["cases"]])
            self.assertNotEqual(
                report["cases"][0]["report"]["outputs"][0]["sha256"],
                report["cases"][1]["report"]["outputs"][0]["sha256"],
            )
            workflow.report({
                "schema_version": "dsp-analysis/v1",
                "route": "release",
                "stage": "delivery",
                "summary": "EPB passthrough verified across ideal and noise-only cases",
                "evidence": [report["report_id"]],
                "self_check": ["Observed values came from isolated per-case WAV captures"],
                "remaining_uncertainty": ["Synthetic signal and noise cases only"],
            })

            def edit_ir(change):
                raw = read_object(state / "flowgraph-ir.json")
                parent_id = raw["artifact"]["ir_id"]
                raw.pop("artifact")
                raw["lineage"] = {"parent_flowgraph_ir_id": parent_id}
                change(raw)
                epoch = task_binding(state)["epoch"]
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = ir_main([
                        "--state-dir", str(state),
                        "--index", str(workflow.block_index),
                        "--environment", str(workflow.environment),
                        "--expected-epoch", str(epoch),
                        "--document", json.dumps(raw),
                    ])
                self.assertEqual(0, code, err.getvalue())
                return read_object(state / "flowgraph-ir.json")

            def submit_original_review(decision, experiment_id):
                original = read_object(state / "flowgraph-ir.json")
                draft = review_document(original["artifact"]["ir_id"])
                draft.update(
                    verdict="plausible",
                    contradictions=[],
                    questions=[],
                    provenance=original["provenance"],
                    experiment_action={
                        "decision": decision,
                        "experiment_id": experiment_id,
                        "reason": "Checked design_diff against approved multi-case method",
                    },
                )
                args = cli_evidence_args(state, workflow.block_index, workflow.environment)
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = review_main([
                        "submit",
                        "--state-dir", str(state),
                        "--index", str(workflow.block_index),
                        "--environment", str(workflow.environment),
                        "--document", json.dumps(draft),
                        *args,
                    ])
                self.assertEqual(0, code, err.getvalue())

            # 1. Multi-case reuse: renaming the final output file releases without re-running simulation.
            def rename_output(graph):
                for asset in graph["assets"]:
                    if asset["direction"] == "output":
                        path = Path(asset["path"])
                        asset["path"] = str(path.with_name(path.stem + "_reused" + path.suffix))

            edit_ir(rename_output)
            cand_reuse = load_reader(
                state, "original", workflow.block_index, workflow.environment
            ).content["verification_candidate"]
            self.assertTrue(cand_reuse["eligible"], cand_reuse)
            self.assertFalse(cand_reuse["rerun_eligible"], cand_reuse)
            self.assertEqual({"ideal", "noise-only"}, {p["case_id"] for p in cand_reuse["predictions"]})
            with patch.object(
                ExperimentRunner,
                "host_command",
                side_effect=AssertionError("reuse must not re-execute multi-case simulation"),
            ):
                submit_original_review("reuse", cand_reuse["experiment_id"])
                handoff_reuse = persisted_result(
                    state, "original_review", "test-independent-reviewer",
                    index=workflow.block_index, environment=workflow.environment,
                )
            self.assertEqual("release", handoff_reuse["next_stage"]["stage"], handoff_reuse)
            self.assertEqual("release", stage_context(state)["phase"])
            self.assertEqual(["ideal", "noise-only"], [c["id"] for c in workflow.run_get()["cases"]])

            # 2. Multi-case rerun_method: benign EPB edit re-executes both cases in bubblewrap and releases.
            def edit_epb_comment(graph):
                for node in graph["nodes"]:
                    if node["id"] == "epb_pass":
                        node["parameters"]["label"]["value"] = "run2"
                        node["embedded_python"]["source"] = node["embedded_python"]["source"].replace(
                            "# label note: initial", "# label note: run2"
                        )

            edit_ir(edit_epb_comment)
            cand_rerun = load_reader(
                state, "original", workflow.block_index, workflow.environment
            ).content["verification_candidate"]
            self.assertFalse(cand_rerun["eligible"])
            self.assertTrue(cand_rerun["rerun_eligible"], cand_rerun)
            self.assertEqual(4, len(cand_rerun["predictions"]))
            self.assertEqual({"ideal", "noise-only"}, {p["case_id"] for p in cand_rerun["predictions"]})
            submit_original_review("rerun_method", cand_rerun["experiment_id"])

            # 2a. Cancellation during rerun_method rolls back pointers without writing a fallback file.
            prior_exp_id = read_object(state / "dsp-experiment.json")["artifact"]["experiment_id"]
            real_process_result = workflow_module.process_result
            call_count = 0

            def cancel_rerun_second_case(*args, **kwargs):
                nonlocal call_count
                if args and args[0] is ExperimentRunner.command:
                    call_count += 1
                    if call_count == 2:
                        return {
                            "exit_code": 130,
                            "timed_out": False,
                            "stdout": "",
                            "stderr": "cancelled during rerun\n",
                            "log_truncated": False,
                            "failure_kind": "cancelled",
                        }
                return real_process_result(*args, **kwargs)

            with patch.object(workflow_module, "process_result", side_effect=cancel_rerun_second_case):
                with self.assertRaises(ExecutionCancelled) as rerun_cancelled:
                    persisted_result(
                        state, "original_review", "test-independent-reviewer",
                        index=workflow.block_index, environment=workflow.environment,
                    )
            self.assertEqual(2, call_count)
            self.assertEqual("noise-only", rerun_cancelled.exception.details["case_id"])
            self.assertEqual(["ideal"], rerun_cancelled.exception.details["completed_case_ids"])
            self.assertEqual(
                prior_exp_id,
                read_object(state / "dsp-experiment.json")["artifact"]["experiment_id"],
            )
            self.assertFalse((state / "method-rerun-fallback.json").exists())
            self.assertIsNone(current_failure(state))

            # 2b. Re-running persisted_result cleanly completes the multi-case rerun and releases.
            handoff_rerun = persisted_result(
                state, "original_review", "test-independent-reviewer",
                index=workflow.block_index, environment=workflow.environment,
            )
            self.assertEqual("release", handoff_rerun["next_stage"]["stage"], handoff_rerun)
            self.assertEqual("passed", handoff_rerun["delivery"]["simulation"])
            rerun_report = workflow.run_get()
            self.assertEqual("bubblewrap", rerun_report["runtime"]["execution_mode"])
            self.assertEqual(["ideal", "noise-only"], [c["id"] for c in rerun_report["cases"]])
            self.assertNotEqual(initial_receipt["experiment_id"], rerun_report["experiment_id"])

            # 3. Multi-case rerun_method single-case failure fallback reports exact failing case_id.
            def break_ideal_only(graph):
                for node in graph["nodes"]:
                    if node["id"] == "epb_pass":
                        node["parameters"]["gain"]["value"] = 1.1

            edit_ir(break_ideal_only)
            cand_fail = load_reader(
                state, "original", workflow.block_index, workflow.environment
            ).content["verification_candidate"]
            self.assertTrue(cand_fail["rerun_eligible"], cand_fail)
            submit_original_review("rerun_method", cand_fail["experiment_id"])
            handoff_fail = persisted_result(
                state, "original_review", "test-independent-reviewer",
                index=workflow.block_index, environment=workflow.environment,
            )
            self.assertEqual("experiment_design", handoff_fail["next_stage"]["stage"], handoff_fail)
            fallback = handoff_fail["method_rerun"]
            self.assertEqual("fallback_to_experiment_design", fallback["status"])
            self.assertEqual("prediction", fallback["failed_stage"])
            self.assertEqual(["ideal"], fallback["failed_case_ids"])
            self.assertEqual(["ideal"], [c["case_id"] for c in fallback["failed_cases"]])
            self.assertEqual("ideal", fallback["failed_checks"][0]["case_id"])
            self.assertEqual(0.0001, fallback["failed_checks"][0]["abs_tolerance"])
            self.assertIn("ideal", fallback["reason"])
            self.assertEqual("experiment_design", stage_context(state)["phase"])
