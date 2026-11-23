
from .current_workflow import submit_current
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from gnu_radio_compile import GrcCompiler
from gnu_radio_dsp_experiment import DspExperimentWorkflow
from gnu_radio_dsp_experiment.fixture_cache import FixtureCache
from gnu_radio_dsp_experiment.workflow import _FIXTURE_IMPLEMENTATION, _fixture_bytes
from gnu_radio_execution import FinalFlowgraphExecutor
from gnu_radio_flowgraph_ir.current import write_pointer
from gnu_radio_dsp_experiment.runtime import ExperimentRunner
from gnu_radio_validation import read_json, validation_scope, verified
from gnu_radio_web.artifacts import Artifacts
from gnu_radio_web.graph import GraphService
from gnu_radio_web.tasks import Tasks

from .test_dsp_experiment import (
    _ready_original,
    _compiled_command,
    _document,
    _review,
    _review_after_read,
    _runtime_command,
)
from .test_simulation import _fixture, _installed_grc


class ValidationContextTests(unittest.TestCase):
    def test_reuses_results_and_invalidates_in_place_edits_with_restored_mtime(self):
        class Checker:
            def __init__(self, path):
                self.path = path
                self.calls = []

            @verified
            def check(self):
                self.calls.append(True)
                return read_json(self.path)

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "value.json"
            path.write_text('{"value":1}')
            checker = Checker(path)
            with validation_scope():
                first = checker.check()
                first["value"] = 9
                self.assertEqual(1, checker.check()["value"])
                self.assertEqual(1, len(checker.calls))
                stamp = path.stat()
                path.write_text('{"value":2}')
                os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                self.assertEqual(2, checker.check()["value"])
                self.assertEqual(2, len(checker.calls))
            checker.check()
            self.assertEqual(3, len(checker.calls))

    def test_fixture_generation_receipt_survives_another_python_process(self):
        spec = {"asset_id": "iq", "waveform": "complex_exponential", "sample_format": "cf32_le",
                "sample_rate_hz": 48000, "sample_count": 512, "frequency_hz": 1000,
                "amplitude": 0.5, "offset_real": 0, "offset_imag": 0, "phase_rad": 0}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = FixtureCache(root, _FIXTURE_IMPLEMENTATION)
            digest = cache.expected(spec, _fixture_bytes)
            program = """import json,sys
from pathlib import Path
from gnu_radio_dsp_experiment.workflow import _fixture_digest
from unittest.mock import patch
with patch('gnu_radio_dsp_experiment.workflow._fixture_bytes', side_effect=AssertionError('regenerated')):
    print(_fixture_digest(sys.argv[1], Path(sys.argv[2])))
"""
            run = subprocess.run([sys.executable, "-c", program, json.dumps(spec), str(root)],
                                 capture_output=True, text=True, check=False)
            self.assertEqual(0, run.returncode, run.stderr)
            self.assertEqual(digest, run.stdout.strip())
            with patch("gnu_radio_dsp_experiment.workflow._fixture_bytes", wraps=_fixture_bytes) as generate:
                from gnu_radio_dsp_experiment.workflow import _fixture_digest
                path, _ = cache.path(spec)
                path.write_text('{"corrupt":true}')
                self.assertEqual(digest, _fixture_digest(json.dumps(spec), root))
                self.assertEqual(1, generate.call_count)
            different = FixtureCache(root, "different-generator")
            self.assertIsNone(different.get(spec))
            self.assertIsNone(cache.get({**spec, "frequency_hz": 2000}))


