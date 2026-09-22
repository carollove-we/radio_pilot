from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Callable

from .context import ReviewContextBuilder


class DspReviewRecorder:
    """Record a review opinion without treating it as DSP validation."""

    SCHEMA_VERSION = "dsp-review/v1"
    VERDICTS = {"revise", "experiment_required", "blocked", "plausible"}
    LIST_FIELDS = (
        "confirmed_facts",
        "contradictions",
        "risks",
        "alternatives",
        "required_experiments",
        "questions",
    )
    FORBIDDEN_FIELDS = {"approved", "artifact", "confidence", "validated"}

    def __init__(self, clock: Callable[[], datetime] | None = None):
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def record(
        self,
        document: dict[str, Any],
        candidate_ir: dict[str, Any],
        block_index: dict[str, Any],
        environment: dict[str, Any],
    ) -> dict[str, Any]:
        context = ReviewContextBuilder().build(candidate_ir, block_index, environment)
        if not isinstance(document, dict):
            raise ValueError("DSP review must be a JSON object")
        forbidden = sorted(self.FORBIDDEN_FIELDS.intersection(document))
        if forbidden:
            raise ValueError(f"DSP review contains forbidden fields: {', '.join(forbidden)}")
        if document.get("schema_version") != self.SCHEMA_VERSION:
            raise ValueError(f"schema_version must be {self.SCHEMA_VERSION}")
        if document.get("candidate_ir_id") != context["candidate_ir_id"]:
            raise ValueError("candidate_ir_id does not match the current candidate")

        provenance = document.get("provenance")
        if not isinstance(provenance, dict):
            raise ValueError("provenance must be an object")
        if provenance.get("block_snapshot_id") != context["block_snapshot_id"]:
            raise ValueError("block_snapshot_id does not match the review context")
        if provenance.get("environment_snapshot_id") != context["environment_snapshot_id"]:
            raise ValueError("environment_snapshot_id does not match the review context")

        verdict = document.get("verdict")
        if verdict not in self.VERDICTS:
            allowed = ", ".join(sorted(self.VERDICTS))
            raise ValueError(f"verdict must be one of: {allowed}")
        summary = document.get("summary")
        if not isinstance(summary, str) or not summary.strip():
            raise ValueError("summary must be a non-empty string")
        for field in self.LIST_FIELDS:
            if not isinstance(document.get(field), list):
                raise ValueError(f"{field} must be an array")
        if verdict == "plausible":
            for field in ("contradictions", "required_experiments", "questions"):
                if document[field]:
                    raise ValueError(f"plausible review requires an empty {field} array")

        review_scope = document.get("review_scope")
        if not isinstance(review_scope, dict):
            raise ValueError("review_scope must be an object")
        if review_scope.get("status") != "advisory_unvalidated":
            raise ValueError("review_scope.status must be advisory_unvalidated")
        statement = review_scope.get("statement")
        if not isinstance(statement, str) or not statement.strip():
            raise ValueError("review_scope.statement must be a non-empty string")

        artifact = copy.deepcopy(document)
        artifact["review_state_id"] = context["review_state_id"]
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
                "candidate_content_identity",
                "block_snapshot_identity",
                "environment_snapshot_identity",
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
