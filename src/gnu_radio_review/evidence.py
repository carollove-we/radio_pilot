"""Compact stage evidence, immutable large objects and session-bound read receipts."""

from __future__ import annotations

import ast
import copy
import hashlib
import json
import re
import secrets
from collections import Counter
from pathlib import Path

from gnu_radio_flowgraph_ir.current import write_pointer
from gnu_radio_validation import depend, file_digest, read_json, read_text

# OpenCode 1.18.31 Truncate.MAX_BYTES; compact output is one physical line.
MAX_OUTPUT_BYTES = 51200


def output_budget() -> int:
    """Use the project's OpenCode byte limit, with its installed default."""
    config = Path(__file__).resolve().parents[2] / "opencode.json"
    limit = (
        read_json(config).get("tool_output", {}).get("max_bytes", MAX_OUTPUT_BYTES)
        if config.exists()
        else MAX_OUTPUT_BYTES
    )
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1024:
        raise EvidenceError("tool_output.max_bytes must be at least 1024")
    return limit


def encoded(value) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    ).encode()


def digest(value) -> str:
    return hashlib.sha256(encoded(value)).hexdigest()


class EvidenceError(ValueError):
    def __init__(self, message: str, **details):
        super().__init__(message)
        self.details = {"recover_with": "gnu-radio-context_read", **details}


def chunk_response(data: bytes, base: dict, start: int, limit: int, reserve=256) -> dict:
    result = {**base, "start_byte": start, "content": json.loads(data),
              "end_byte": len(data), "artifact_complete": True, "next_cursor": None}
    if start or len(encoded(result)) + reserve > limit:
        remaining = data[start:].decode()
        low, high = 0, len(remaining)
        while low < high:
            size = (low + high + 1) // 2
            probe = {**base, "start_byte": start, "content": remaining[:size],
                     "encoding": "json-text", "end_byte": start + len(remaining[:size].encode()),
                     "artifact_complete": False, "next_cursor": "0" * 32}
            if len(encoded(probe)) + reserve <= limit:
                low = size
            else:
                high = size - 1
        if low == 0 and remaining:
            raise EvidenceError("artifact metadata exceeds output budget")
        complete = low == len(remaining)
        result = {**base, "start_byte": start, "content": remaining[:low], "encoding": "json-text",
                  "end_byte": start + len(remaining[:low].encode()), "artifact_complete": complete,
                  "next_cursor": None if complete else secrets.token_hex(16)}
    return result


def reference_index(spec: dict) -> dict:
    if spec.get("schema_version") == "task-spec/v4":
        return {"task_spec_id": spec["task_spec_id"], "design_id": spec["design_id"],
                "requirement_ids": [r["id"] for r in spec["requirements"]]}
    return {
        "task_spec_id": spec["task_spec_id"],
        "original_user_message_id": spec["messages"][0]["message_id"],
        "latest_user_message_id": spec["messages"][-1]["message_id"],
        **({"requirement_ids": [r["id"] for r in spec["requirements"]],
            "design_id": spec["design_id"]} if spec.get("schema_version") == "task-spec/v4" else {}),
        "answered_clarification_refs": [
            f"{item['message_id']}:{item['call_id']}:{index}"
            for item in spec.get("clarifications", [])
            for index, answers in enumerate(item["answers"])
            if any(value.strip() for value in answers)
        ],
    }


def _missing_sources(value, path="") -> list[str]:
    if isinstance(value, dict):
        return ([path] if value.get("truncated") is True else []) + [
            name
            for key, item in value.items()
            for name in _missing_sources(item, f"{path}/{key}")
        ]
    if isinstance(value, list):
        return [
            name
            for i, item in enumerate(value)
            for name in _missing_sources(item, f"{path}/{i}")
        ]
    return []


def artifact_ref(value: dict) -> dict:
    metadata = {**value, **value.get("artifact", {})}
    document = value.get("document", value)
    return {
        "ids": {k: v for k, v in metadata.items() if k.endswith("_id")},
        "sha256": digest(value),
        "conclusion": document.get("summary", document.get("verdict", "recorded")),
    }


