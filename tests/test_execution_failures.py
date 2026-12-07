"""Generation failures must remain diagnosable and stop cross-tool retries."""

import shutil
import tempfile
import unittest
import copy
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from gnu_radio_artifacts import read_object
from gnu_radio_dsp_experiment import DspExperimentWorkflow
from gnu_radio_dsp_experiment.failures import current_failure
from gnu_radio_grc.emitter import GrcEmitter
from gnu_radio_flowgraph_ir.cli import main as ir_cli
from gnu_radio_review.planner_stage import require_tool_prerequisites, stage_context
from gnu_radio_review.reader import main as context_cli
from gnu_radio_review.reads import load_item
from gnu_radio_review.workflow_control import resume

from .review_evidence import evidence_args
from .test_complete_experiment import complete_fixture
from .test_embedded_python import embedded_magnitude
from .test_simulation import _installed_grc


def constructor_writer(document):
    embedded_magnitude(document)
    node = document["nodes"][1]
    node["parameters"] = {"file": {"kind": "asset_ref", "asset_id": "metadata"}}
    node["embedded_python"]["source"] = node["embedded_python"]["source"].replace(
        "def __init__(self):", "def __init__(self, file='trace.json'):"
    ).replace(
        "out_sig=[np.float32])", "out_sig=[np.float32])\n        self._write_metadata(file)"
    ) + """
    def _write_metadata(self, file):
        with open(file, 'w') as stream:
            stream.write('{}')
"""
    document["assets"].append({
        "id": "metadata", "kind": "file", "direction": "output", "format": "json",
        "path": str(Path(document["assets"][1]["path"]).with_suffix(".json")),
    })


def approve(workflow, document, receipt):
    workflow.review({
        "schema_version": "dsp-experiment-review/v1", "verdict": "approved",
        "flowgraph_ir_id": document["flowgraph_ir_id"], "experiment_id": receipt["experiment_id"],
        "summary": "Review fixture and capture contracts", "findings": [],
    }, **evidence_args(workflow, "experiment"))


def analysis(route):
    return {
        "schema_version": "dsp-analysis/v1", "route": route, "stage": "dsp_compile",
        "summary": "Generation failed before any compile or runtime evidence",
        "evidence": ["generation diagnostic"],
        "self_check": ["Checked the failed operation and original EPB source"],
        "remaining_uncertainty": ["No DSP observations were produced"],
    }


