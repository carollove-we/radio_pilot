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
from gnu_radio_validation import depend, file_digest, read_json, read_text, validated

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


def reference_index(spec: dict) -> dict:
    return {
        "task_spec_id": spec["task_spec_id"],
        "original_user_message_id": spec["messages"][0]["message_id"],
        "latest_user_message_id": spec["messages"][-1]["message_id"],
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
            original = content.pop("original_ir", None)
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
    from .planner_stage import STAGES, assignment

    definition = (
        assignment(stage)
        if stage in STAGES and scope != "task"
        else {"role": "gnu-radio-block-planner", "reader_scope": "task"}
    )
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
        self.content = (
            context
            if assembled
            else {
                **bundle(scope, context, spec, stage),
                "output_budget_bytes": self.limit,
            }
        )
        self.data = encoded(self.content)
        self.context_id = hashlib.sha256(self.data).hexdigest()
        self.stage = self.content["stage"]
        from .planner_stage import STAGES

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
        return path, record

    def _missing(self, record) -> list[str]:
        return (
            self.unavailable
            + (["context"] if not record.get("root") else [])
            + [
                key
                for key, data in self.objects.items()
                if record.get("objects", {}).get(key, {}).get("offset") != len(data)
            ]
        )

    def read(
        self,
        session: str,
        agent: str,
        context_id: str | None = None,
        cursor: str | None = None,
        artifact_id: str | None = None,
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
            content = None if context_id and not self._missing(record) else self.root
            result = self._response(content, self.objects)
            record["root"] = True
            if content is None:
                result["unchanged"] = True
        else:
            if (
                not context_id
                or artifact_id not in self.objects
                or not record.get("root")
            ):
                raise EvidenceError(
                    "read current context before its required artifact",
                    scope=self.scope,
                )
            data = self.objects[artifact_id]
            progress = record["objects"].get(artifact_id, {"offset": 0, "cursor": None})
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
            result = {
                **base,
                "content": json.loads(data),
                "end_byte": len(data),
                "artifact_complete": True,
            }
            # Fit by escaped JSON output bytes, not source bytes or line count.
            if start or len(encoded(result)) + reserve > self.limit:
                remaining = data[start:].decode()
                low, high = 0, len(remaining)
                while low < high:
                    size = (low + high + 1) // 2
                    probe = {
                        **base,
                        "content": remaining[:size],
                        "encoding": "json-text",
                        "end_byte": start + len(remaining[:size].encode()),
                        "artifact_complete": False,
                        "next_cursor": "0" * 32,
                    }
                    if len(encoded(probe)) + reserve <= self.limit:
                        low = size
                    else:
                        high = size - 1
                if low == 0 and remaining:
                    raise EvidenceError(
                        "artifact metadata exceeds output budget", scope=self.scope
                    )
                result = {
                    **base,
                    "content": remaining[:low],
                    "encoding": "json-text",
                    "end_byte": start + len(remaining[:low].encode()),
                    "artifact_complete": low == len(remaining),
                }
            next_cursor = None if result["artifact_complete"] else secrets.token_hex(16)
            result["next_cursor"] = next_cursor
            record["objects"][artifact_id] = {
                "offset": result["end_byte"],
                "cursor": next_cursor,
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
        write_pointer(path, record)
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


def load_reader(
    state_dir: Path,
    scope: str,
    index: Path,
    environment: Path,
    stage: str | None = None,
) -> EvidenceReader:
    from .task_spec import TaskSpecStore

    spec = TaskSpecStore().load(state_dir)
    if scope == "task":
        from .planner_stage import stage_context

        workflow = stage_context(state_dir)
        context = {
            "workflow": {
                k: v
                for k, v in workflow.items()
                if k not in {"instruction", "active_ir", "recorded", "handoff"}
            }
        }
    elif scope == "original":
        from gnu_radio_flowgraph_ir.current import read_active_ir

        from .context import ReviewContextBuilder

        context = ReviewContextBuilder().build(
            read_json(state_dir / "flowgraph-ir.json"),
            read_json(index),
            read_json(environment),
            spec,
            read_active_ir(state_dir),
        )
    else:
        from gnu_radio_dsp_experiment.workflow import DspExperimentWorkflow

        workflow = DspExperimentWorkflow(state_dir, spec["task_id"], index, environment)
        context = workflow.core_context() if scope == "core" else workflow.context()
    if stage in {"core_selection", "experiment_design"}:
        from .planner_stage import stage_context

        current = stage_context(state_dir)
        if current.get("phase") == stage and current.get("feedback"):
            feedback = current["feedback"]
            context["revision"] = {
                k: v
                for k, v in feedback.items()
                if k in {"summary", "findings", "route", "stage", "self_check"}
            }
    if stage == "experiment_execution":
        experiment = context.get("experiment")
        if experiment:
            base = (
                state_dir / "dsp-experiments" / experiment["artifact"]["experiment_id"]
            )
            context["execution_evidence"] = {
                name: read_json(base / name / "report.json")
                for name in ("compilation", "simulation")
                if (base / name / "report.json").exists()
            }
    return EvidenceReader(state_dir, scope, context, spec, stage=stage)


@validated
def require_approval(
    state_dir: Path, scope: str, review_id: str, index: Path, environment: Path
) -> None:
    if not load_reader(state_dir, scope, index, environment).covered(review_id):
        raise EvidenceError(
            "current approval needs a complete-evidence review",
            scope=scope,
            review_id=review_id,
        )


def _pins(state_dir: Path, index: Path, environment: Path) -> str:
    fingerprint = hashlib.sha256(encoded(output_budget()))
    # Include immutable histories and asset stamps; cached parsing never licenses
    # ignoring edited evidence. Approval still revalidates actual business data.
    paths = [
        p
        for p in state_dir.rglob("*")
        if p.is_file() and "review-evidence" not in p.relative_to(state_dir).parts
    ]
    if index.exists():
        paths.extend(
            Path(source["path"])
            for block in read_json(index).get("blocks", [])
            for source in block.get("implementation", {}).get("python_sources", [])
            if source.get("truncated") and source.get("path")
        )
    for path in [*sorted(set(paths)), index, environment]:
        if not path.exists():
            continue
        if path.suffix == ".json":
            data = path.read_bytes()
            if path == environment:
                value = json.loads(data)
                value.pop("captured_at", None)
                data = encoded(value)
        else:
            stat = path.stat()
            data = encoded([stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns])
        fingerprint.update(str(path).encode())
        fingerprint.update(hashlib.sha256(data).digest())
    return fingerprint.hexdigest()


@validated
def page_reader(
    state_dir: Path,
    scope: str | None,
    index: Path,
    environment: Path,
    context_id: str | None = None,
    *,
    stage: str | None = None,
) -> EvidenceReader:
    if context_id is not None and not re.fullmatch(r"[a-f0-9]{64}", context_id):
        raise EvidenceError("invalid context ID", scope=scope)
    if context_id is None and stage is None and scope != "task":
        stage = {
            "original": "original_review",
            "core": "core_review",
            "experiment": "experiment_review",
        }.get(scope)
    pins = _pins(state_dir, index, environment)
    base = state_dir / "review-evidence" / "contexts"
    pointer = base / f"current-{stage or scope}.json"
    path = base / f"{context_id}.json" if context_id else pointer
    cached = read_json(path) if path.exists() else {}
    if context_id and cached.get("content"):
        if digest(cached["content"]) != context_id:
            raise EvidenceError("cached context content changed", scope=scope)
        assigned = cached["content"]["scope"]
        if scope is not None and scope != assigned:
            raise EvidenceError(
                "Use the scope bound to this context_id; keep its ID unchanged",
                scope=assigned,
                current_context_id=context_id,
                retry_with={"task_id": state_dir.name, "context_id": context_id},
            )
        scope = assigned
    if scope is None:
        raise EvidenceError("Provide a known context_id or an explicit scope")
    if (
        cached.get("pins") == pins
        and cached.get("content", {}).get("scope") == scope
        and cached.get("context_id")
    ):
        if digest(cached["content"]) != cached["context_id"]:
            raise EvidenceError("cached context content changed", scope=scope)
        reader = EvidenceReader(
            state_dir,
            scope,
            cached["content"],
            cached["content"]["task_spec"],
            assembled=True,
        )
    else:
        reader = load_reader(
            state_dir,
            scope,
            index,
            environment,
            stage=stage
            or (cached.get("content", {}).get("stage") if scope != "task" else None),
        )
    if cached.get("pins") != pins or not cached.get("context_id"):
        value = {
            "pins": pins,
            "context_id": reader.context_id,
            "content": reader.content,
        }
        write_pointer(base / f"{reader.context_id}.json", value)
        write_pointer(
            base / f"current-{reader.stage if scope != 'task' else 'task'}.json", value
        )
    if context_id and reader.context_id != context_id:
        raise EvidenceError(
            "context inputs changed; reload context",
            scope=scope,
            current_context_id=reader.context_id,
            retry_with={"task_id": state_dir.name, "context_id": reader.context_id},
        )
    return reader


def main(argv=None):
    import argparse
    import sys

    from gnu_radio_flowgraph_ir.current import task_state_lock

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--scope", choices=("task", "original", "core", "experiment"))
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--agent", required=True)
    parser.add_argument("--context-id")
    parser.add_argument("--cursor")
    parser.add_argument("--artifact-id")
    parser.add_argument(
        "--index", type=Path, default=Path(".cache/gnu-radio-blocks/index.json")
    )
    parser.add_argument(
        "--environment",
        type=Path,
        default=Path(".cache/gnu-radio-environment/snapshot.json"),
    )
    args = parser.parse_args(argv)
    try:
        with task_state_lock(args.state_dir):
            stage = None
            if not args.context_id and args.agent == "simulation-analyst":
                from .planner_stage import STAGES, stage_context

                phase = stage_context(args.state_dir).get("phase")
                if phase in STAGES and STAGES[phase][1] == args.scope:
                    stage = phase
            result = page_reader(
                args.state_dir,
                args.scope,
                args.index,
                args.environment,
                args.context_id,
                stage=stage,
            ).read(
                args.session_id,
                args.agent,
                args.context_id,
                args.cursor,
                args.artifact_id,
            )
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
        return 0
    except (OSError, ValueError, KeyError) as error:
        print(
            encoded({"message": str(error), **getattr(error, "details", {})}).decode(),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
