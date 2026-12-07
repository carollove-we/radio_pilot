"""Regression coverage for published references and current edit provenance."""

import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from gnu_radio_flowgraph_ir import FlowgraphIrRecorder
from gnu_radio_flowgraph_ir.cli import main as emit
from gnu_radio_flowgraph_ir.current import revision_basis, task_binding, write_pointer
from gnu_radio_grc.emitter import GrcEmitter
from gnu_radio_review.designs import DesignStore
from gnu_radio_review.evidence import EvidenceError, EvidenceReader, output_budget
from gnu_radio_review.reads import load_item, read_item
from gnu_radio_review.task_spec import TaskSpecStore

from .test_flowgraph_ir import BLOCK_INDEX, ENVIRONMENT, flowgraph_document, source_review


class WorkflowInterfaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = TaskSpecStore()
        self.owner = self.root / self.store.task_id_for_session("interfaces")
        self.store.record(self.owner, "interfaces", [{"message_id": "goal", "text": "Convert IQ to WAV"}], capture_only=True)
        self.designs = DesignStore(self.owner)
        self.requirements = [{"id": "goal", "text": "Convert IQ to WAV", "sources": [
            {"source_kind": "user_message", "source_ref": "goal"},
        ]}]
        design = self.designs.create("Converter", self.requirements, summary="Finite conversion")
        self.spec = design["task_spec"]
        self.state = self.designs.state(design["design_id"])
        self.index, self.env = self.root / "index.json", self.root / "environment.json"
        self.index.write_text(json.dumps(BLOCK_INDEX))
        self.env.write_text(json.dumps(ENVIRONMENT))

    def emit(self, document, epoch):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = emit(["--state-dir", str(self.state), "--index", str(self.index),
                         "--environment", str(self.env), "--expected-epoch", str(epoch),
                         "--document", json.dumps(document)])
        return code, json.loads(err.getvalue() if code else out.getvalue())

    def test_edit_without_review_records_parent_and_idempotent_retry_keeps_epoch(self):
        draft = flowgraph_document()
        draft.pop("validation")
        code, first = self.emit(draft, 1)
        self.assertEqual(0, code, first)
        self.assertEqual({"status": "not_run"}, first["validation"])
        draft["intent"] = "Corrected conversion"
        code, second = self.emit(draft, 2)
        self.assertEqual(0, code, second)
        self.assertEqual({"parent_flowgraph_ir_id": first["artifact"]["ir_id"]}, second["lineage"])
        self.assertEqual(3, task_binding(self.state)["epoch"])
        self.assertFalse((self.state / "reviewer-clearance.json").exists())
        code, retry = self.emit(draft, 3)
        self.assertEqual(0, code, retry)
        self.assertEqual(second["artifact"], retry["artifact"])
        self.assertEqual(3, task_binding(self.state)["epoch"])
        code, stale = self.emit(draft, 2)
        self.assertEqual(2, code)
        self.assertIn("stale expected_epoch", stale["message"])

    def test_requirement_reset_rejects_old_lineage_with_structured_basis(self):
        _, first = self.emit(flowgraph_document(), 1)
        write_pointer(self.state / "dsp-review.json", source_review(first))
        self.designs.requirements(self.state.name, self.spec["task_spec_id"], self.requirements,
                                  summary="Corrected effective requirements", expected_epoch=2)
        draft = flowgraph_document()
        draft["lineage"] = {"parent_flowgraph_ir_id": first["artifact"]["ir_id"],
                            "source_review_id": "dsp-review-" + "a" * 16, "addressed_findings": ["rate"]}
        code, error = self.emit(draft, 3)
        self.assertEqual(2, code)
        self.assertEqual("REVISION_BASIS_CHANGED", error["code"])
        self.assertEqual("initial", error["revision_basis"]["mode"])
        self.assertEqual({"task_id": self.state.name, "scope": "task"}, error["read_with"])
        self.assertEqual(3, task_binding(self.state)["epoch"])
        draft.pop("lineage")
        code, current = self.emit(draft, 3)
        self.assertEqual(0, code, current)
        self.assertNotIn("lineage", current)

    def test_review_claim_is_optional_but_must_match_current_epoch(self):
        _, first = self.emit(flowgraph_document(), 1)
        review = source_review(first)
        review["task_binding"] = task_binding(self.state)
        review["artifact"]["review_id"] = FlowgraphIrRecorder.content_id(review, "dsp-review")
        write_pointer(self.state / "dsp-review.json", review)
        self.assertEqual(review["artifact"]["review_id"], revision_basis(self.state)["source_review_id"])
        draft = flowgraph_document()
        draft["intent"] = "Revision with false review provenance"
        draft["lineage"] = {"parent_flowgraph_ir_id": first["artifact"]["ir_id"],
                            "source_review_id": "dsp-review-" + "b" * 16, "addressed_findings": ["rate"]}
        code, error = self.emit(draft, 2)
        self.assertEqual(2, code)
        self.assertEqual("REVISION_BASIS_CHANGED", error["code"])
        self.assertEqual(2, task_binding(self.state)["epoch"])

    def test_published_chunk_is_also_a_readable_object_without_granting_approval(self):
        reader = EvidenceReader(self.state, "original", {"diagnostic": "x" * (2 * output_budget())}, self.spec)
        manifest = reader.read("reviewer", "dsp-reviewer")
        ref = manifest["required_artifacts"][0]
        self.assertEqual({"task_id": self.state.name, "context_id": reader.context_id,
                          "artifact_id": ref["artifact_id"]}, ref["read_with"])
        value = load_item(self.state, ref["artifact_id"])
        self.assertIsNotNone(value)
        read_item(self.state, "other-reviewer", "dsp-reviewer", value)
        with self.assertRaises(EvidenceError):
            reader.approve("reviewer", "not-a-receipt")
        with self.assertRaises(EvidenceError) as missing:
            load_item(self.state, "evidence-" + "0" * 64)
        self.assertEqual("EVIDENCE_UNAVAILABLE", missing.exception.details["code"])

    def test_boolean_enum_literal_compiles_to_the_exact_catalog_symbol(self):
        index = copy.deepcopy(BLOCK_INDEX)
        index["blocks"][0]["parameters"].append({"id": "repeat", "dtype": "enum", "has_default": True,
                                               "default": "False", "options": ["True", "False"]})
        draft = flowgraph_document()
        draft["nodes"][0]["parameters"]["repeat"] = {"kind": "literal", "value_type": "boolean", "value": False}
        result = FlowgraphIrRecorder().record(draft, index, ENVIRONMENT)
        binding = result["nodes"][0]["parameters"]["repeat"]
        self.assertEqual("False", GrcEmitter._binding(binding, {}, {}))
        draft["nodes"][0]["parameters"]["repeat"] = {"kind": "literal", "value_type": "integer", "value": 0}
        with self.assertRaisesRegex(ValueError, "catalog_symbol"):
            FlowgraphIrRecorder().record(draft, index, ENVIRONMENT)

    def test_edit_metadata_is_outside_the_review_content_hash(self):
        reader = EvidenceReader(self.state, "experiment", {}, self.spec)
        before = reader.context_id
        response = reader.read("reviewer", "dsp-reviewer")
        self.assertEqual(1, response["write_basis"]["expected_epoch"])
        self.assertEqual([], response["measurement_contract"]["captures"])
        self.assertNotIn("write_basis", reader.content)
        self.assertNotIn("measurement_contract", reader.content)
        restored = EvidenceReader(self.state, "experiment", reader.content, self.spec, assembled=True)
        self.assertEqual(before, restored.context_id)

    def test_intra_ir_original_epb_reuse_and_evidence_deduplication_fit_single_read(self):
        from .test_embedded_python import CONFIGURED_SOURCE

        epb_source = CONFIGURED_SOURCE + "\n# " + ("stft_burst_detector " * 220) + "\n"
        inline_ir = flowgraph_document()
        inline_ir["variables"].append({"id": "frame_width", "value_type": "integer", "value": 1})
        base_epb = {
            "source": epb_source,
            "inputs": [{"id": "0", "domain": "stream", "dtype": "complex", "vlen": {"parameter_ref": "width"}}],
            "outputs": [{"id": "0", "domain": "stream", "dtype": "float", "vlen": {"parameter_ref": "width"}}],
        }
        inline_ir["nodes"] = [inline_ir["nodes"][0]]
        inline_ir["connections"] = []
        for idx in range(10):
            node_id = f"det{idx:02d}"
            inline_ir["nodes"].append({
                "id": node_id,
                "block_id": "epy_block",
                "description": f"Detector {idx}",
                "embedded_python": copy.deepcopy(base_epb),
                "parameters": {
                    "width": {"kind": "variable_ref", "variable_id": "frame_width"},
                    "gain": {"kind": "literal", "value_type": "number", "value": float(idx + 1)},
                },
            })
            inline_ir["connections"].append({
                "from": {"node": inline_ir["nodes"][0]["id"], "port": "0"},
                "to": {"node": node_id, "port": "0"},
            })
        compact_ir = copy.deepcopy(inline_ir)
        for node in compact_ir["nodes"][2:]:
            node.pop("embedded_python")
            node["original_epb"] = "det00"

        self.assertEqual(
            FlowgraphIrRecorder.content_id(inline_ir, "flowgraph-ir"),
            FlowgraphIrRecorder.content_id(compact_ir, "flowgraph-ir"),
        )
        code, recorded = self.emit(compact_ir, 1)
        self.assertEqual(0, code, recorded)
        self.assertEqual(10, sum(1 for n in recorded["nodes"] if "embedded_python" in n))
        reader = EvidenceReader(self.state, "original", {"flowgraph_ir": recorded}, self.spec)
        response = reader.read("reviewer-s04", "dsp-reviewer")
        self.assertTrue(response["complete"])
        self.assertEqual([], response["required_artifacts"])
        self.assertIn("definitions", response["content"])


