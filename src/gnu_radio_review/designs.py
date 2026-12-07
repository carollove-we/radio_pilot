"""A conversation owns one flowgraph design and its current requirements."""

from __future__ import annotations

import copy
import re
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

    def design_id(self):
        path = self.conversation / "design-binding.json"
        if path.is_file():
            design_id = read_object(path)["design_id"]
        else:
            path = self.conversation / "designs.json"
            if not path.is_file():
                return None
            catalog = read_object(path)
            design_id = catalog["active_design_id"]
            if design_id is None:
                return None
            if (
                catalog["conversation_id"] != self.conversation.name
                or not any(item["design_id"] == design_id for item in catalog["designs"])
            ):
                raise ValueError("invalid historical design binding")
        if not isinstance(design_id, str) or not re.fullmatch(r"task-[0-9a-f]{16}", design_id):
            raise ValueError("invalid conversation design ID")
        state = self.runs / design_id
        if design_id == self.conversation.name or state.is_symlink():
            raise ValueError("invalid conversation design directory")
        metadata = read_object(state / "design.json")
        if metadata["design_id"] != design_id or metadata["conversation_id"] != self.conversation.name:
            raise ValueError("design does not belong to this conversation")
        return design_id

    def create(self, title, requirements, *, summary):
        if not isinstance(title, str) or not title.strip():
            raise ValueError("design title is required")
        with task_state_lock(self.conversation):
            if self.design_id() is not None or (self.conversation / "flowgraph-ir.json").exists():
                raise ValueError("This conversation already has a design. Revise it or start a new conversation.")
            identity = "task-" + secrets.token_hex(8)
            state = self.runs / identity
            state.mkdir()
            metadata = {"design_id": identity, "conversation_id": self.conversation.name,
                        "title": title.strip()}
            try:
                from .task_spec import TaskSpecStore

                write_pointer(state / "design.json", metadata)
                session = TaskSpecStore().conversation(self.conversation)["source_session_id"]
                write_pointer(state / "task-epoch.json", {"session_id": session, "task_id": identity, "epoch": 0})
                spec = self._write_requirements(state, None, requirements, summary=summary, expected_epoch=0)
                write_pointer(self.conversation / "design-binding.json", {"design_id": identity})
            except BaseException:
                shutil.rmtree(state)
                raise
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
        if not isinstance(design_id, str) or design_id != self.design_id():
            raise ValueError("design does not belong to the current conversation workflow")
        return self.runs / design_id

    def requirements(self, design_id, expected_task_spec_id, requirements, *, summary, expected_epoch):
        """Publish the Planner's current structured handoff."""
        return self._write_requirements(
            self.state(design_id), expected_task_spec_id, requirements,
            summary=summary, expected_epoch=expected_epoch,
        )

    def _write_requirements(self, state, expected_task_spec_id, requirements, *, summary, expected_epoch):
        from gnu_radio_artifacts.attempts import execution_lease

        from .task_spec import TASK_SPEC_SOURCE, TaskSpecStore

        design_id = state.name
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
                        key, source, self.design_id() or self.conversation.name,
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
    parser.add_argument("action", choices=("create", "requirements"))
    parser.add_argument("--state-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        store = DesignStore(conversation_state(args.state_dir))
        document = json.load(sys.stdin)
        if args.action == "create":
            result = store.create(**document)
        else:
            result = store.requirements(args.state_dir.name, **document)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({"error": str(error), **getattr(error, "details", {})}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
