from __future__ import annotations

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
        "hardware_binding": {"required": False, "selected_device_id": None},
        "variables": {},
        "nodes": [{"id": "source", "block_id": block_id, "role": "source", "parameters": {}}],
        "connections": [],
        "unresolved": [],
        "assumptions": [],
        "validation": {"status": "not_run"},
    }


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


if __name__ == "__main__":
    unittest.main()
