"""Conversation-owned designs with explicitly selected, current requirements."""

from __future__ import annotations

import copy
import secrets
import shutil
from pathlib import Path

from gnu_radio_artifacts import read_object
from gnu_radio_flowgraph_ir.current import (
    advance_task_epoch,
    invalidate_after,
    require_task_epoch,
    task_state_lock,
    write_pointer,
)


class RequirementSourceError(ValueError):
    def __init__(self, requirement_id, source, task_id):
        super().__init__("unknown trusted requirement source")
        self.details = {
            "code": "UNKNOWN_REQUIREMENT_SOURCE",
            "requirement_id": requirement_id,
            "source": source,
            "recover_with": {
                "tool": "gnu-radio-context_read",
                "args": {"task_id": task_id, "scope": "task"},
            },
            "instruction": (
                "Read available_requirement_sources and copy the exact source object. "
                "A user_message uses its original user message ID. A clarification_answer "
                "uses message_id:call_id:question_index (zero-based). A question's assistant "
                "message ID is not a user_message. Do not guess IDs or change the design "
                "to bypass source validation."
            ),
        }


class DesignStore:
    def __init__(self, conversation: Path):
        self.conversation = Path(conversation)
        self.runs = self.conversation.parent

    def catalog(self):
        path = self.conversation / "designs.json"
        if path.exists():
            return read_object(path)
        return {"conversation_id": self.conversation.name,
                "active_design_id": None, "designs": []}

    def create(self, title, requirements, expected_active_design_id=None, *, summary):
        if not isinstance(title, str) or not title.strip():
            raise ValueError("design title is required")
        with task_state_lock(self.conversation):
            catalog = self.catalog()
            if catalog["active_design_id"] != expected_active_design_id:
                raise ValueError("active design changed; reload conversation")
            identity = "task-" + secrets.token_hex(8)
            state = self.runs / identity
            state.mkdir()
            metadata = {"design_id": identity, "conversation_id": self.conversation.name,
                        "title": title.strip()}
            write_pointer(state / "design.json", metadata)
            try:
                from .task_spec import TaskSpecStore
                session = TaskSpecStore().conversation(self.conversation)["source_session_id"]
                write_pointer(state / "task-epoch.json", {"session_id": session, "task_id": identity, "epoch": 0})
                self.requirements(identity, None, requirements, summary=summary, expected_epoch=0)
            except BaseException:
                shutil.rmtree(state)
                raise
            catalog["designs"].append(metadata)
            catalog["active_design_id"] = identity
            write_pointer(self.conversation / "designs.json", catalog)
            spec = read_object(state / "task-spec.json")
            return {
                **metadata,
                "task_id": identity,
                "task_binding": read_object(state / "task-epoch.json"),
                "write_basis": {
                    "expected_epoch": 1,
                    "expected_task_spec_id": spec["task_spec_id"],
                    "expected_experiment_id": None,
                },
                "task_spec": spec,
            }

    def state(self, design_id):
        if design_id not in {d["design_id"] for d in self.catalog()["designs"]}:
            raise ValueError("design does not belong to this conversation")
        return self.runs / design_id

    def select(self, design_id, expected_active_design_id):
        with task_state_lock(self.conversation):
            self.state(design_id)
            catalog = self.catalog()
            if catalog["active_design_id"] != expected_active_design_id:
                raise ValueError("active design changed; reload conversation")
            catalog["active_design_id"] = design_id
            write_pointer(self.conversation / "designs.json", catalog)
            return catalog

    def requirements(self, design_id, expected_task_spec_id, requirements, *, summary, expected_epoch):
        """Publish the Planner's current structured handoff, not a transcript extract."""
        from gnu_radio_artifacts.attempts import execution_lease

        from .task_spec import TASK_SPEC_SOURCE, TaskSpecStore

        state = self.runs / design_id
        metadata = read_object(state / "design.json")
        if metadata["conversation_id"] != self.conversation.name:
            raise ValueError("design belongs to another conversation")
        conversation = TaskSpecStore().conversation(self.conversation)
        if not isinstance(summary, str) or not summary.strip():
            raise ValueError("Planner-authored design summary is required")
        if not isinstance(requirements, list) or not requirements:
            raise ValueError("at least one effective requirement is required")
        messages = {m["message_id"] for m in conversation["messages"]}
        answers = {
            f"{a['message_id']}:{a['call_id']}:{i}"
            for a in conversation.get("clarifications", [])
            for i in range(len(a["answers"]))
        }
        resolved, keys, user_goal = [], set(), False
        for item in requirements:
            if not isinstance(item, dict) or set(item) != {"id", "text", "sources"}:
                raise ValueError("requirement needs id, summarized text and sources")
            key, text, sources = (item[k] for k in ("id", "text", "sources"))
            if not isinstance(key, str) or not key.strip() or key in keys:
                raise ValueError("requirement IDs must be unique nonempty strings")
            keys.add(key)
            if not isinstance(text, str) or not text.strip():
                raise ValueError("requirement needs Planner-authored text")
            if not isinstance(sources, list) or not sources:
                raise ValueError("requirement needs trusted source references")
            seen = set()
            for source in sources:
                if not isinstance(source, dict) or set(source) != {"source_kind", "source_ref"}:
                    raise ValueError("invalid requirement source reference")
                kind, ref = source["source_kind"], source["source_ref"]
                if not isinstance(ref, str) or (kind, ref) in seen:
                    raise ValueError("duplicate or invalid requirement source")
                seen.add((kind, ref))
                if kind == "user_message" and ref in messages:
                    user_goal = True
                elif kind != "clarification_answer" or ref not in answers:
                    raise RequirementSourceError(
                        key, source, self.catalog()["active_design_id"] or self.conversation.name,
                    )
            resolved.append({"id": key, "text": text.strip(), "sources": copy.deepcopy(sources)})
        if not user_goal:
            raise ValueError("design needs a user-authored goal source")
        with execution_lease(state), task_state_lock(state):
            require_task_epoch(state, expected_epoch)
            current = read_object(state / "task-spec.json") if (state / "task-spec.json").exists() else None
            if (current or {}).get("task_spec_id") != expected_task_spec_id:
                raise ValueError("stale expected_task_spec_id")
            if current and current["summary"] == summary.strip() and current["requirements"] == resolved:
                return current
            invalidate_after(state, "task")
            binding = advance_task_epoch(state)
            spec = {
                "schema_version": "task-spec/v4", "task_id": design_id,
                "design_id": design_id, "conversation_id": self.conversation.name,
                "source_session_id": conversation["source_session_id"], "source": TASK_SPEC_SOURCE,
                "requirements_epoch": binding["epoch"],
                "summary": summary.strip(), "requirements": resolved,
            }
            spec["task_spec_id"] = TaskSpecStore.content_id(spec)
            if current:
                for name in ("flowgraph-ir.json", "active-ir.json"):
                    (state / name).unlink(missing_ok=True)
                for name in ("flowgraphs", "reviews", "clearances", "generated", "compilations", "hardware-preflights", "hardware-approvals"):
                    path = state / name
                    if path.exists():
                        shutil.rmtree(path)
            write_pointer(state / "task-spec.json", spec)
            return copy.deepcopy(spec)


def conversation_state(state: Path) -> Path:
    path = state / "design.json"
    return state.parent / read_object(path)["conversation_id"] if path.exists() else state


def main(argv=None):
    import argparse
    import json
    import sys

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("list", "create", "select", "requirements"))
    parser.add_argument("--state-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        store = DesignStore(conversation_state(args.state_dir))
        document = json.load(sys.stdin) if args.action != "list" else {}
        if args.action == "list":
            result = store.catalog()
        elif args.action == "create":
            result = store.create(**document)
        elif args.action == "select":
            result = store.select(**document)
        else:
            result = store.requirements(args.state_dir.name, **document)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (OSError, ValueError, KeyError) as error:
        print(json.dumps({"error": str(error), **getattr(error, "details", {})}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