@unittest.skipUnless(_installed_grc(), "requires installed GNU Radio")
class ValidationIntegrationTests(unittest.TestCase):
    def test_status_polling_reads_records_and_execution_still_rejects_tampering(self):
        with tempfile.TemporaryDirectory() as directory:
            runner, _ = _fixture(Path(directory))
            workflow = DspExperimentWorkflow(runner.state_dir, runner.task_id, runner.block_index, runner.environment)
            _ready_original(workflow)
            document = _document(workflow)
            submitted = submit_current(workflow, document)
            review = _review_after_read(workflow, _review(document, submitted["experiment_id"]))
            workflow.generate()
            with patch.object(GrcCompiler, "command", side_effect=_compiled_command):
                compiled = workflow.compile()
                with patch.object(ExperimentRunner, "command", side_effect=_runtime_command):
                    simulation = workflow.run()
                delivery = workflow.finalize()
            workflow.report({"schema_version": "dsp-analysis/v1", "flowgraph_ir_id": document["flowgraph_ir_id"],
                             "experiment_id": submitted["experiment_id"], "experiment_review_id": review["review_id"],
                             "dsp_compile_report_id": compiled["report_id"], "simulation_report_id": simulation["report_id"],
                             "prediction_results": simulation["prediction_checks"],
                             "original_compile_report_id": delivery["compile_report_id"], "route": "release", "stage": "delivery",
                             "summary": "Fixture passed and full graph compiled", "evidence": ["Captured samples"],
                             "self_check": ["Frozen predictions checked"], "remaining_uncertainty": []})
            clearance = json.loads((workflow.state_dir / "reviewer-clearance.json").read_text())
            original_review = json.loads((workflow.state_dir / "reviews" / f"{clearance['review_id']}.json").read_text())
            write_pointer(workflow.state_dir / "dsp-review.json", original_review)
            settings = SimpleNamespace(runs=workflow.state_dir.parent, index=workflow.block_index, environment=workflow.environment)
            repository = SimpleNamespace(get=lambda _: {"task_id": workflow.task_id}, layout=lambda *_: None,
                                         view=lambda _: None, save_view=lambda *_: None)
            bridge = SimpleNamespace(statuses={}, errors={}, active_tools={})
            artifacts = Artifacts(settings)
            tasks = Tasks(settings, repository, artifacts, GraphService(artifacts, repository), bridge, SimpleNamespace(publish=lambda *_: None))
            for path in (workflow.state_dir / "fixture-digests").glob("*.json"):
                path.unlink()
            with patch("gnu_radio_dsp_experiment.workflow._fixture_bytes", side_effect=AssertionError("synthesized")), \
                    patch.object(GrcCompiler, "_prepare", side_effect=AssertionError("GRC validation")), \
                    patch.object(workflow, "run_get", side_effect=AssertionError("runtime validation")):
                for _ in range(3):
                    state = tasks.snapshot(workflow.task_id)
                    self.assertEqual("completed", state["status"], state["integrity_error"])
                    self.assertEqual("passed", state["stages"]["delivery"]["status"])
            executor = FinalFlowgraphExecutor(workflow.state_dir, workflow.task_id, workflow.block_index, workflow.environment,
                                             expected_epoch=2, expected_ir_id=document["flowgraph_ir_id"], expected_experiment_id=submitted["experiment_id"],
                                             expected_review_id=review["review_id"])
            with patch.object(executor.workflow, "_attach_fixtures", wraps=executor.workflow._attach_fixtures) as attach:
                executor.prepare_delivery()
                self.assertEqual(1, attach.call_count)
            output = Path(delivery["python_path"])
            output.write_text(output.read_text() + "\n# tampered\n")
            with self.assertRaisesRegex(ValueError, "modified"):
                executor.prepare_delivery()

    def test_one_experiment_validation_and_recheck_after_fixture_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            runner, _ = _fixture(Path(directory))
            workflow = DspExperimentWorkflow(runner.state_dir, runner.task_id, runner.block_index, runner.environment)
            _ready_original(workflow)
            document = _document(workflow)
            submitted = submit_current(workflow, document)
            _review_after_read(workflow, _review(document, submitted["experiment_id"]))
            with validation_scope(), patch.object(workflow, "_attach_fixtures", wraps=workflow._attach_fixtures) as check:
                workflow.context()
                workflow.approved()
                self.assertEqual(1, check.call_count)
                current = workflow.experiment()
                path = Path(next(a["path"] for a in current["simulation_flowgraph"]["assets"] if a["direction"] == "input"))
                values = bytearray(path.read_bytes())
                values[-1] ^= 1
                path.write_bytes(values)
                with self.assertRaisesRegex(ValueError, "modified"):
                    workflow.approved()
                self.assertEqual(2, check.call_count)
