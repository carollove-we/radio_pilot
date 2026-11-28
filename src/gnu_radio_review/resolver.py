from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from gnu_radio_artifact_schema import (
    validate_clearance_artifact,
    validate_review_draft,
)
from gnu_radio_flowgraph_ir import FlowgraphIrRecorder, FlowgraphReferenceValidator
from gnu_radio_flowgraph_ir.current import require_current_ir
from gnu_radio_validation import read_json

from .clearance import ReviewerClearanceRecorder
from .context import ReviewContextBuilder
from .hardware import hardware_review_issues
from .task_spec import TaskSpecStore


class ReviewerClearanceResolver:
    """Resolve a clearance to the exact immutable IR it authorizes."""

    def resolve_from_history(
        self,
        clearance: dict[str, Any],
        flowgraph_history_dir: Path,
        review_history_dir: Path,
        block_index: dict[str, Any],
        environment: dict[str, Any],
    ) -> dict[str, Any]:
        validate_clearance_artifact(clearance)
        state_dir = flowgraph_history_dir.parent
        if review_history_dir.parent != state_dir:
            raise ValueError("flowgraph and review history must belong to the same task")
        task_spec = TaskSpecStore().load(state_dir)
        active_ir = require_current_ir(state_dir, clearance["flowgraph_ir_id"])
        if active_ir is None:
            raise ValueError("clearance resolution requires an active IR generation")
        if clearance.get("task_spec_id") != task_spec["task_spec_id"]:
            raise ValueError("clearance TaskSpec is not the current user request")
        if clearance.get("active_ir_epoch") != active_ir["epoch"]:
            raise ValueError("clearance active IR epoch is stale")
        if active_ir.get("task_binding") and clearance.get("task_binding") != active_ir["task_binding"]:
            raise ValueError("clearance session/task/epoch binding is stale")
        flowgraph_ir_id = clearance["flowgraph_ir_id"]
        review_id = clearance["review_id"]
        flowgraph = self._read(
            flowgraph_history_dir / f"{flowgraph_ir_id}.json",
            "flowgraph history",
        )
        review = self._read(
            review_history_dir / f"{review_id}.json",
            "review history",
        )
        return self.resolve(
            clearance, flowgraph, review, block_index, environment,
            task_spec, active_ir,
        )

    def resolve(
        self,
        clearance: dict[str, Any],
        flowgraph: dict[str, Any],
        review: dict[str, Any],
        block_index: dict[str, Any],
        environment: dict[str, Any],
        task_spec: dict[str, Any] | None = None,
        active_ir: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        validate_clearance_artifact(clearance)
        clearance_artifact = clearance.get("artifact")
        if not isinstance(clearance_artifact, dict):
            raise ValueError("clearance artifact metadata is missing")
        if clearance_artifact.get("clearance_id") != ReviewerClearanceRecorder.content_id(
            clearance
        ):
            raise ValueError("clearance content does not match its clearance_id")

        flowgraph_ir_id = clearance["flowgraph_ir_id"]
        flowgraph_artifact = flowgraph.get("artifact")
        if not isinstance(flowgraph_artifact, dict):
            raise ValueError("flowgraph artifact metadata is missing")
        if flowgraph_artifact.get("ir_id") != flowgraph_ir_id:
            raise ValueError("resolved flowgraph does not match clearance flowgraph_ir_id")
        if FlowgraphIrRecorder.content_id(flowgraph, "flowgraph-ir") != flowgraph_ir_id:
            raise ValueError("resolved flowgraph content does not match its ir_id")
        flowgraph_draft = copy.deepcopy(flowgraph)
        flowgraph_draft.pop("artifact", None)
        FlowgraphReferenceValidator().validate(flowgraph_draft, block_index, environment)

        review_id = clearance["review_id"]
        review_artifact = review.get("artifact")
        if not isinstance(review_artifact, dict):
            raise ValueError("review artifact metadata is missing")
        if review_artifact.get("review_id") != review_id:
            raise ValueError("resolved review does not match clearance review_id")
        if FlowgraphIrRecorder.content_id(review, "dsp-review") != review_id:
            raise ValueError("resolved review content does not match its review_id")
        if review_artifact.get("status") != "advisory_unvalidated":
            raise ValueError("resolved review artifact status must be advisory_unvalidated")
        review_draft = copy.deepcopy(review)
        review_draft.pop("artifact", None)
        review_draft.pop("review_state_id", None)
        validate_review_draft(review_draft)

        context = ReviewContextBuilder().build(
            flowgraph, block_index, environment, task_spec, active_ir,
        )
        if context.get("task_binding"):
            if (clearance.get("task_binding") != context["task_binding"] or
                    review.get("task_binding") != context["task_binding"]):
                raise ValueError("approval session/task/epoch binding is stale")
        provenance = clearance["provenance"]
        expected = {
            "flowgraph_ir_id": context["flowgraph_ir_id"],
            "review_state_id": context["review_state_id"],
            "block_snapshot_id": context["block_snapshot_id"],
            "environment_snapshot_id": context["environment_snapshot_id"],
            "task_spec_id": context["task_spec_id"],
            "active_ir_epoch": context["active_ir_epoch"],
        }
        actual = {
            "flowgraph_ir_id": clearance["flowgraph_ir_id"],
            "review_state_id": clearance["review_state_id"],
            "block_snapshot_id": provenance["block_snapshot_id"],
            "environment_snapshot_id": provenance["environment_snapshot_id"],
            "task_spec_id": clearance.get("task_spec_id"),
            "active_ir_epoch": clearance.get("active_ir_epoch"),
        }
        if actual != expected:
            raise ValueError("clearance evidence state does not match resolved artifacts")
        if review.get("flowgraph_ir_id") != flowgraph_ir_id:
            raise ValueError("resolved review does not belong to the cleared flowgraph")
        if review.get("review_state_id") != clearance["review_state_id"]:
            raise ValueError("resolved review state does not match clearance")
        if context["task_spec_id"] is not None:
            if review.get("task_spec_id") != context["task_spec_id"]:
                raise ValueError("resolved review TaskSpec does not match current request")
            if review.get("active_ir_epoch") != context["active_ir_epoch"]:
                raise ValueError("resolved review active IR epoch is stale")
        if review.get("provenance") != provenance:
            raise ValueError("resolved review provenance does not match clearance")
        if review.get("verdict") != "plausible":
            raise ValueError("resolved review is not plausible")
        if clearance.get("experiment_action") != review.get("experiment_action"):
            raise ValueError("resolved review experiment_action does not match clearance")
        issues = hardware_review_issues(flowgraph, block_index, environment)
        if issues:
            raise ValueError(
                f"resolved hardware binding is not supported by environment: {issues}"
            )
        for field in ("contradictions", "questions"):
            if review.get(field) != []:
                raise ValueError(f"resolved review has non-empty {field}")

        return copy.deepcopy(flowgraph)

    @staticmethod
    def _read(path: Path, label: str) -> dict[str, Any]:
        try:
            document = read_json(path)
        except FileNotFoundError as error:
            raise ValueError(f"missing {label} artifact: {path}") from error
        if not isinstance(document, dict):
            raise ValueError(f"{path} must contain a JSON object")
        return document
