import copy
import json
import tempfile
import unittest
from pathlib import Path

from gnu_radio_artifacts.storage import write_pointer
from gnu_radio_dsp_experiment import DspExperimentWorkflow
from gnu_radio_review import DspReviewRecorder, ReviewContextBuilder, ReviewerClearanceRecorder
from gnu_radio_review.designs import DesignStore
from gnu_radio_flowgraph_ir.current import advance_active_ir, task_binding
from gnu_radio_review.evidence import EvidenceReader
from gnu_radio_review.planner_stage import stage_context
from gnu_radio_review.task_spec import TaskSpecStore

from .test_simulation import _fixture, _installed_grc
from .test_review import review_document
from .review_evidence import read_all, evidence_args


def complete_fixture(root):
    legacy, _ = _fixture(root, output_path=str(root / "final.wav"))
    store = TaskSpecStore()
    source = store.load(legacy.state_dir)["messages"][0]
    designs = DesignStore(legacy.state_dir)
    design = designs.create("IQ magnitude", [{
        "id": "goal", "text": "Finite offline complex-IQ magnitude conversion to WAV.",
        "sources": [{"source_kind": "user_message", "source_ref": source["message_id"]}],
    }], designs.catalog()["active_design_id"], summary="Convert the finite IQ input to a magnitude WAV capture.")
    state = legacy.state_dir.parent / design["design_id"]
    spec = store.load(state)
    original = json.loads((legacy.state_dir / "flowgraph-ir.json").read_text())
    write_pointer(state / "flowgraph-ir.json", original)
    active = advance_active_ir(state, original["artifact"]["ir_id"], changed=True, previous=None)
    index = json.loads(legacy.block_index.read_text())
    environment = json.loads(legacy.environment.read_text())
    context = ReviewContextBuilder().build(original, index, environment, spec, active)
    draft = review_document(original["artifact"]["ir_id"])
    draft["verdict"] = "plausible"
    for key in ("task_spec_id", "active_ir_epoch", "review_state_id"):
        draft[key] = context[key]
    review = DspReviewRecorder().record(draft, original, index, environment, spec, active)
    clearance = ReviewerClearanceRecorder().record(original, review, index, environment, spec, active)
    for name, value in {
        "flowgraph-ir.json": original, "active-ir.json": active, "dsp-review.json": review,
        "reviewer-clearance.json": clearance,
        f"flowgraphs/{original['artifact']['ir_id']}.json": original,
        f"reviews/{review['artifact']['review_id']}.json": review,
    }.items():
        write_pointer(state / name, value)
    reader = EvidenceReader(state, "original", context, spec)
    receipt, _ = read_all(reader)
    reader.bind(review["artifact"]["review_id"], reader.approve(receipt["reviewer_session"], receipt["evidence_receipt"]))
    graph = {k: copy.deepcopy(v) for k, v in original.items() if k != "artifact"}
    for asset in graph["assets"]:
        asset["path"] = "fixture://" + asset["id"] if asset["direction"] == "input" else "captures/result.wav"
    document = {
        "schema_version": "dsp-experiment/v3", "flowgraph_ir_id": original["artifact"]["ir_id"],
        "simulation_flowgraph": graph,
        "simulation_plan": {
            "input_basis": {"task_spec_id": spec["task_spec_id"], "claims": [
                {"statement": source["text"], "source_kind": "requirement", "source_ref": "goal"}], "assumptions": []},
            "fixtures": [{"asset_id": "iq_input", "waveform": "complex_exponential", "sample_format": "cf32_le",
                "sample_rate_hz": 48000, "sample_count": 128, "frequency_hz": 1000,
                "amplitude": 0.25, "offset_real": 0, "offset_imag": 0, "phase_rad": 0}],
            "measurement_program": {"language": "python", "timeout_seconds": 20,
                "source": "import wave,struct\ndef measure(captures):\n with wave.open(captures['wav_output']['path'],'rb') as w:\n  n=w.getnframes(); data=w.readframes(n)\n values=struct.unpack('<'+'h'*(len(data)//2),data)\n return {'wav_output':{'frames':n,'mean':sum(values)/len(values)/32768}}\n",
                "outputs": [{"asset_id": "wav_output", "metrics": [
                    {"name": "frames", "value_type": "integer"}, {"name": "mean", "value_type": "number"}]}]},
            "predictions": [
                {"asset_id": "wav_output", "metric": "frames", "value_type": "integer", "expected": 128,
                 "derivation": "One magnitude output per complex input sample."},
                {"asset_id": "wav_output", "metric": "mean", "value_type": "number", "expected": 0.25,
                 "abs_tolerance": 0.0001, "derivation": "Complex exponential has constant magnitude 0.25; PCM16 quantization is under four LSBs."},
            ],
        },
    }
    return DspExperimentWorkflow(state, state.name, legacy.block_index, legacy.environment), document


