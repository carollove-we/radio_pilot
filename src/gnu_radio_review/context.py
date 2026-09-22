from __future__ import annotations

import copy
import hashlib
import json
from typing import Any


class ReviewContextBuilder:
    """Build the reviewer's evidence bundle from recorded, current artifacts."""

    SCHEMA_VERSION = "dsp-review-context/v1"
    CANDIDATE_SCHEMA_VERSION = "gnu-radio-candidate-ir/v0"

    def build(
        self,
        candidate_ir: dict[str, Any],
        block_index: dict[str, Any],
        environment: dict[str, Any],
    ) -> dict[str, Any]:
        if not isinstance(candidate_ir, dict):
            raise ValueError("candidate IR must be a JSON object")
        if candidate_ir.get("schema_version") != self.CANDIDATE_SCHEMA_VERSION:
            raise ValueError(f"candidate schema_version must be {self.CANDIDATE_SCHEMA_VERSION}")

        artifact = candidate_ir.get("artifact")
        if not isinstance(artifact, dict):
            raise ValueError("candidate artifact metadata is missing")
        candidate_ir_id = artifact.get("ir_id")
        if not isinstance(candidate_ir_id, str) or not candidate_ir_id:
            raise ValueError("candidate artifact.ir_id must be a non-empty string")
        if artifact.get("status") != "candidate_unvalidated":
            raise ValueError("candidate artifact status must be candidate_unvalidated")
        if candidate_ir_id != self._candidate_id(candidate_ir):
            raise ValueError("candidate_ir_id does not match candidate content")

        block_snapshot_id = block_index.get("snapshot_id")
        environment_snapshot_id = environment.get("snapshot_id")
        if not isinstance(block_snapshot_id, str) or not block_snapshot_id:
            raise ValueError("block index snapshot_id is missing")
        if not isinstance(environment_snapshot_id, str) or not environment_snapshot_id:
            raise ValueError("environment snapshot_id is missing")

        provenance = candidate_ir.get("provenance")
        if not isinstance(provenance, dict):
            raise ValueError("candidate provenance must be an object")
        if provenance.get("block_snapshot_id") != block_snapshot_id:
            raise ValueError("candidate block_snapshot_id does not match the current block index")
        if provenance.get("environment_snapshot_id") != environment_snapshot_id:
            raise ValueError("candidate environment_snapshot_id does not match the current environment snapshot")

        blocks = block_index.get("blocks")
        if not isinstance(blocks, list):
            raise ValueError("block index blocks must be an array")
        blocks_by_id = {
            block.get("id"): block
            for block in blocks
            if isinstance(block, dict) and isinstance(block.get("id"), str)
        }

        nodes = candidate_ir.get("nodes")
        if not isinstance(nodes, list) or not nodes:
            raise ValueError("candidate nodes must be a non-empty array")
        selected_block_descriptions: list[dict[str, Any]] = []
        seen_block_ids: set[str] = set()
        for node in nodes:
            if not isinstance(node, dict):
                raise ValueError("each candidate node must be an object")
            block_id = node.get("block_id")
            if block_id not in blocks_by_id:
                raise ValueError(f"candidate references unknown block id: {block_id}")
            if block_id not in seen_block_ids:
                selected_block_descriptions.append(copy.deepcopy(blocks_by_id[block_id]))
                seen_block_ids.add(block_id)

        intent = candidate_ir.get("intent")
        if not isinstance(intent, str) or not intent.strip():
            raise ValueError("candidate intent must be a non-empty string")

        return {
            "schema_version": self.SCHEMA_VERSION,
            "request": intent,
            "candidate_ir_id": candidate_ir_id,
            "review_state_id": self._review_state_id(
                candidate_ir_id,
                block_snapshot_id,
                environment_snapshot_id,
            ),
            "block_snapshot_id": block_snapshot_id,
            "environment_snapshot_id": environment_snapshot_id,
            "candidate_ir": copy.deepcopy(candidate_ir),
            "selected_block_descriptions": selected_block_descriptions,
            "environment": copy.deepcopy(environment),
        }

    @staticmethod
    def _candidate_id(candidate_ir: dict[str, Any]) -> str:
        document = copy.deepcopy(candidate_ir)
        document.pop("artifact", None)
        fingerprint = json.dumps(
            document,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return f"candidate-ir-{hashlib.sha256(fingerprint).hexdigest()[:16]}"

    @staticmethod
    def _review_state_id(
        candidate_ir_id: str,
        block_snapshot_id: str,
        environment_snapshot_id: str,
    ) -> str:
        fingerprint = json.dumps(
            {
                "candidate_ir_id": candidate_ir_id,
                "block_snapshot_id": block_snapshot_id,
                "environment_snapshot_id": environment_snapshot_id,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return f"review-state-{hashlib.sha256(fingerprint).hexdigest()[:16]}"