@unittest.skipUnless(_installed_grc(), "requires installed GNU Radio")
class ExecutionFailureTests(unittest.TestCase):
    def test_constructor_fault_persists_and_routes_directly_to_planner(self):
        with tempfile.TemporaryDirectory() as temporary:
            workflow, document = complete_fixture(Path(temporary), edit_ir=constructor_writer)
            graph = document["simulation_flowgraph"]
            node = graph["nodes"][1]
            node.pop("embedded_python")
            node.update(parameters={}, original_epb="envelope")
            graph["assets"][-1]["path"] = "captures/metadata.json"
            plan = document["simulation_plan"]
            plan["measurement_program"]["outputs"].append({
                "asset_id": "metadata", "metrics": [{"name": "bytes", "value_type": "integer"}],
            })
            plan["cases"][0]["predictions"].append({
                "asset_id": "metadata", "metric": "bytes", "value_type": "integer", "expected": 2,
                "derivation": "The metadata object is an empty JSON object.",
            })
            receipt = workflow.submit(document, expected_epoch=2)
            approve(workflow, document, receipt)
            with self.assertRaises(ValueError) as raised:
                workflow.execute()
            detail = raised.exception.details
            self.assertEqual("EPB_CONSTRUCTOR_IO", detail["failure_code"])
            self.assertEqual("envelope", detail["node_id"])
            self.assertEqual(["revise_planner"], detail["allowed_routes"])
            self.assertEqual([], detail["available_reports"])
            self.assertTrue(Path(detail["traceback_path"]).is_file())
            self.assertTrue(list(Path(detail["diagnostic_directory"]).glob("process-stderr.log")))
            failure_id = detail["failure_id"]
            self.assertEqual(failure_id, detail["read_with"]["artifact_id"])
            evidence = load_item(workflow.state_dir, failure_id)
            self.assertEqual("epb_inspect", evidence["operation"])
            self.assertIn("EPB_CONSTRUCTOR_IO", Path(detail["diagnostic_directory"]).joinpath(
                workflow.task_id + ".failure.json").read_text())

            # A fresh workflow instance still sees the same persistent stop.
            restarted = DspExperimentWorkflow(workflow.state_dir, workflow.task_id,
                                              workflow.block_index, workflow.environment)
            for method in (restarted.execute, restarted.generate, restarted.compile, restarted.run, restarted.finalize):
                with self.subTest(method=method.__name__), self.assertRaises(ValueError) as stopped:
                    method()
                self.assertEqual(failure_id, stopped.exception.details["failure_id"])
            for tool in ("execute", "generate", "compile", "run", "finalize"):
                with self.assertRaises(ValueError) as stopped:
                    require_tool_prerequisites(workflow.state_dir, "gnu-radio-dsp-experiment_" + tool)
                self.assertEqual(failure_id, stopped.exception.details["failure_id"])
            self.assertEqual(failure_id, stage_context(workflow.state_dir)["execution_failure"]["failure_id"])

            with self.assertRaises(ValueError) as rejected:
                workflow.report(analysis("revise_analyst"))
            self.assertEqual(["revise_planner"], rejected.exception.details["allowed_routes"])
            result = workflow.report(analysis("revise_planner"))
            self.assertEqual("revise_planner", result["route"])
            self.assertEqual(failure_id, workflow.analysis_get()["document"]["failure_id"])
            self.assertEqual(result, workflow.report(analysis("revise_planner")))
            self.assertEqual("revise_planner", stage_context(workflow.state_dir)["phase"])
            self.assertEqual("reported", stage_context(workflow.state_dir)["execution_failure"]["status"])
            self.assertFalse(list(workflow.state_dir.glob("**/*.grc")))
            original, clearance, _, _ = workflow.original()
            corrected = {key: copy.deepcopy(value) for key, value in original.items() if key != "artifact"}
            source = corrected["nodes"][1]["embedded_python"]["source"]
            corrected["nodes"][1]["embedded_python"]["source"] = source.replace(
                "self._write_metadata(file)", "self.file = file"
            ) + "\n    def stop(self):\n        self._write_metadata(self.file)\n        return True\n"
            corrected["lineage"] = {
                "parent_flowgraph_ir_id": original["artifact"]["ir_id"],
                "source_review_id": clearance["review_id"], "addressed_findings": ["EPB_CONSTRUCTOR_IO"],
                "source_failure": {"kind": "execution_failure", "artifact_id": failure_id},
            }
            output = io.StringIO()
            with redirect_stdout(output):
                code = ir_cli([
                    "--state-dir", str(workflow.state_dir), "--index", str(workflow.block_index),
                    "--environment", str(workflow.environment), "--expected-epoch", "2",
                    "--document", json.dumps(corrected),
                ])
            self.assertEqual(0, code, output.getvalue())
            self.assertEqual(3, read_object(workflow.state_dir / "task-epoch.json")["epoch"])
            self.assertEqual("original_review", stage_context(workflow.state_dir)["phase"])
            self.assertIsNone(current_failure(workflow.state_dir))
            diagnostic_directory = Path(detail["diagnostic_directory"])
            if diagnostic_directory.exists():
                shutil.rmtree(diagnostic_directory)
            self.assertEqual({"task_id": workflow.task_id, "artifact_id": failure_id}, detail["read_with"])
            result = io.StringIO()
            with redirect_stdout(result):
                read_code = context_cli([
                    "--state-dir", str(workflow.state_dir), "--session-id", "planner-follow-up",
                    "--agent", "gnu-radio-block-planner", "--artifact-id", failure_id,
                ])
            self.assertEqual(0, read_code)
            self.assertEqual(evidence, json.loads(result.getvalue())["content"])
            recorded = load_item(workflow.state_dir, evidence["diagnostic"]["failure_artifact_id"])
            self.assertIn("process-stderr.log", recorded["log_excerpts"])

    def test_environment_failure_requires_real_recovery_and_rejects_capture_conditions(self):
        with tempfile.TemporaryDirectory() as temporary:
            workflow, document = complete_fixture(Path(temporary))
            receipt = workflow.submit(document, expected_epoch=2)
            approve(workflow, document, receipt)
            with patch.object(GrcEmitter, "emit", side_effect=OSError("temporary build dependency unavailable")):
                with self.assertRaises(OSError):
                    workflow.execute()
            failure = current_failure(workflow.state_dir)
            self.assertEqual(["blocked"], failure["allowed_routes"])
            draft = analysis("blocked")
            draft["blockage"] = {
                "reason_code": "execution_environment", "reason": "Build dependency unavailable",
                "conditions": [{"kind": "file", "value": workflow.experiment()["simulation_flowgraph"]["assets"][1]["path"]}],
            }
            outputs = [workflow.experiment()["simulation_flowgraph"]["assets"][1]["path"],
                       document["simulation_flowgraph"]["assets"][1]["path"],
                       workflow.original()[0]["assets"][1]["path"]]
            for path in outputs:
                draft["blockage"]["conditions"] = [{"kind": "file", "value": path}]
                with self.subTest(path=path), self.assertRaisesRegex(ValueError, "capture outputs"):
                    workflow.report(draft)
            draft["blockage"]["conditions"] = [{"kind": "executable", "value": "/usr/bin/true"}]
            result = workflow.report(draft)
            with self.assertRaises(ValueError):
                workflow.execute()
            recovery = resume(workflow.state_dir, result["analysis_id"], expected_epoch=2,
                              index=workflow.block_index, environment=workflow.environment)
            self.assertEqual("resumable", recovery["status"])
            self.assertEqual(failure["failure_id"], recovery["failure_id"])
            self.assertEqual("passed", workflow.execute()["simulation"]["outcome"])
            self.assertIsNone(current_failure(workflow.state_dir))
            self.assertEqual("experiment-execution-failure/v1",
                             load_item(workflow.state_dir, failure["failure_id"])["kind"])
            self.assertEqual(failure["failure_id"],
                             read_object(workflow.state_dir / "workflow-recovery.json")["failure_id"])
