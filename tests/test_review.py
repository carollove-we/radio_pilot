from __future__ import annotations

import copy
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from gnu_radio_flowgraph_ir import FlowgraphIrRecorder
from gnu_radio_review import (
    DspReviewRecorder,
    ReviewArtifactStore,
    ReviewContextBuilder,
    ReviewerClearanceRecorder,
    ReviewerClearanceResolver,
)

from .test_flowgraph_ir import BLOCK_INDEX, ENVIRONMENT, flowgraph_document


def review_document(flowgraph_ir_id: str) -> dict:
    return {
        "schema_version": "dsp-review/v1",
        "flowgraph_ir_id": flowgraph_ir_id,
        "provenance": {
            "block_snapshot_id": "blocks-real",
            "environment_snapshot_id": "environment-real",
        },
        "verdict": "revise",
        "summary": "The topology needs independent DSP review.",
        "confirmed_facts": [{"claim": "All block IDs exist", "evidence": ["blocks-real"]}],
        "contradictions": [],
        "risks": [{"code": "RATE_ASSUMED", "claim": "Input rate is assumed"}],
        "alternatives": [],
        "questions": [],
        "review_scope": {
            "status": "advisory_unvalidated",
            "statement": "No compilation or simulation has run.",
        },
    }


class ReviewContextBuilderTests(unittest.TestCase):
    def setUp(self):
        self.flowgraph = FlowgraphIrRecorder(
            clock=lambda: datetime(2026, 9, 21, tzinfo=timezone.utc)
        ).record(flowgraph_document(), BLOCK_INDEX, ENVIRONMENT)

    def test_builds_minimal_context_with_selected_block_records(self):
        context = ReviewContextBuilder().build(self.flowgraph, BLOCK_INDEX, ENVIRONMENT)

        self.assertEqual("dsp-review-context/v1", context["schema_version"])
        self.assertEqual(self.flowgraph["artifact"]["ir_id"], context["flowgraph_ir_id"])
        self.assertTrue(context["review_state_id"].startswith("review-state-"))
        self.assertEqual(
            ["blocks_file_source", "blocks_complex_to_mag", "blocks_wavfile_sink"],
            [block["id"] for block in context["selected_block_descriptions"]],
        )
        self.assertNotIn("planner_reasoning", context)

    def test_rejects_flowgraph_modified_after_recording(self):
        modified = copy.deepcopy(self.flowgraph)
        modified["intent"] = "a different task"

        with self.assertRaisesRegex(ValueError, "does not match flowgraph content"):
            ReviewContextBuilder().build(modified, BLOCK_INDEX, ENVIRONMENT)

    def test_rejects_stale_environment_snapshot(self):
        environment = {**ENVIRONMENT, "snapshot_id": "environment-new"}

        with self.assertRaisesRegex(ValueError, "environment_snapshot_id"):
            ReviewContextBuilder().build(self.flowgraph, BLOCK_INDEX, environment)