class DiagnosticInterfaceTests(unittest.TestCase):
    def test_measurement_errors_and_failed_values_reach_the_calling_agent(self):
        from types import SimpleNamespace
        from gnu_radio_dsp_experiment.failures import execution_step, feedback
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            workflow = SimpleNamespace(state_dir=state, task_id="task-a", approved=lambda **_: None)
            binding = {"experiment_id": "exp-a"}
            for error in ("KeyError: 'audio_in'", None):
                report = {"outcome": "measurement_failed" if error else "prediction_mismatch",
                          "measurement": {"error": error}, "outputs": [{"asset_id": "audio_out"}],
                          "prediction_checks": [{"passed": False, "observed": 0.5478,
                              "prediction": {"asset_id": "audio_out", "metric": "peak_amplitude", "maximum": 0.51}}]}
                with patch("gnu_radio_dsp_experiment.failures.execution_binding", return_value=binding):
                    @execution_step("generate", "dsp_runtime")
                    def operation(_):
                        return report
                    operation(workflow)
                marker = json.loads((state / "dsp-experiments/exp-a/execution-failure.json").read_text())
                failure = load_item(state, marker["failure_id"])
                details = feedback(state, {**failure, **marker})
                self.assertEqual(report, load_item(state, details["report_ref"]["artifact_id"]))
                self.assertEqual(["audio_out"], details["capture_ids"])
                if error:
                    self.assertEqual(error, details["measurement_error"])
                else:
                    self.assertEqual(0.5478, details["failed_checks"][0]["observed"])
                    self.assertEqual(0.51, details["failed_checks"][0]["maximum"])


