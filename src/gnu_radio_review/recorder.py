from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Callable

from gnu_radio_artifact_schema import validate_review_draft

from .context import ReviewContextBuilder
from .hardware import hardware_review_issues


class DspReviewRecorder:
    """Record a review opinion without treating it as DSP validation."""
    def __init__(self, clock: Callable[[], datetime] | None = None):
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def record(
        self,
        document: dict[str, Any],
        flowgraph_ir: dict[str, Any],
        block_index: dict[str, Any],
        environment: dict[str, Any],
        task_spec: dict[str, Any] | None = None,
        active_ir: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        context = ReviewContextBuilder().build(
            flowgraph_ir, block_index, environment, task_spec, active_ir,
        )
        validate_review_draft(document)
        if document.get("flowgraph_ir_id") != context["flowgraph_ir_id"]:
            raise ValueError("flowgraph_ir_id does not match the current flowgraph")
        if context["task_spec_id"] is not None:
            for field in ("task_spec_id", "active_ir_epoch", "review_state_id"):
                if document.get(field) != context[field]:
                    raise ValueError(f"{field} does not match the current trusted review context")

        provenance = document.get("provenance")
        if provenance.get("block_snapshot_id") != context["block_snapshot_id"]:
            raise ValueError("block_snapshot_id does not match the review context")
        if provenance.get("environment_snapshot_id") != context["environment_snapshot_id"]:
            raise ValueError("environment_snapshot_id does not match the review context")
        issues = hardware_review_issues(flowgraph_ir, block_index, environment)
        if document["verdict"] == "plausible" and issues:
            raise ValueError(f"hardware review prevents plausible verdict: {issues}")

        artifact = copy.deepcopy(document)
        if context.get("task_binding"):
            artifact["task_binding"] = context["task_binding"]
        artifact["review_state_id"] = context["review_state_id"]
        if context["task_spec_id"] is not None:
            artifact["task_spec_id"] = context["task_spec_id"]
            artifact["active_ir_epoch"] = context["active_ir_epoch"]
        fingerprint = json.dumps(
            artifact,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        artifact["artifact"] = {
            "review_id": f"dsp-review-{hashlib.sha256(fingerprint).hexdigest()[:16]}",
            "recorded_at": self.clock().astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "status": "advisory_unvalidated",
            "checked": [
                "review_contract",
                "flowgraph_content_identity",
                "block_snapshot_identity",
                "environment_snapshot_identity",
                "hardware_binding_snapshot_comparison",
            ],
            "not_checked": [
                "dsp_correctness",
                "grc_generation",
                "flowgraph_compilation",
                "simulation_metrics",
                "runtime_safety",
            ],
        }
        return artifact
