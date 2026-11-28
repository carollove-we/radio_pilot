from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from gnu_radio_artifact_schema import (
    CLEARANCE_SCHEMA_VERSION,
    validate_clearance_artifact,
)

from .context import ReviewContextBuilder
from .hardware import hardware_review_issues


class ReviewerClearanceRecorder:
    """Issue a thin manifest binding a plausible review to one immutable IR."""

    def __init__(self, clock: Callable[[], datetime] | None = None):
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def record(
        self,
        flowgraph_ir: dict[str, Any],
        review: dict[str, Any],
        block_index: dict[str, Any],
        environment: dict[str, Any],
        task_spec: dict[str, Any] | None = None,
        active_ir: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        context = ReviewContextBuilder().build(
            flowgraph_ir, block_index, environment, task_spec, active_ir,
        )
        review_artifact = review.get("artifact")
        if not isinstance(review_artifact, dict):
            raise ValueError("review artifact metadata is missing")
        review_id = review_artifact.get("review_id")
        if not isinstance(review_id, str) or not review_id:
            raise ValueError("review artifact.review_id is missing")
        if review_id != self._review_id(review):
            raise ValueError("review content does not match its review_id")
        if review.get("flowgraph_ir_id") != context["flowgraph_ir_id"]:
            raise ValueError("review does not belong to the current flowgraph")
        if review.get("review_state_id") != context["review_state_id"]:
            raise ValueError("review state does not match the current flowgraph evidence")
        if context["task_spec_id"] is not None:
            for field in ("task_spec_id", "active_ir_epoch"):
                if review.get(field) != context[field]:
                    raise ValueError(f"review {field} does not match the current trusted context")
        if context.get("task_binding") and review.get("task_binding") != context["task_binding"]:
            raise ValueError("review session/task/epoch binding is stale")
        if review.get("verdict") != "plausible":
            raise ValueError("only a plausible review can clear a flowgraph for simulation")
        issues = hardware_review_issues(flowgraph_ir, block_index, environment)
        if issues:
            raise ValueError(f"hardware review prevents simulation clearance: {issues}")
        for field in ("contradictions", "questions"):
            if review.get(field) != []:
                raise ValueError(f"review clearance requires an empty {field} array")

        clearance: dict[str, Any] = {
            "schema_version": CLEARANCE_SCHEMA_VERSION,
            "flowgraph_ir_id": context["flowgraph_ir_id"],
            "review_id": review_id,
            "review_state_id": context["review_state_id"],
            "provenance": {
                "block_snapshot_id": context["block_snapshot_id"],
                "environment_snapshot_id": context["environment_snapshot_id"],
            },
            "clearance": {
                "status": "reviewer_cleared_for_simulation",
                "statement": "Reviewer found no blocking counterexample; compilation and simulation have not run.",
            },
        }
        if review.get("experiment_action"):
            clearance["experiment_action"] = copy.deepcopy(review["experiment_action"])
        if context["task_spec_id"] is not None:
            clearance["task_spec_id"] = context["task_spec_id"]
            clearance["active_ir_epoch"] = context["active_ir_epoch"]
        if context.get("task_binding"):
            clearance["task_binding"] = context["task_binding"]
        clearance["artifact"] = {
            "clearance_id": self.content_id(clearance),
            "recorded_at": self.clock().astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "status": "reviewer_cleared_for_simulation",
            "checked": [
                "flowgraph_content_identity",
                "review_identity",
                "review_state_identity",
                "reviewer_clearance_contract",
            ],
            "not_checked": [
                "grc_generation",
                "flowgraph_compilation",
                "simulation_metrics",
                "runtime_safety",
            ],
        }
        validate_clearance_artifact(clearance)
        return clearance

    @staticmethod
    def content_id(clearance: dict[str, Any]) -> str:
        document = copy.deepcopy(clearance)
        document.pop("artifact", None)
        fingerprint = json.dumps(
            document,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return f"review-clearance-{hashlib.sha256(fingerprint).hexdigest()[:16]}"

    @staticmethod
    def _review_id(review: dict[str, Any]) -> str:
        document = copy.deepcopy(review)
        document.pop("artifact", None)
        fingerprint = json.dumps(
            document,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return f"dsp-review-{hashlib.sha256(fingerprint).hexdigest()[:16]}"