class ConfirmationInterfaceTests(unittest.IsolatedAsyncioTestCase):
    async def make_pending(self, hardware):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from gnu_radio_web.planner_run import PlannerRun
        from gnu_radio_execution.executor import FinalFlowgraphExecutor
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = [1000.0]
        self.context = {"hardware": hardware, "inputs": [{"asset_id": "input", "path": "/tmp/input", "sha256": "original"}]}
        executor = SimpleNamespace(state=Path(self.tmp.name), prepare_delivery=lambda: self.context,
                                   run_plan=lambda context: FinalFlowgraphExecutor.run_plan(SimpleNamespace(completion_policy="auto"), context))
        async def validate(check):
            return check()
        async def preflight(*args, **kwargs):
            return {"passed": True, "contains_tx": False, "expires_at": self.clock[0] + 300,
                    "preflight_id": f"preflight-{self.runtime.preflight.await_count}"}
        self.runtime = SimpleNamespace(
            final_executor=lambda *_, **__: executor, validate=validate,
            preflight=AsyncMock(side_effect=preflight),
            approve_hardware=AsyncMock(return_value={"approval_id": "approval"}),
            start_hardware=AsyncMock(return_value=SimpleNamespace(mode="hardware", run_id="hardware-run")),
            start_final=AsyncMock(return_value=SimpleNamespace(mode="software", run_id="software-run")),
        )
        self.planner = PlannerRun(self.runtime, None)
        stage = {"task_binding": {"epoch": 1}, "artifact_refs": {
            "flowgraph_ir_id": "flowgraph-ir-" + "a" * 16, "experiment_id": "exp", "experiment_review_id": "review",
        }}
        patcher = patch("gnu_radio_web.planner_run.time", SimpleNamespace(time=lambda: self.clock[0]))
        patcher.start()
        self.addCleanup(patcher.stop)
        with patch("gnu_radio_web.planner_run.stage_context", return_value=stage):
            self.prepared = await self.planner.prepare("task-a", "session", "turn", "Title", Path(self.tmp.name), None)
        return self.prepared

    def answered(self, answer="Approve run"):
        return [{"info": {"role": "assistant", "agent": "gnu-radio-block-planner", "parentID": "turn"},
                 "parts": [{"type": "tool", "tool": "question", "state": {
                     "status": "completed", "input": self.prepared["question_args"], "metadata": {"answers": [[answer]]},
                 }}]}]

    async def start(self):
        return await self.planner.start("task-a", "session", "turn", self.prepared["confirmation_id"], self.answered())

    async def test_software_confirmation_wait_is_independent_of_hardware_probe_ttl(self):
        prepared = await self.make_pending(False)
        self.assertEqual(87400, prepared["confirmation_expires_at"])
        self.assertIsNone(prepared["preflight_expires_at"])
        self.clock[0] += 1800
        result = await self.start()
        self.assertEqual("background", result.wait_policy)
        self.assertIs(self.runtime.start_final.return_value, result.run)
        self.runtime.start_final.assert_awaited_once()
        with self.assertRaisesRegex(ValueError, "absent, expired or stale"):
            await self.start()

    async def test_hardware_answer_refreshes_expired_preflight_before_approval(self):
        await self.make_pending(True)
        self.clock[0] += 1800
        result = await self.start()
        self.assertEqual("background", result.wait_policy)
        self.assertIs(self.runtime.start_hardware.return_value, result.run)
        self.assertEqual(2, self.runtime.preflight.await_count)
        self.assertEqual("preflight-2", self.runtime.approve_hardware.await_args.args[1].preflight_id)
        self.assertEqual("preflight-2", self.runtime.start_hardware.await_args.args[1].preflight_id)

    async def test_changed_files_cannot_reuse_human_confirmation(self):
        await self.make_pending(True)
        self.clock[0] += 1800
        self.context["inputs"][0]["sha256"] = "changed"
        with self.assertRaisesRegex(ValueError, "files or delivery changed"):
            await self.start()
        self.runtime.approve_hardware.assert_not_awaited()
        self.runtime.start_hardware.assert_not_awaited()

    async def test_expired_human_confirmation_is_still_rejected(self):
        await self.make_pending(False)
        self.clock[0] = self.prepared["confirmation_expires_at"] + 1
        with self.assertRaisesRegex(ValueError, "expired"):
            await self.start()
        self.runtime.start_final.assert_not_awaited()

    async def test_failed_or_changed_tx_probe_cannot_launch(self):
        for fresh in ({"passed": False, "contains_tx": False}, {"passed": True, "contains_tx": True}):
            await self.make_pending(True)
            self.clock[0] += 1800
            self.runtime.preflight.side_effect = None
            self.runtime.preflight.return_value = fresh
            with self.assertRaisesRegex(ValueError, "preflight changed or failed"):
                await self.start()
            self.runtime.approve_hardware.assert_not_awaited()
            self.runtime.start_hardware.assert_not_awaited()
