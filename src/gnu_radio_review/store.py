from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from gnu_radio_artifact_schema import validate_review_draft
from gnu_radio_flowgraph_ir import FlowgraphIrRecorder


class ReviewArtifactStore:
    """Persist reviews by content ID and find the review for one evidence state."""

    def __init__(self, latest_path: Path, history_dir: Path):
        self.latest_path = latest_path
        self.history_dir = history_dir

    def find_for_state(
        self,
        review_state_id: str,
        flowgraph_ir_id: str,
        block_snapshot_id: str,
        environment_snapshot_id: str,
    ) -> tuple[dict[str, Any], Path] | None:
        for path in self._paths():
            review = self._read(path)
            if review.get("review_state_id") == review_state_id:
                artifact = review.get("artifact")
                provenance = review.get("provenance")
                if (not isinstance(artifact, dict) or
                    artifact.get("status") != "advisory_unvalidated" or
                    artifact.get("review_id") != FlowgraphIrRecorder.content_id(
                        review, "dsp-review",
                    ) or
                    review.get("flowgraph_ir_id") != flowgraph_ir_id or
                    not isinstance(provenance, dict) or
                    provenance.get("block_snapshot_id") != block_snapshot_id or
                    provenance.get("environment_snapshot_id") != environment_snapshot_id):
                    raise ValueError("stored review does not match its evidence state")
                draft = dict(review)
                draft.pop("artifact", None)
                validate_review_draft(draft)
                return review, path
        return None

    def save(self, review: dict[str, Any]) -> Path:
        artifact = review.get("artifact")
        review_id = artifact.get("review_id") if isinstance(artifact, dict) else None
        if not isinstance(review_id, str) or not review_id:
            raise ValueError("review artifact.review_id is missing")
        self.history_dir.mkdir(parents=True, exist_ok=True)
        self.latest_path.parent.mkdir(parents=True, exist_ok=True)
        if self.latest_path.exists():
            previous = self._read(self.latest_path)
            previous_artifact = previous.get("artifact")
            previous_id = previous_artifact.get("review_id") if isinstance(previous_artifact, dict) else None
            if not isinstance(previous_id, str) or not previous_id:
                raise ValueError("current review artifact.review_id is missing")
            previous_path = self.history_dir / f"{previous_id}.json"
            if not previous_path.exists():
                previous_path.write_text(
                    json.dumps(previous, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
        versioned_path = self.history_dir / f"{review_id}.json"
        serialized = json.dumps(review, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        if versioned_path.exists() and versioned_path.read_text(encoding="utf-8") != serialized:
            raise ValueError(f"review history collision for {review_id}")
        versioned_path.write_text(serialized, encoding="utf-8")
        self.latest_path.write_text(serialized, encoding="utf-8")
        return versioned_path

    def _paths(self) -> list[Path]:
        paths: list[Path] = []
        if self.latest_path.exists():
            paths.append(self.latest_path)
        if self.history_dir.exists():
            paths.extend(
                path
                for path in sorted(self.history_dir.glob("dsp-review-*.json"))
                if path != self.latest_path
            )
        return paths

    @staticmethod
    def _read(path: Path) -> dict[str, Any]:
        document = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(document, dict):
            raise ValueError(f"{path} must contain a JSON object")
        return document
