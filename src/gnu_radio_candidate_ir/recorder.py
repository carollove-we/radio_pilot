from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Callable


class CandidateIrRecorder:
    """Bind agent output to real snapshots without validating flowgraph semantics."""

    SCHEMA_VERSION = "gnu-radio-candidate-ir/v0"

    def __init__(self, clock: Callable[[], datetime] | None = None):
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def record(
        self,
        document: dict[str, Any],
        block_index: dict[str, Any],
        environment: dict[str, Any],
        parent_candidate: dict[str, Any] | None = None,
        source_review: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(document, dict):
            raise ValueError("candidate IR must be a JSON object")
        if "artifact" in document:
            raise ValueError("candidate input must not contain artifact metadata")
        if document.get("schema_version") != self.SCHEMA_VERSION:
            raise ValueError(f"schema_version must be {self.SCHEMA_VERSION}")
        if not isinstance(document.get("intent"), str) or not document["intent"].strip():
            raise ValueError("intent must be a non-empty string")

        provenance = document.get("provenance")
        if not isinstance(provenance, dict):
            raise ValueError("provenance must be an object")
        expected_block = block_index.get("snapshot_id")
        expected_environment = environment.get("snapshot_id")
        if provenance.get("block_snapshot_id") != expected_block:
            raise ValueError("block_snapshot_id does not match the current block index")
        if provenance.get("environment_snapshot_id") != expected_environment:
            raise ValueError("environment_snapshot_id does not match the current environment snapshot")

        nodes = document.get("nodes")
        if not isinstance(nodes, list) or not nodes:
            raise ValueError("nodes must be a non-empty array")
        known_blocks = {block.get("id") for block in block_index.get("blocks", [])}
        node_ids: set[str] = set()
        for node in nodes:
            if not isinstance(node, dict):
                raise ValueError("each node must be an object")
            node_id = node.get("id")
            block_id = node.get("block_id")
            if not isinstance(node_id, str) or not node_id:
                raise ValueError("each node needs a non-empty id")
            if node_id in node_ids:
                raise ValueError(f"duplicate node id: {node_id}")
            node_ids.add(node_id)
            if block_id not in known_blocks:
                raise ValueError(f"unknown block id in candidate IR: {block_id}")

        lineage_checked = self._validate_revision_lineage(document, parent_candidate, source_review)

        artifact = copy.deepcopy(document)
        fingerprint = json.dumps(artifact, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        artifact["artifact"] = {
            "ir_id": f"candidate-ir-{hashlib.sha256(fingerprint).hexdigest()[:16]}",
            "recorded_at": self.clock().astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "status": "candidate_unvalidated",
            "checked": [
                "block_snapshot_identity",
                "environment_snapshot_identity",
                "block_reference_existence",
                "unique_node_ids",
            ] + (["revision_lineage"] if lineage_checked else []),
            "not_checked": [
                "port_existence",
                "port_type_compatibility",
                "sample_rate_consistency",
                "parameter_validity",
                "graph_connectivity",
                "runtime_safety",
            ],
        }
        return artifact

    @staticmethod
    def _validate_revision_lineage(
        document: dict[str, Any],
        parent_candidate: dict[str, Any] | None,
        source_review: dict[str, Any] | None,
    ) -> bool:
        lineage = document.get("lineage")
        if lineage is None:
            return False
        if not isinstance(lineage, dict):
            raise ValueError("lineage must be an object")
        if parent_candidate is None or source_review is None:
            raise ValueError("a revised candidate requires the current parent candidate and source review")

        parent_artifact = parent_candidate.get("artifact")
        review_artifact = source_review.get("artifact")
        if not isinstance(parent_artifact, dict) or not isinstance(review_artifact, dict):
            raise ValueError("revision parent and source review must be recorded artifacts")
        parent_ir_id = parent_artifact.get("ir_id")
        source_review_id = review_artifact.get("review_id")
        if parent_ir_id != CandidateIrRecorder._content_id(parent_candidate, "candidate-ir"):
            raise ValueError("parent candidate content does not match its ir_id")
        if source_review_id != CandidateIrRecorder._content_id(source_review, "dsp-review"):
            raise ValueError("source review content does not match its review_id")
        if lineage.get("parent_ir_id") != parent_ir_id:
            raise ValueError("lineage.parent_ir_id does not match the current candidate")
        if lineage.get("source_review_id") != source_review_id:
            raise ValueError("lineage.source_review_id does not match the current review")
        if source_review.get("candidate_ir_id") != parent_ir_id:
            raise ValueError("source review does not belong to the parent candidate")

        addressed = lineage.get("addressed_findings")
        if not isinstance(addressed, list):
            raise ValueError("lineage.addressed_findings must be an array")
        if any(not isinstance(item, str) or not item for item in addressed):
            raise ValueError("lineage.addressed_findings entries must be non-empty strings")

        revised_content = copy.deepcopy(document)
        revised_content.pop("lineage", None)
        revised_content.pop("artifact", None)
        parent_content = copy.deepcopy(parent_candidate)
        parent_content.pop("lineage", None)
        parent_content.pop("artifact", None)
        if revised_content == parent_content:
            raise ValueError("revised candidate does not change candidate content")
        return True

    @staticmethod
    def _content_id(document: dict[str, Any], prefix: str) -> str:
        content = copy.deepcopy(document)
        content.pop("artifact", None)
        fingerprint = json.dumps(
            content,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return f"{prefix}-{hashlib.sha256(fingerprint).hexdigest()[:16]}"
