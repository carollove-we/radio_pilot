from __future__ import annotations

import copy
import hashlib
import json
from typing import Any

from gnu_radio_artifact_schema import FLOWGRAPH_SCHEMA_VERSION
from gnu_radio_flowgraph_ir import FlowgraphIrRecorder
from gnu_radio_flowgraph_ir.embedded import EPB_ID
from gnu_radio_flowgraph_ir.validator import FlowgraphReferenceValidator
from gnu_radio_hardware.capabilities import plan

from .hardware import hardware_review_advisories, hardware_review_issues


class ReviewContextBuilder:
    """Build the reviewer's evidence bundle from recorded, current artifacts."""

    SCHEMA_VERSION = "dsp-review-context/v1"

    def build(
        self,
        flowgraph_ir: dict[str, Any],
        block_index: dict[str, Any],
        environment: dict[str, Any],
        task_spec: dict[str, Any] | None = None,
        active_ir: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(flowgraph_ir, dict):
            raise ValueError("flowgraph IR must be a JSON object")
        if flowgraph_ir.get("schema_version") != FLOWGRAPH_SCHEMA_VERSION:
            raise ValueError(f"flowgraph schema_version must be {FLOWGRAPH_SCHEMA_VERSION}")

        artifact = flowgraph_ir.get("artifact")
        if not isinstance(artifact, dict):
            raise ValueError("flowgraph artifact metadata is missing")
        flowgraph_ir_id = artifact.get("ir_id")
        if not isinstance(flowgraph_ir_id, str) or not flowgraph_ir_id:
            raise ValueError("flowgraph artifact.ir_id must be a non-empty string")
        if artifact.get("status") != "flowgraph_unvalidated":
            raise ValueError("flowgraph artifact status must be flowgraph_unvalidated")
        if flowgraph_ir_id != FlowgraphIrRecorder.content_id(flowgraph_ir, "flowgraph-ir"):
            raise ValueError("flowgraph_ir_id does not match flowgraph content")

        block_snapshot_id = block_index.get("snapshot_id")
        environment_snapshot_id = environment.get("snapshot_id")
        if not isinstance(block_snapshot_id, str) or not block_snapshot_id:
            raise ValueError("block index snapshot_id is missing")
        if not isinstance(environment_snapshot_id, str) or not environment_snapshot_id:
            raise ValueError("environment snapshot_id is missing")

        provenance = flowgraph_ir.get("provenance")
        if not isinstance(provenance, dict):
            raise ValueError("flowgraph provenance must be an object")
        if provenance.get("block_snapshot_id") != block_snapshot_id:
            raise ValueError("flowgraph block_snapshot_id does not match the current block index")
        if provenance.get("environment_snapshot_id") != environment_snapshot_id:
            raise ValueError("flowgraph environment_snapshot_id does not match the current environment snapshot")

        blocks = block_index.get("blocks")
        if not isinstance(blocks, list):
            raise ValueError("block index blocks must be an array")
        blocks_by_id = {
            block.get("id"): block
            for block in blocks
            if isinstance(block, dict) and isinstance(block.get("id"), str)
        }

        nodes = flowgraph_ir.get("nodes")
        if not isinstance(nodes, list) or not nodes:
            raise ValueError("flowgraph nodes must be a non-empty array")
        selected_block_descriptions: list[dict[str, Any]] = []
        seen_block_ids: set[str] = set()
        for node in nodes:
            if not isinstance(node, dict):
                raise ValueError("each flowgraph node must be an object")
            block_id = node.get("block_id")
            if block_id == EPB_ID:
                continue
            if block_id not in blocks_by_id:
                raise ValueError(f"flowgraph references unknown block id: {block_id}")
            if block_id not in seen_block_ids:
                selected_block_descriptions.append(copy.deepcopy(blocks_by_id[block_id]))
                seen_block_ids.add(block_id)

        intent = flowgraph_ir.get("intent")
        if not isinstance(intent, str) or not intent.strip():
            raise ValueError("flowgraph intent must be a non-empty string")

        task_spec_id: str | None = None
        request = intent
        if task_spec is not None:
            task_spec_id = task_spec.get("task_spec_id")
            if not isinstance(task_spec_id, str) or not task_spec_id.startswith("task-spec-"):
                raise ValueError("trusted TaskSpec ID is missing")
            from .task_spec import TaskSpecStore
            if task_spec_id != TaskSpecStore.content_id(task_spec):
                raise ValueError("trusted TaskSpec content does not match its ID")
            request = TaskSpecStore.request_text(task_spec)
            if not request.strip():
                raise ValueError("trusted TaskSpec request is empty")

        active_ir_epoch: int | None = None
        if active_ir is not None:
            if active_ir.get("flowgraph_ir_id") != flowgraph_ir_id:
                raise ValueError("flowgraph IR is not the active task design")
            active_ir_epoch = active_ir.get("epoch")
            if (not isinstance(active_ir_epoch, int) or isinstance(active_ir_epoch, bool)
                    or active_ir_epoch < 1):
                raise ValueError("active IR epoch is invalid")

        binding = None
        if task_spec is not None and task_spec.get("schema_version") == "task-spec/v4":
            binding = {"session_id": task_spec["source_session_id"],
                       "task_id": task_spec["task_id"], "epoch": active_ir_epoch}
            if active_ir is None or active_ir.get("task_binding") != binding:
                raise ValueError("active IR session/task/epoch binding is invalid")

        return {
            "schema_version": self.SCHEMA_VERSION,
            "request": request,
            "request_source": "trusted_task_spec" if task_spec_id else "planner_intent_legacy",
            "planner_intent": intent,
            "task_spec_id": task_spec_id,
            "active_ir_epoch": active_ir_epoch,
            **({"task_binding": binding} if binding else {}),
            "flowgraph_ir_id": flowgraph_ir_id,
            "review_state_id": self._review_state_id(
                flowgraph_ir_id,
                block_snapshot_id,
                environment_snapshot_id,
                task_spec_id,
                active_ir_epoch,
                binding,
            ),
            "block_snapshot_id": block_snapshot_id,
            "environment_snapshot_id": environment_snapshot_id,
            "flowgraph_ir": copy.deepcopy(flowgraph_ir),
            "selected_block_descriptions": selected_block_descriptions,
            "resolved_ports": FlowgraphReferenceValidator().resolve_ports(flowgraph_ir, block_index),
            "environment": copy.deepcopy(environment),
            "hardware_preflight": (plan(flowgraph_ir, block_index, environment)
                                   if flowgraph_ir["hardware_binding"]["required"] else None),
            "hardware_review_issues": hardware_review_issues(
                flowgraph_ir, block_index, environment,
            ),
            "hardware_advisories": hardware_review_advisories(
                flowgraph_ir, block_index, environment,
            ),
        }

    @staticmethod
    def _review_state_id(
        flowgraph_ir_id: str,
        block_snapshot_id: str,
        environment_snapshot_id: str,
        task_spec_id: str | None = None,
        active_ir_epoch: int | None = None,
        task_binding: dict | None = None,
    ) -> str:
        fingerprint = json.dumps(
            {
                "flowgraph_ir_id": flowgraph_ir_id,
                "block_snapshot_id": block_snapshot_id,
                "environment_snapshot_id": environment_snapshot_id,
                "task_spec_id": task_spec_id,
                "active_ir_epoch": active_ir_epoch,
                **({"task_binding": task_binding} if task_binding else {}),
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return f"review-state-{hashlib.sha256(fingerprint).hexdigest()[:16]}"
