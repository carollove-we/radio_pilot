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
    ) -> dict[str, Any]:
        if not isinstance(document, dict):
            raise ValueError("candidate IR must be a JSON object")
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
            ],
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
