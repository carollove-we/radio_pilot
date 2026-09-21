from __future__ import annotations

import copy
import unittest
from datetime import datetime, timezone

from gnu_radio_candidate_ir import CandidateIrRecorder
from gnu_radio_review import DspReviewRecorder, ReviewContextBuilder


BLOCK_INDEX = {
    "schema_version": "gnu-radio-block-index/v1",
    "snapshot_id": "blocks-real",
    "blocks": [
        {"id": "blocks_file_source", "label": "File Source", "outputs": [{"id": "out"}]},
        {"id": "analog_am_demod_cf", "label": "AM Demod", "inputs": [{"id": "in"}]},
    ],
}
ENVIRONMENT = {
    "schema_version": "gnu-radio-environment/v1",
    "snapshot_id": "environment-real",
    "gnuradio_version": "3.10.9.2",
    "devices": [],
}


def candidate_document() -> dict:
    return {
        "schema_version": "gnu-radio-candidate-ir/v0",
        "intent": "demodulate an AM IQ file",
        "provenance": {
            "block_snapshot_id": "blocks-real",
            "environment_snapshot_id": "environment-real",
        },
        "hardware_binding": {"required": False, "selected_device_id": None},
        "variables": {},
        "nodes": [
            {"id": "source", "block_id": "blocks_file_source", "role": "source", "parameters": {}},
            {"id": "demod", "block_id": "analog_am_demod_cf", "role": "demodulator", "parameters": {}},
        ],
        "connections": [],
        "unresolved": [],
        "assumptions": [],
        "validation": {"status": "not_run"},
    }


def review_document(candidate_ir_id: str) -> dict:
    return {
        "schema_version": "dsp-review/v1",
        "candidate_ir_id": candidate_ir_id,
        "provenance": {
            "block_snapshot_id": "blocks-real",
            "environment_snapshot_id": "environment-real",
        },
        "verdict": "experiment_required",
        "summary": "The topology needs rate and spectrum measurements.",
        "confirmed_facts": [{"claim": "Both block IDs exist", "evidence": ["blocks-real"]}],
        "contradictions": [],
        "risks": [{"code": "RATE_UNKNOWN", "claim": "Input rate is unresolved"}],
        "alternatives": [],
        "required_experiments": [
            {
                "setup": "Use deterministic AM IQ",
                "measurement": "Measure recovered tone frequency",
                "decision_rule": "Compare it with the injected tone",
            }
        ],
        "questions": [],
        "review_scope": {
            "status": "advisory_unvalidated",
            "statement": "No compilation or simulation has run.",
        },
    }


class ReviewContextBuilderTests(unittest.TestCase):
    def setUp(self):
        self.candidate = CandidateIrRecorder(
            clock=lambda: datetime(2026, 9, 21, tzinfo=timezone.utc)
        ).record(candidate_document(), BLOCK_INDEX, ENVIRONMENT)

    def test_builds_minimal_context_with_selected_block_records(self):
        context = ReviewContextBuilder().build(self.candidate, BLOCK_INDEX, ENVIRONMENT)

        self.assertEqual("dsp-review-context/v1", context["schema_version"])
        self.assertEqual(self.candidate["artifact"]["ir_id"], context["candidate_ir_id"])
        self.assertEqual(
            ["blocks_file_source", "analog_am_demod_cf"],
            [block["id"] for block in context["selected_block_descriptions"]],
        )
        self.assertNotIn("planner_reasoning", context)

    def test_rejects_candidate_modified_after_recording(self):
        modified = copy.deepcopy(self.candidate)
        modified["intent"] = "a different task"

        with self.assertRaisesRegex(ValueError, "does not match candidate content"):
            ReviewContextBuilder().build(modified, BLOCK_INDEX, ENVIRONMENT)

    def test_rejects_stale_environment_snapshot(self):
        environment = {**ENVIRONMENT, "snapshot_id": "environment-new"}

        with self.assertRaisesRegex(ValueError, "environment_snapshot_id"):
            ReviewContextBuilder().build(self.candidate, BLOCK_INDEX, environment)


class DspReviewRecorderTests(unittest.TestCase):
    def setUp(self):
        self.candidate = CandidateIrRecorder().record(candidate_document(), BLOCK_INDEX, ENVIRONMENT)
        self.recorder = DspReviewRecorder(
            clock=lambda: datetime(2026, 9, 21, tzinfo=timezone.utc)
        )

    def test_records_advisory_report_without_modifying_candidate(self):
        original = copy.deepcopy(self.candidate)
        review = self.recorder.record(
            review_document(self.candidate["artifact"]["ir_id"]),
            self.candidate,
            BLOCK_INDEX,
            ENVIRONMENT,
        )

        self.assertEqual(original, self.candidate)
        self.assertEqual("advisory_unvalidated", review["artifact"]["status"])
        self.assertIn("dsp_correctness", review["artifact"]["not_checked"])
        self.assertTrue(review["artifact"]["review_id"].startswith("dsp-review-"))

    def test_rejects_mismatched_candidate_identity(self):
        report = review_document("candidate-ir-other")

        with self.assertRaisesRegex(ValueError, "candidate_ir_id"):
            self.recorder.record(report, self.candidate, BLOCK_INDEX, ENVIRONMENT)

    def test_rejects_validation_claim_and_confidence(self):
        report = review_document(self.candidate["artifact"]["ir_id"])
        report["verdict"] = "validated"
        with self.assertRaisesRegex(ValueError, "verdict"):
            self.recorder.record(report, self.candidate, BLOCK_INDEX, ENVIRONMENT)

        report = review_document(self.candidate["artifact"]["ir_id"])
        report["confidence"] = 0.98
        with self.assertRaisesRegex(ValueError, "forbidden fields: confidence"):
            self.recorder.record(report, self.candidate, BLOCK_INDEX, ENVIRONMENT)


if __name__ == "__main__":
    unittest.main()