def _deduplicate(content: dict) -> dict:
    """Repeated nodes and implementation excerpts use ordinary local JSON refs."""
    counts = Counter()
    values = {}

    def collect(value):
        if isinstance(value, dict):
            if "id" in value and "block_id" in value:
                key = digest(value)
                counts[key] += 1
                values[key] = value
            if isinstance(value.get("source"), str) and "sha256" in value:
                key = digest(value["source"])
                counts[key] += 1
                values[key] = value["source"]
            for item in value.values():
                collect(item)
        elif isinstance(value, list):
            for item in value:
                collect(item)

    collect(content)
    shared = {key: value for key, value in values.items() if counts[key] > 1}
    if not shared:
        return content

    def replace(value):
        if isinstance(value, dict):
            if "id" in value and "block_id" in value:
                key = digest(value)
                if key in shared:
                    return {"$ref": f"#/definitions/{key}"}
            return {
                k: (
                    {"$ref": f"#/definitions/{digest(v)}"}
                    if k == "source"
                    and isinstance(v, str)
                    and "sha256" in value
                    and digest(v) in shared
                    else replace(v)
                )
                for k, v in value.items()
            }
        return [replace(v) for v in value] if isinstance(value, list) else value

    return {**replace(content), "definitions": shared}


def _complete_sources(value):
    """Recover oversized catalog excerpts only from the exact recorded source file."""
    if isinstance(value, dict):
        if (
            value.get("truncated") is True
            and {"source", "sha256", "path", "line"} <= value.keys()
        ):
            try:
                path = Path(value["path"])
                if file_digest(path) == value["sha256"]:
                    source = read_text(path)
                    node = next(
                        n for n in ast.parse(source).body if n.lineno == value["line"]
                    )
                    excerpt = ast.get_source_segment(source, node)
                    if excerpt and excerpt.startswith(value["source"]):
                        value.update(source=excerpt, truncated=False)
            except (OSError, SyntaxError, StopIteration, UnicodeError):
                pass  # Keep truncated=true: named missing evidence prevents approval.
        for item in value.values():
            _complete_sources(item)
    elif isinstance(value, list):
        for item in value:
            _complete_sources(item)


def bundle(scope: str, context: dict, spec: dict, stage: str | None = None) -> dict:
    stage = (
        stage
        or (
            context.get("workflow", {}).get("phase", "planning")
            if scope == "task"
            else None
        )
        or {
            "task": "planning",
            "original": "original_review",
            "core": "core_review",
            "experiment": "experiment_review",
        }[scope]
    )
    content = copy.deepcopy(
        {
            key: value
            for key, value in context.items()
            if key
            not in {
                "core_review",
                "core_review_required",
                "review",
                "review_required",
                "task_spec",
                "existing_review",
                "request",
                "planner_intent",
                "references",
                "scope",
            }
        }
    )
    _complete_sources(content)
    if "environment" in content:
        content["environment"].pop("captured_at", None)
    prerequisites = {}
    # An approved upstream decision is a provenance-bound reference, not another
    # copy of its full review. Own decisions never change their evidence version.
    for key in ("original_approval", "core_review"):
        if context.get(key) and (key != "core_review" or scope == "experiment"):
            prerequisites[key] = artifact_ref(context[key])
            if key == "original_approval":
                prerequisites[key]["conclusion"] = (
                    "Original review plausible; current clearance"
                )
    if prerequisites:
        content["prerequisites"] = prerequisites
    if scope in {"core", "experiment"}:
        content.pop("original_approval", None)
        core = content.get("core")
        experiment = content.get("experiment")
        if scope == "core":
            content.pop("fixture_contract", None)
            content.pop("measurement_contract", None)
        else:
            complete_original = stage == "experiment_design" or (
                stage == "experiment_review" and (not experiment or
                    experiment["document"].get("schema_version") in {"dsp-experiment/v2", "dsp-experiment/v3"})
            )
            original = content.pop("original_ir", None) if not complete_original else None
            if original:
                selected = set(core["document"]["core_node_ids"]) if core else set()
                # The approved projection supplies core nodes; retain original
                # boundary endpoints for adapter and source-assumption checks.
                endpoints = {
                    edge[k]["node"]
                    for edge in original["connections"]
                    if (edge["from"]["node"] in selected)
                    != (edge["to"]["node"] in selected)
                    for k in ("from", "to")
                }
                content["original_comparison"] = {
                    **artifact_ref(original),
                    "intent": original.get("intent"),
                    "boundary_nodes": [
                        n for n in original["nodes"] if n["id"] in endpoints - selected
                    ],
                }
            if experiment:
                # The core and simulation graph are first-class siblings, each
                # included once; experiment.document retains the ENTIRE method.
                content["experiment"] = {
                    k: v
                    for k, v in experiment.items()
                    if k not in {"core", "simulation_flowgraph"}
                }
                if experiment["document"].get("schema_version") == "dsp-experiment/v3":
                    content["experiment"]["document"].pop("simulation_flowgraph", None)
                content["simulation_graph"] = experiment["simulation_flowgraph"]
        blocks = content.get("block_descriptions", [])
        if core and stage != "core_selection":
            needed = {n["block_id"] for n in core["core"]["nodes"]}
            if scope == "core":
                boundary_ids = {
                    edge[end]["node"]
                    for kind in ("boundary_inputs", "boundary_outputs")
                    for edge in core["core"][kind]
                    for end in ("from", "to")
                }
                needed.update(
                    node["block_id"]
                    for node in content["original_ir"]["nodes"]
                    if node["id"] in boundary_ids
                )
            if experiment:
                needed.update(
                    n["block_id"] for n in experiment["simulation_flowgraph"]["nodes"]
                )
            content["block_descriptions"] = list(
                {b["id"]: b for b in blocks if b["id"] in needed}.values()
            )
    from .stages import STAGES, assignment

    definition = (
        assignment(stage)
        if stage in STAGES and scope != "task"
        else {"role": "gnu-radio-block-planner", "reader_scope": "task"}
    )
    if scope in {"task", "original"}:
        from gnu_radio_hardware.capabilities import overview

        content["runtime_capabilities"] = overview()
    return _deduplicate(
        {
            **content,
            "scope": scope,
            "stage": stage,
            "assignment": definition,
            "references": reference_index(spec),
            "task_spec": spec,
        }
    )


