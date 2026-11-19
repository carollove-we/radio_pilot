from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Callable

from .embedded import expand_embedded_nodes
from .validator import FlowgraphReferenceValidator


class FlowgraphIrRecorder:
    """Record the Planner's exact formal IR after structural reference checks."""

    def __init__(
        self,
        clock: Callable[[], datetime] | None = None,
        validator: FlowgraphReferenceValidator | None = None,
    ):
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.validator = validator or FlowgraphReferenceValidator()

    def record(
        self,
        document: dict[str, Any],
        block_index: dict[str, Any],
        environment: dict[str, Any],
        parent_flowgraph: dict[str, Any] | None = None,
        source_review: dict[str, Any] | None = None,
        source_failure: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        document = expand_embedded_nodes(copy.deepcopy(document))
        document.setdefault("validation", {"status": "not_run"})
        checked = self.validator.validate(document, block_index, environment)
        lineage_checked = self._validate_revision_lineage(
            document, parent_flowgraph, source_review, source_failure
        )

        artifact = copy.deepcopy(document)
        artifact["artifact"] = {
            "ir_id": self.content_id(document, "flowgraph-ir"),
            "recorded_at": self.clock()
            .astimezone(timezone.utc)
            .isoformat()
            .replace("+00:00", "Z"),
            "status": "flowgraph_unvalidated",
            "checked": checked + (["revision_lineage"] if lineage_checked else []),
            "not_checked": [
                "dsp_correctness",
                "sample_rate_consistency",
                "grc_generation",
                "grc_compilation",
                "simulation",
                "runtime_safety",
            ],
        }
        return artifact

    @staticmethod
    def _validate_revision_lineage(
        document: dict[str, Any],
        parent_flowgraph: dict[str, Any] | None,
        source_review: dict[str, Any] | None,
        source_failure: dict[str, Any] | None,
    ) -> bool:
        lineage = document.get("lineage")
        if lineage is None:
            return False
        if parent_flowgraph is None:
            raise ValueError(
                "a revised flowgraph requires the current parent flowgraph"
            )

        parent_artifact = parent_flowgraph.get("artifact")
        if not isinstance(parent_artifact, dict):
            raise ValueError("revision parent must be a recorded artifact")
        parent_ir_id = parent_artifact.get("ir_id")
        if parent_ir_id != FlowgraphIrRecorder.content_id(
            parent_flowgraph, "flowgraph-ir"
        ):
            raise ValueError("parent flowgraph content does not match its ir_id")
        if lineage.get("parent_flowgraph_ir_id") != parent_ir_id:
            raise ValueError(
                "lineage.parent_flowgraph_ir_id does not match the current flowgraph"
            )
        if "source_review_id" in lineage:
            if source_review is None:
                raise ValueError("lineage source review is missing")
            source_review_id = source_review.get("artifact", {}).get("review_id")
            if source_review_id != FlowgraphIrRecorder.content_id(source_review, "dsp-review"):
                raise ValueError("source review content does not match its review_id")
            if lineage["source_review_id"] != source_review_id:
                raise ValueError("lineage.source_review_id does not match the current review")
            if source_review.get("flowgraph_ir_id") != parent_ir_id:
                raise ValueError("source review does not belong to the parent flowgraph")
        declared_failure = lineage.get("source_failure")
        if declared_failure is not None:
            if source_failure is None or any(
                source_failure.get(key) != declared_failure.get(key)
                for key in ("kind", "artifact_id")
            ) or source_failure.get("flowgraph_ir_id") != parent_ir_id:
                raise ValueError("lineage source failure is missing or does not match verified evidence")
            if declared_failure["kind"] in {"experiment_review"}:
                finding_codes = source_failure.get("finding_codes")
                if (not isinstance(finding_codes, list) or not finding_codes or
                    not lineage.get("addressed_findings") or
                    not set(lineage["addressed_findings"]).issubset(finding_codes)):
                    raise ValueError("lineage addressed findings do not match verified review findings")

        revised_content = copy.deepcopy(document)
        revised_content.pop("lineage", None)
        revised_content.pop("artifact", None)
        parent_content = copy.deepcopy(parent_flowgraph)
        parent_content.pop("lineage", None)
        parent_content.pop("artifact", None)
        if revised_content == parent_content:
            raise ValueError("revised flowgraph does not change flowgraph content")
        return True

    @staticmethod
    def content_id(document: dict[str, Any], prefix: str) -> str:
        content = copy.deepcopy(document)
        content.pop("artifact", None)
        if prefix == "flowgraph-ir":
            expand_embedded_nodes(content)
            content.setdefault("validation", {"status": "not_run"})
        fingerprint = json.dumps(
            content,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return f"{prefix}-{hashlib.sha256(fingerprint).hexdigest()[:16]}"