@unittest.skipUnless(_installed_grc(), "requires installed GNU Radio")
class CompleteExperimentTests(unittest.TestCase):
    def test_one_document_without_core_can_be_reviewed_compiled_and_simulated(self):
        with tempfile.TemporaryDirectory() as tmp:
            workflow, document = complete_fixture(Path(tmp))
            receipt = workflow.submit(document, expected_epoch=2)
            with self.assertRaisesRegex(ValueError, "legacy-only"):
                workflow.core_submit({})
            stored = json.loads((workflow.state_dir / "dsp-experiment.json").read_text())
            self.assertEqual({"document", "artifact"}, set(stored))
            self.assertFalse((workflow.state_dir / "dsp-core.json").exists())
            self.assertEqual("experiment_review", stage_context(workflow.state_dir)["phase"])
            with self.assertRaisesRegex(ValueError, "independent review"):
                workflow.generate()
            workflow.review({"schema_version": "dsp-experiment-review/v1", "flowgraph_ir_id": document["flowgraph_ir_id"],
                "experiment_id": receipt["experiment_id"], "verdict": "approved",
                "summary": "Full magnitude graph, generated fixture and measured PCM values checked", "findings": []},
                **evidence_args(workflow, "experiment"))
            result = workflow.execute()
            self.assertEqual("passed", result["simulation"]["outcome"])
            self.assertEqual({"passed": 2, "total": 2}, result["simulation"]["predictions"])
            self.assertFalse((workflow.state_dir / "dsp-cores").exists())
            workflow.report({"schema_version": "dsp-analysis/v1", "route": "release", "stage": "delivery",
                "summary": "Fixture magnitude and frame count verified before original compilation",
                "evidence": [workflow.run_get()["report_id"]],
                "self_check": ["Observed values came from captured WAV samples"],
                "remaining_uncertainty": ["Synthetic fixture does not establish arbitrary real-input behavior"]})
            # Select a different design, then explicitly execute this design's delivery.
            from gnu_radio_review.designs import conversation_state
            from gnu_radio_execution import FinalFlowgraphExecutor
            owner = conversation_state(workflow.state_dir)
            store = DesignStore(owner)
            store.create("Another design", TaskSpecStore().load(workflow.state_dir)["requirements"], workflow.task_id, summary="Independent second design")
            review = workflow.experiment_review_artifact()
            executor = FinalFlowgraphExecutor(workflow.state_dir, workflow.task_id, workflow.block_index,
                workflow.environment, expected_epoch=2, expected_ir_id=document["flowgraph_ir_id"],
                expected_experiment_id=receipt["experiment_id"], expected_review_id=review["review_id"])
            final = executor.run()
            self.assertEqual("executed", final["outcome"])
            self.assertEqual(workflow.task_id, final["task_id"])
            changed = copy.deepcopy(stored)
            changed["document"]["simulation_plan"]["predictions"][0]["expected"] = 1
            write_pointer(workflow.state_dir / "dsp-experiment.json", changed)
            with self.assertRaisesRegex(ValueError, "changed after recording"):
                workflow.experiment()

    def test_restoring_requirements_never_resets_epoch_or_revives_clearance(self):
        from gnu_radio_review import ReviewerClearanceResolver
        with tempfile.TemporaryDirectory() as tmp:
            workflow, document = complete_fixture(Path(tmp))
            state = workflow.state_dir
            original, clearance, index, environment = workflow.original()
            a = TaskSpecStore().load(state)
            store = DesignStore(state.parent / a["conversation_id"])
            changed = copy.deepcopy(a["requirements"])
            changed[0]["text"] += " Use a revised processing rate."
            b = store.requirements(state.name, a["task_spec_id"], changed,
                summary="Revised magnitude conversion", expected_epoch=2)
            self.assertFalse((state / "reviewer-clearance.json").exists())
            restored = store.requirements(state.name, b["task_spec_id"], a["requirements"],
                summary=a["summary"], expected_epoch=3)
            self.assertEqual(4, task_binding(state)["epoch"])
            self.assertNotEqual(a["task_spec_id"], restored["task_spec_id"])
            write_pointer(state / "flowgraph-ir.json", original)
            active = advance_active_ir(state, original["artifact"]["ir_id"], changed=True, previous=None)
            self.assertEqual(5, active["epoch"])
            self.assertEqual({"session_id": a["source_session_id"], "task_id": state.name, "epoch": 2}, clearance["task_binding"])
            with self.assertRaisesRegex(ValueError, "current user request|stale"):
                ReviewerClearanceResolver().resolve_from_history(clearance, state / "flowgraphs", state / "reviews", index, environment)
            # Same IR content after reconstruction is still a different task generation.
            self.assertEqual(document["flowgraph_ir_id"], active["flowgraph_ir_id"])

    def test_experiment_aba_rejects_old_submissions_and_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            workflow, a = complete_fixture(Path(tmp))
            first = workflow.submit(a, expected_epoch=2)
            b = copy.deepcopy(a)
            b["simulation_plan"]["predictions"][0]["derivation"] += " Rechecked independently."
            second = workflow.submit(b, expected_epoch=2, expected_experiment_id=first["experiment_id"])
            restored = workflow.submit(a, expected_epoch=2, expected_experiment_id=second["experiment_id"])
            self.assertNotEqual(first["experiment_id"], restored["experiment_id"])
            self.assertEqual(3, workflow.experiment()["artifact"]["experiment_epoch"])
            same = workflow.submit(a, expected_epoch=2, expected_experiment_id=restored["experiment_id"])
            self.assertEqual(restored["experiment_id"], same["experiment_id"])
            self.assertEqual(3, workflow.experiment()["artifact"]["experiment_epoch"])
            # Original clearance remains valid: this is the second review's generation.
            self.assertEqual(2, task_binding(workflow.state_dir)["epoch"])
            with self.assertRaisesRegex(ValueError, "stale expected_experiment_id"):
                workflow.submit(b, expected_epoch=2, expected_experiment_id=first["experiment_id"])
            with self.assertRaisesRegex(ValueError, "current DSP experiment"):
                workflow.review({"schema_version": "dsp-experiment-review/v1", "flowgraph_ir_id": a["flowgraph_ir_id"],
                    "experiment_id": first["experiment_id"], "verdict": "approved", "summary": "Old review", "findings": []})

    def test_invalid_summary_requirement_citations_return_actionable_errors(self):
        from gnu_radio_dsp_experiment.design import check_input_basis
        from gnu_radio_review.evidence import EvidenceError
        with tempfile.TemporaryDirectory() as tmp:
            workflow, document = complete_fixture(Path(tmp))
            spec = TaskSpecStore().load(workflow.state_dir)
            original = workflow.original()[0]
            document["simulation_plan"]["input_basis"]["claims"][0]["source_ref"] = "unknown-requirement"
            with self.assertRaisesRegex(EvidenceError, "current design requirement IDs") as caught:
                check_input_basis(document, original, spec)
            self.assertEqual(["goal"], caught.exception.details["requirement_ids"])
            document["simulation_plan"]["input_basis"]["claims"] = [{
                "statement": "Only citing IR omits requirements", "source_kind": "original_ir",
                "source_ref": original["artifact"]["ir_id"]}]
            with self.assertRaisesRegex(EvidenceError, "all current effective requirements"):
                check_input_basis(document, original, spec)