def read_coverage(state_dir: Path, session: str, scope: str) -> dict:
    """Read the reader's frozen version without refreshing facts or writing a ledger."""
    key = hashlib.sha256(session.encode()).hexdigest()
    record = read_json(state_dir / "review-evidence" / key / f"{scope}.json")
    context_id = record.get("context_id", "")
    if record.get("session_id") != session or not re.fullmatch(r"[a-f0-9]{64}", context_id):
        raise EvidenceError("invalid read coverage record", scope=scope)
    base = state_dir / "review-evidence" / "contexts"
    saved = read_json(base / f"{context_id}.json")
    content = saved["content"]
    if digest(content) != context_id:
        raise EvidenceError("read coverage context changed", scope=scope)
    reader = EvidenceReader(state_dir, scope, content, content["task_spec"], assembled=True)
    result = reader.coverage(record)
    current = base / f"current-{record['stage'] if scope != 'task' else 'task'}.json"
    if current.exists() and read_json(current).get("context_id") != context_id:
        result.update(complete=False, missing=["context_version"])
    return result


class EvidenceReader:
    def __init__(
        self,
        state_dir: Path,
        scope: str,
        context: dict,
        spec: dict,
        *,
        assembled=False,
        stage=None,
    ):
        self.state_dir, self.scope, self.spec = state_dir, scope, spec
        self.limit = output_budget()
        if not assembled:
            if spec.get("schema_version") == "task-spec/v4":
                from .task_spec import TaskSpecStore
                from gnu_radio_flowgraph_ir.current import task_binding
                context = {**context, "task_binding": task_binding(state_dir),
                           "requirement_sources": TaskSpecStore().requirement_sources(state_dir, spec)}
            from .sources import source_evidence

            external = source_evidence(state_dir, scope)
            if external:
                context = {**context, "external_evidence": external}
        self.content = (
            context
            if assembled
            else bundle(scope, context, spec, stage)
        )
        self.data = encoded(self.content)
        self.context_id = hashlib.sha256(self.data).hexdigest()
        self.stage = self.content["stage"]
        from .stages import STAGES

        produced = STAGES[self.stage][3] if self.stage in STAGES else None
        self.unavailable = _missing_sources(self.content) + [
            key
            for key in ("core", "experiment")
            if key != produced and key in self.content and self.content[key] is None
        ]
        self.objects = {}
        self.root = copy.deepcopy(self.content)
        # Split only when the ACTUAL serialized response exceeds the tool budget.
        # Large semantic objects remain immutable and separately addressable.
        while (
            len(encoded(self._response(self.root, self.objects)))
            + len(encoded([*self.objects, *self.unavailable]))
            + 128
            > self.limit
        ):
            candidates = [
                (len(encoded(v)), k)
                for k, v in self.root.items()
                if not (isinstance(v, dict) and "$artifact" in v)
            ]
            if not candidates:
                raise EvidenceError(
                    "evidence manifest exceeds output budget", scope=scope
                )
            _, key = max(candidates)
            value = self.root[key]
            identity = "evidence-" + digest(value)
            self.objects[identity] = encoded(value)
            self.root[key] = {"$artifact": identity, "sha256": digest(value)}

    def _response(self, content, objects) -> dict:
        return {
            "task_id": self.spec["task_id"],
            "scope": self.scope,
            "stage": self.stage,
            "context_id": self.context_id,
            "content": content,
            "required_artifacts": [
                {
                    "artifact_id": key,
                    "sha256": key.removeprefix("evidence-"),
                    "bytes": len(data),
                }
                for key, data in objects.items()
            ],
            "complete": False,
        }

    def _path(self, session: str) -> Path:
        if not session:
            raise EvidenceError("host session ID is required", scope=self.scope)
        key = hashlib.sha256(session.encode()).hexdigest()
        return self.state_dir / "review-evidence" / key / f"{self.scope}.json"

    def _progress(self, session: str, agent: str) -> tuple[Path, dict]:
        from .reads import ledger

        path = self._path(session)
        depend(path)
        record = read_json(path) if path.exists() else {}
        if record.get("context_id") != self.context_id or record.get("agent") != agent:
            record = {
                "context_id": self.context_id,
                "task_id": self.spec["task_id"],
                "stage": self.stage,
                "session_id": session,
                "agent": agent,
                "root": False,
                "objects": {},
                "receipt": secrets.token_hex(16),
            }
        acquired = ledger(self.state_dir, session, agent)["items"]
        available = self.limit - len(encoded(self._response(self.root, self.objects))) - 256
        for key, data in self.objects.items():
            if record["objects"].get(key, {}).get("cursor") is not None:
                continue  # An explicit/partial read must keep its next cursor.
            members = []
            complete = acquired.get(key, {}).get("complete")
            value = json.loads(data)
            if not complete and isinstance(value, list) and value:
                members = ["evidence-" + digest(item) for item in value]
                complete = all(acquired.get(member, {}).get("complete") for member in members)
                if len(encoded(members)) > available:
                    complete = False
                elif complete:
                    available -= len(encoded(members))
            if complete:
                record["objects"][key] = {"offset": len(data), "cursor": None, "members": members}
        return path, record

    def _missing(self, record) -> list[str]:
        # A complete read attests to semantic content, independent of pagination.
        if record.get("complete_evidence_id") == self.context_id:
            return self.unavailable
        return (
            self.unavailable
            + (["context"] if record.get("root_id") != digest(self.root) else [])
            + [
                key
                for key, data in self.objects.items()
                if record.get("objects", {}).get(key, {}).get("offset") != len(data)
            ]
        )

    def coverage(self, record: dict) -> dict:
        """Display retrieval of this immutable version; never issue approval here."""
        # Display the layout actually delivered, even when the transport budget
        # changed since that read. A larger budget must not imply unread bytes.
        root_bytes = record.get("root_bytes", len(encoded(self.root)))
        objects = record.get("required_objects", {k: len(v) for k, v in self.objects.items()})
        total = root_bytes + sum(objects.values())
        current = record.get("context_id") == self.context_id
        read = (root_bytes if record.get("root") else 0) + sum(
            min(size, record.get("objects", {}).get(key, {}).get("offset", 0))
            for key, size in objects.items()
        ) if current else 0
        missing = (self.unavailable + (["context"] if not record.get("root") else []) + [
            key for key, size in objects.items()
            if record.get("objects", {}).get(key, {}).get("offset") != size
        ]) if current else ["context_version"]
        if current and record.get("complete_evidence_id") == self.context_id:
            missing = self.unavailable
        if not missing:
            read = total
        return {"scope": self.scope, "context_id": self.context_id,
                "read_bytes": read, "total_bytes": total, "complete": not missing,
                "missing": missing}

    def read(
        self,
        session: str,
        agent: str,
        context_id: str | None = None,
        cursor: str | None = None,
        artifact_id: str | None = None,
        reread: bool = False,
    ) -> dict:
        if context_id is not None and context_id != self.context_id:
            raise EvidenceError(
                "context version changed; reload context",
                scope=self.scope,
                current_context_id=self.context_id,
            )
        path, record = self._progress(session, agent)
        if artifact_id is None:
            if cursor:
                raise EvidenceError(
                    "chunk cursor requires artifact_id", scope=self.scope
                )
            # A known context only avoids transport after THIS session retrieved it.
            content = None if not reread and not self._missing(record) else self.root
            result = self._response(content, self.objects)
            if not reread:
                reused = [ref for ref in result["required_artifacts"]
                          if record["objects"].get(ref["artifact_id"], {}).get("offset") == ref["bytes"]]
                if reused:
                    result["required_artifacts"] = [ref for ref in result["required_artifacts"] if ref not in reused]
                    result["reused_artifacts"] = [{**ref, "members": record["objects"][ref["artifact_id"]].get("members", [])}
                                                  for ref in reused]
            record["root"] = True
            if content is not None:
                record["root_id"] = digest(self.root)
                record["root_bytes"] = len(encoded(self.root))
                record["required_objects"] = {key: len(data) for key, data in self.objects.items()}
            if content is None:
                result["unchanged"] = True
        else:
            if (
                not context_id
                or artifact_id not in self.objects
                or record.get("root_id") != digest(self.root)
            ):
                raise EvidenceError(
                    "read current context before its required artifact",
                    scope=self.scope,
                )
            data = self.objects[artifact_id]
            progress = record["objects"].get(artifact_id, {"offset": 0, "cursor": None})
            if reread:
                progress = {"offset": 0, "cursor": None}
            if cursor != progress["cursor"]:
                raise EvidenceError(
                    "cursor is not this session's next chunk", scope=self.scope
                )
            start = progress["offset"]
            base = {
                "task_id": self.spec["task_id"],
                "scope": self.scope,
                "context_id": self.context_id,
                "artifact_id": artifact_id,
                "sha256": artifact_id.removeprefix("evidence-"),
                "start_byte": start,
            }
            reserve = len(encoded([*self.objects, *self.unavailable])) + 192
            if start == len(data) and not reread:
                result = {**base, "unchanged": True, "artifact_complete": True,
                          "end_byte": start, "next_cursor": None}
            else:
                result = chunk_response(data, base, start, self.limit, reserve)
            record["objects"][artifact_id] = {
                "offset": result["end_byte"],
                "cursor": result["next_cursor"],
            }
        missing = self._missing(record)
        result["complete"] = not missing
        if missing:
            result["missing"] = missing
        elif agent == "dsp-reviewer" and session != self.spec["source_session_id"]:
            # Last field, so an externally truncated response cannot expose a receipt.
            result["evidence_receipt"] = record["receipt"]
        if len(encoded(result)) + 1 > self.limit:
            raise EvidenceError("response exceeds output budget", scope=self.scope)
        if not missing:
            record["complete_evidence_id"] = self.context_id
        write_pointer(path, record)
        from .reads import remember_context

        if not result.get("unchanged"):
            remember_context(self, session, agent, record)
        if artifact_id and result.get("artifact_complete"):
            from .reads import remember
            remember(self.state_dir, session, agent, json.loads(self.objects[artifact_id]),
                     {"context_id": self.context_id, "artifact_id": artifact_id})
        return result

    def approve(self, session: str | None, receipt: str | None) -> dict:
        incomplete = _missing_sources(self.content)
        if incomplete:
            raise EvidenceError(
                "required source evidence is truncated",
                scope=self.scope,
                missing=incomplete,
            )
        if not session:
            raise EvidenceError(
                "approval requires a Reviewer read receipt", scope=self.scope
            )
        _, record = self._progress(session, "dsp-reviewer")
        missing = self._missing(record)
        if (
            session == self.spec["source_session_id"]
            or not receipt
            or missing
            or receipt != record["receipt"]
        ):
            raise EvidenceError(
                "Reviewer has not read all current evidence",
                scope=self.scope,
                current_context_id=self.context_id,
                missing=missing or ["reviewer_receipt"],
            )
        absent = [
            key
            for key in ("core", "experiment")
            if key in self.content and self.content[key] is None
        ]
        if absent:
            raise EvidenceError(
                "required evidence is missing", scope=self.scope, missing=absent
            )
        return {
            "context_id": self.context_id,
            "task_id": self.spec["task_id"],
            "stage": self.stage,
            "scope": self.scope,
            "reviewer_session_id": session,
            "evidence_receipt": receipt,
        }

    def bind(self, review_id: str, proof: dict) -> None:
        write_pointer(
            self.state_dir / "review-evidence" / "approvals" / f"{review_id}.json",
            proof,
        )

    def covered(self, review_id: str) -> bool:
        path = self.state_dir / "review-evidence" / "approvals" / f"{review_id}.json"
        depend(path)
        if not path.exists():
            return False
        proof = read_json(path)
        try:
            return (
                self.approve(
                    proof.get("reviewer_session_id"), proof.get("evidence_receipt")
                )
                == proof
            )
        except EvidenceError:
            return False


def main(argv=None):
    # Preserve the existing python -m gnu_radio_review.evidence entry point.
    from .reader import main as serve
    return serve(argv)


if __name__ == "__main__":
    raise SystemExit(main())