class DspReviewRecorderTests(unittest.TestCase):
    def setUp(self):
        self.flowgraph = FlowgraphIrRecorder().record(
            flowgraph_document(), BLOCK_INDEX, ENVIRONMENT
        )
        self.recorder = DspReviewRecorder(
            clock=lambda: datetime(2026, 9, 21, tzinfo=timezone.utc)
        )

    def test_records_advisory_report_without_modifying_flowgraph(self):
        original = copy.deepcopy(self.flowgraph)
        review = self.recorder.record(
            review_document(self.flowgraph["artifact"]["ir_id"]),
            self.flowgraph,
            BLOCK_INDEX,
            ENVIRONMENT,
        )

        self.assertEqual(original, self.flowgraph)
        self.assertEqual("advisory_unvalidated", review["artifact"]["status"])
        self.assertTrue(review["review_state_id"].startswith("review-state-"))
        self.assertIn("dsp_correctness", review["artifact"]["not_checked"])
        self.assertTrue(review["artifact"]["review_id"].startswith("dsp-review-"))

    def test_rejects_mismatched_flowgraph_identity(self):
        report = review_document("flowgraph-ir-0000000000000000")

        with self.assertRaisesRegex(ValueError, "flowgraph_ir_id"):
            self.recorder.record(report, self.flowgraph, BLOCK_INDEX, ENVIRONMENT)

    def test_rejects_validation_claim_and_confidence(self):
        report = review_document(self.flowgraph["artifact"]["ir_id"])
        report["verdict"] = "validated"
        with self.assertRaisesRegex(ValueError, "verdict"):
            self.recorder.record(report, self.flowgraph, BLOCK_INDEX, ENVIRONMENT)

        report = review_document(self.flowgraph["artifact"]["ir_id"])
        report["confidence"] = 0.98
        with self.assertRaisesRegex(ValueError, "confidence"):
            self.recorder.record(report, self.flowgraph, BLOCK_INDEX, ENVIRONMENT)

    def test_plausible_review_must_have_no_blocking_work(self):
        report = review_document(self.flowgraph["artifact"]["ir_id"])
        report["verdict"] = "plausible"
        report["contradictions"] = [{"code": "BLOCKING", "claim": "Known defect"}]

        with self.assertRaisesRegex(ValueError, "contradictions"):
            self.recorder.record(report, self.flowgraph, BLOCK_INDEX, ENVIRONMENT)

    def test_rejects_experiment_verdict_and_requirements(self):
        report = review_document(self.flowgraph["artifact"]["ir_id"])
        report["verdict"] = "experiment_required"
        with self.assertRaisesRegex(ValueError, "verdict"):
            self.recorder.record(report, self.flowgraph, BLOCK_INDEX, ENVIRONMENT)

        report = review_document(self.flowgraph["artifact"]["ir_id"])
        report["required_experiments"] = []
        with self.assertRaisesRegex(ValueError, "required_experiments"):
            self.recorder.record(report, self.flowgraph, BLOCK_INDEX, ENVIRONMENT)

    def test_plausible_review_creates_simulation_clearance(self):
        report = review_document(self.flowgraph["artifact"]["ir_id"])
        report["verdict"] = "plausible"
        report["risks"] = [{"code": "NON_BLOCKING", "claim": "Still needs simulation"}]
        review = self.recorder.record(report, self.flowgraph, BLOCK_INDEX, ENVIRONMENT)

        clearance = ReviewerClearanceRecorder(
            clock=lambda: datetime(2026, 9, 21, tzinfo=timezone.utc)
        ).record(self.flowgraph, review, BLOCK_INDEX, ENVIRONMENT)

        self.assertEqual("reviewer-clearance/v1", clearance["schema_version"])
        self.assertEqual("reviewer_cleared_for_simulation", clearance["artifact"]["status"])
        self.assertEqual(self.flowgraph["artifact"]["ir_id"], clearance["flowgraph_ir_id"])
        self.assertNotIn("flowgraph_ir", clearance)
        self.assertIn("simulation_metrics", clearance["artifact"]["not_checked"])

    def test_clearance_resolves_exact_ir_from_immutable_history(self):
        report = review_document(self.flowgraph["artifact"]["ir_id"])
        report["verdict"] = "plausible"
        review = self.recorder.record(report, self.flowgraph, BLOCK_INDEX, ENVIRONMENT)
        clearance = ReviewerClearanceRecorder().record(
            self.flowgraph, review, BLOCK_INDEX, ENVIRONMENT
        )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            flowgraphs = root / "flowgraphs"
            reviews = root / "reviews"
            flowgraphs.mkdir()
            reviews.mkdir()
            (flowgraphs / f"{clearance['flowgraph_ir_id']}.json").write_text(
                json.dumps(self.flowgraph), encoding="utf-8"
            )
            (reviews / f"{clearance['review_id']}.json").write_text(
                json.dumps(review), encoding="utf-8"
            )
            resolved = ReviewerClearanceResolver().resolve_from_history(
                clearance, flowgraphs, reviews, BLOCK_INDEX, ENVIRONMENT
            )

        self.assertEqual(self.flowgraph, resolved)

    def test_clearance_resolver_rejects_substituted_ir(self):
        report = review_document(self.flowgraph["artifact"]["ir_id"])
        report["verdict"] = "plausible"
        review = self.recorder.record(report, self.flowgraph, BLOCK_INDEX, ENVIRONMENT)
        clearance = ReviewerClearanceRecorder().record(
            self.flowgraph, review, BLOCK_INDEX, ENVIRONMENT
        )
        substituted = copy.deepcopy(self.flowgraph)
        substituted["assumptions"] = ["substituted after clearance"]

        with self.assertRaisesRegex(ValueError, "content does not match its ir_id"):
            ReviewerClearanceResolver().resolve(
                clearance, substituted, review, BLOCK_INDEX, ENVIRONMENT
            )

    def test_clearance_resolver_rejects_substituted_review(self):
        report = review_document(self.flowgraph["artifact"]["ir_id"])
        report["verdict"] = "plausible"
        review = self.recorder.record(report, self.flowgraph, BLOCK_INDEX, ENVIRONMENT)
        clearance = ReviewerClearanceRecorder().record(
            self.flowgraph, review, BLOCK_INDEX, ENVIRONMENT
        )
        substituted = copy.deepcopy(review)
        substituted["summary"] = "substituted after clearance"

        with self.assertRaisesRegex(ValueError, "content does not match its review_id"):
            ReviewerClearanceResolver().resolve(
                clearance, self.flowgraph, substituted, BLOCK_INDEX, ENVIRONMENT
            )


class ReviewArtifactStoreTests(unittest.TestCase):
    def test_finds_review_for_unchanged_state_and_reuses_it(self):
        flowgraph_ir = FlowgraphIrRecorder().record(
            flowgraph_document(), BLOCK_INDEX, ENVIRONMENT
        )
        context = ReviewContextBuilder().build(flowgraph_ir, BLOCK_INDEX, ENVIRONMENT)
        review = DspReviewRecorder().record(
            review_document(flowgraph_ir["artifact"]["ir_id"]),
            flowgraph_ir,
            BLOCK_INDEX,
            ENVIRONMENT,
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = ReviewArtifactStore(root / "dsp-review.json", root / "reviews")
            store.save(review)
            found = store.find_for_state(
                context["review_state_id"],
                context["flowgraph_ir_id"],
                context["block_snapshot_id"],
                context["environment_snapshot_id"],
            )

        self.assertIsNotNone(found)
        self.assertEqual(review["artifact"]["review_id"], found[0]["artifact"]["review_id"])
        self.assertEqual("dsp-review.json", found[1].name)


if __name__ == "__main__":
    unittest.main()
