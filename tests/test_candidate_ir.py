from __future__ import annotations

import hashlib
import json
import unittest
from datetime import datetime, timezone

from gnu_radio_candidate_ir import CandidateIrRecorder


BLOCK_INDEX = {
    "snapshot_id": "blocks-real",
    "blocks": [{"id": "blocks_file_source"}, {"id": "audio_sink"}],
}
ENVIRONMENT = {"snapshot_id": "environment-real"}


def candidate(block_id="blocks_file_source"):
    return {
        "schema_version": "gnu-radio-candidate-ir/v0",
        "intent": "read samples",
        "provenance": {
            "block_snapshot_id": "blocks-real",
            "environment_snapshot_id": "environment-real",
        },
        "hardware_binding": {"required": False, "devices": []},
        "variables": [],
        "nodes": [{"id": "source", "block_id": block_id, "role": "source", "parameters": {}}],
        "connections": [],
        "unresolved": [],
        "assumptions": [],
        "validation": {"status": "not_run"},
    }


def review_for(candidate_ir, verdict="revise"):
    review = {
        "schema_version": "dsp-review/v1",
        "candidate_ir_id": candidate_ir["artifact"]["ir_id"],
        "verdict": verdict,
    }
    fingerprint = json.dumps(
        review,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    review["artifact"] = {
        "review_id": f"dsp-review-{hashlib.sha256(fingerprint).hexdigest()[:16]}"
    }
    return review


class CandidateIrRecorderTests(unittest.TestCase):
    def setUp(self):
        self.recorder = CandidateIrRecorder(
            clock=lambda: datetime(2026, 9, 20, tzinfo=timezone.utc)
        )

    def test_records_provenance_bound_candidate_without_claiming_validation(self):
        artifact = self.recorder.record(candidate(), BLOCK_INDEX, ENVIRONMENT)

        self.assertEqual("candidate_unvalidated", artifact["artifact"]["status"])
        self.assertIn("port_type_compatibility", artifact["artifact"]["not_checked"])
        self.assertTrue(artifact["artifact"]["ir_id"].startswith("candidate-ir-"))

    def test_rejects_unknown_block_reference(self):
        with self.assertRaisesRegex(ValueError, "unknown block id"):
            self.recorder.record(candidate("invented_block"), BLOCK_INDEX, ENVIRONMENT)

    def test_rejects_stale_snapshot_identity(self):
        document = candidate()
        document["provenance"]["environment_snapshot_id"] = "stale"
        with self.assertRaisesRegex(ValueError, "environment_snapshot_id"):
            self.recorder.record(document, BLOCK_INDEX, ENVIRONMENT)

    def test_schema_rejects_missing_required_field_before_recording(self):
        document = candidate()
        del document["connections"]

        with self.assertRaisesRegex(ValueError, "schema violation.*connections"):
            self.recorder.record(document, BLOCK_INDEX, ENVIRONMENT)

    def test_schema_rejects_agent_owned_artifact_metadata(self):
        document = candidate()
        document["artifact"] = {"status": "validated"}

        with self.assertRaisesRegex(ValueError, "schema violation.*artifact"):
            self.recorder.record(document, BLOCK_INDEX, ENVIRONMENT)

    def test_records_full_candidate_revision_with_review_lineage(self):
        parent = self.recorder.record(candidate(), BLOCK_INDEX, ENVIRONMENT)
        source_review = review_for(parent)
        revised = candidate()
        revised["intent"] = "read samples from the user-provided path"
        revised["lineage"] = {
            "parent_ir_id": parent["artifact"]["ir_id"],
            "source_review_id": source_review["artifact"]["review_id"],
            "addressed_findings": ["missing_required_parameter"],
        }

        artifact = self.recorder.record(
            revised,
            BLOCK_INDEX,
            ENVIRONMENT,
            parent_candidate=parent,
            source_review=source_review,
        )

        self.assertNotEqual(parent["artifact"]["ir_id"], artifact["artifact"]["ir_id"])
        self.assertIn("revision_lineage", artifact["artifact"]["checked"])

    def test_rejects_revision_that_only_adds_lineage(self):
        parent = self.recorder.record(candidate(), BLOCK_INDEX, ENVIRONMENT)
        source_review = review_for(parent)
        revised = candidate()
        revised["lineage"] = {
            "parent_ir_id": parent["artifact"]["ir_id"],
            "source_review_id": source_review["artifact"]["review_id"],
            "addressed_findings": [],
        }

        with self.assertRaisesRegex(ValueError, "does not change candidate content"):
            self.recorder.record(
                revised,
                BLOCK_INDEX,
                ENVIRONMENT,
                parent_candidate=parent,
                source_review=source_review,
            )


if __name__ == "__main__":
    unittest.main()
