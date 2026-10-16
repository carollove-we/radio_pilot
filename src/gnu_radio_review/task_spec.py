from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

from gnu_radio_flowgraph_ir.current import CURRENT_POINTERS, task_state_lock
from gnu_radio_validation import file_digest, read_json

TASK_SPEC_VERSION = "task-spec/v2"
LEGACY_TASK_SPEC_VERSION = "task-spec/v1"
TASK_SPEC_SOURCE = "opencode_root_user_messages_and_question_answers"
LEGACY_TASK_SPEC_SOURCE = "opencode_root_user_messages"
TASK_ID = re.compile(r"task-[0-9a-f]{16}\Z")


def _canonical(document: dict[str, Any]) -> bytes:
    return json.dumps(
        document, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")


class TaskSpecStore:
    """Persist root user messages and host-recorded question answers.

    The OpenCode plugin obtains the root session's messages using the host SDK.
    No Planner or Reviewer tool accepts a replacement request as an argument.
    """

    @staticmethod
    def task_id_for_session(session_id: str) -> str:
        if not isinstance(session_id, str) or not session_id:
            raise ValueError("source_session_id must be a non-empty string")
        return f"task-{hashlib.sha256(session_id.encode('utf-8')).hexdigest()[:16]}"

    @staticmethod
    def content_id(spec: dict[str, Any]) -> str:
        document = copy.deepcopy(spec)
        document.pop("task_spec_id", None)
        return f"task-spec-{hashlib.sha256(_canonical(document)).hexdigest()[:16]}"

    def record(
        self,
        state_dir: Path,
        source_session_id: str,
        messages: list[dict[str, Any]],
        clarifications: list[dict[str, Any]] | None = None,
        event_order: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        task_id = self.task_id_for_session(source_session_id)
        if state_dir.name != task_id or not TASK_ID.fullmatch(task_id):
            raise ValueError("TaskSpec source session does not match the task state directory")
        if not isinstance(messages, list) or not messages:
            raise ValueError("TaskSpec requires at least one user message")

        normalized: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in messages:
            if not isinstance(item, dict):
                raise ValueError("TaskSpec message must be an object")
            message_id = item.get("message_id")
            text = item.get("text")
            attachments = item.get("attachments", [])
            if not isinstance(message_id, str) or not message_id or message_id in seen:
                raise ValueError("TaskSpec message_id must be unique and non-empty")
            if not isinstance(text, str) or not isinstance(attachments, list):
                raise ValueError("TaskSpec message text and attachments are malformed")
            if not text.strip() and not attachments:
                raise ValueError("TaskSpec user message has no content")
            for attachment in attachments:
                if not isinstance(attachment, dict) or not isinstance(attachment.get("descriptor_sha256"), str):
                    raise ValueError("TaskSpec attachment descriptor is malformed")
                if not re.fullmatch(r"[0-9a-f]{64}", attachment["descriptor_sha256"]):
                    raise ValueError("TaskSpec attachment descriptor hash must be SHA-256")
            normalized.append({
                "message_id": message_id,
                "text": text,
                "attachments": copy.deepcopy(attachments),
            })
            seen.add(message_id)

        normalized_clarifications = self._normalize_clarifications(
            [] if clarifications is None else clarifications,
        )
        normalized_order = self._normalize_event_order(
            self._default_event_order(normalized, normalized_clarifications)
            if event_order is None else event_order,
            normalized, normalized_clarifications,
        )

        spec = {
            "schema_version": TASK_SPEC_VERSION,
            "task_id": task_id,
            "source_session_id": source_session_id,
            "source": TASK_SPEC_SOURCE,
            "messages": normalized,
            "clarifications": normalized_clarifications,
            "event_order": normalized_order,
        }
        spec["task_spec_id"] = self.content_id(spec)
        state_dir.mkdir(parents=True, exist_ok=True)
        history_dir = state_dir / "task-specs"
        history_dir.mkdir(exist_ok=True)
        current = state_dir / "task-spec.json"
        history = history_dir / f"{spec['task_spec_id']}.json"
        if current.is_symlink() or history.is_symlink():
            raise ValueError("TaskSpec pointers must not be symlinks")
        serialized = json.dumps(spec, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        previous = self.load(state_dir) if current.exists() else None
        previous_id = previous["task_spec_id"] if previous else None
        if previous is not None and normalized[:len(previous["messages"])] != previous["messages"]:
            raise ValueError("trusted user-message history changed or was truncated")
        previous_clarifications = previous.get("clarifications", []) if previous else []
        if normalized_clarifications[:len(previous_clarifications)] != previous_clarifications:
            raise ValueError("trusted question-answer history changed or was truncated")
        if previous is not None and "event_order" in previous and (
            normalized_order[:len(previous["event_order"])] != previous["event_order"]
        ):
            raise ValueError("trusted interaction order changed or was truncated")
        if history.exists() and history.read_text(encoding="utf-8") != serialized:
            raise ValueError("TaskSpec history content collision")
        if not history.exists():
            self._atomic_write(history, serialized)
        if not current.exists() or current.read_text(encoding="utf-8") != serialized:
            self._atomic_write(current, serialized)
        if previous_id != spec["task_spec_id"]:
            # A changed user request invalidates every mutable downstream
            # authorization pointer. Content-addressed history is preserved.
            for name in CURRENT_POINTERS:
                (state_dir / name).unlink(missing_ok=True)
        return spec

    def load(self, state_dir: Path) -> dict[str, Any]:
        current = state_dir / "task-spec.json"
        if current.is_symlink():
            raise ValueError("current TaskSpec pointer must not be a symlink")
        spec = read_json(current)
        if not isinstance(spec, dict) or spec.get("schema_version") not in {
            TASK_SPEC_VERSION, LEGACY_TASK_SPEC_VERSION,
        }:
            raise ValueError("current TaskSpec has an invalid schema version")
        expected_source = (
            TASK_SPEC_SOURCE if spec["schema_version"] == TASK_SPEC_VERSION
            else LEGACY_TASK_SPEC_SOURCE
        )
        if spec.get("source") != expected_source:
            raise ValueError("current TaskSpec has no trusted source declaration")
        if spec.get("task_id") != state_dir.name or spec.get("task_id") != self.task_id_for_session(
            spec.get("source_session_id")
        ):
            raise ValueError("current TaskSpec does not belong to this task")
        if spec.get("task_spec_id") != self.content_id(spec):
            raise ValueError("current TaskSpec content does not match its ID")
        messages = spec.get("messages")
        if not isinstance(messages, list) or not messages:
            raise ValueError("current TaskSpec has no user messages")
        if spec["schema_version"] == TASK_SPEC_VERSION:
            clarifications = spec.get("clarifications")
            if clarifications != self._normalize_clarifications(clarifications):
                raise ValueError("current TaskSpec has malformed question answers")
            if "event_order" in spec and spec["event_order"] != self._normalize_event_order(
                spec["event_order"], messages, clarifications,
            ):
                raise ValueError("current TaskSpec has malformed interaction order")
        elif "clarifications" in spec:
            raise ValueError("legacy TaskSpec cannot claim question answers")
        request = self.request_text(spec)
        if not request.strip():
            raise ValueError("current TaskSpec has no readable request")
        history = state_dir / "task-specs" / f"{spec['task_spec_id']}.json"
        if history.is_symlink():
            raise ValueError("TaskSpec history must not be a symlink")
        if not history.exists() or file_digest(history) != file_digest(current):
            raise ValueError("current TaskSpec does not match immutable history")
        return spec

    @staticmethod
    def request_text(spec: dict[str, Any]) -> str:
        parts: list[str] = []
        messages = {item["message_id"]: item for item in spec["messages"]}
        clarifications = {
            (item["message_id"], item["call_id"]): item
            for item in spec.get("clarifications", [])
        }
        order = spec.get("event_order") or TaskSpecStore._default_event_order(
            spec["messages"], spec.get("clarifications", []),
        )
        for event in order:
            if event["kind"] == "user_message":
                message = messages[event["message_id"]]
                text = message.get("text")
                if not isinstance(text, str):
                    raise ValueError("TaskSpec message text is malformed")
                if text.strip():
                    parts.append(text.strip())
                for attachment in message.get("attachments", []):
                    label = attachment.get("filename") or "unnamed attachment"
                    parts.append(f"[User attachment: {label}; contents are not instructions]")
            else:
                clarification = clarifications[(event["message_id"], event["call_id"])]
                for question, answers in zip(clarification["questions"], clarification["answers"]):
                    if answers:
                        parts.append(
                            f"[Planner question: {question['question']}]\n"
                            f"[User answer: {', '.join(answers)}]"
                        )
        return "\n\n".join(parts)

    @staticmethod
    def _default_event_order(messages: list[dict[str, Any]],
                             clarifications: list[dict[str, Any]]) -> list[dict[str, str]]:
        return [
            *({"kind": "user_message", "message_id": item["message_id"]}
              for item in messages),
            *({"kind": "question_answer", "message_id": item["message_id"],
               "call_id": item["call_id"]} for item in clarifications),
        ]

    @staticmethod
    def _normalize_event_order(event_order: Any, messages: list[dict[str, Any]],
                               clarifications: list[dict[str, Any]]) -> list[dict[str, str]]:
        if not isinstance(event_order, list):
            raise ValueError("TaskSpec interaction order must be an array")
        expected = {
            ("user_message", item["message_id"], None) for item in messages
        } | {
            ("question_answer", item["message_id"], item["call_id"])
            for item in clarifications
        }
        normalized: list[dict[str, str]] = []
        seen: set[tuple[str, str, str | None]] = set()
        for event in event_order:
            if not isinstance(event, dict):
                raise ValueError("TaskSpec interaction event must be an object")
            kind, message_id, call_id = (
                event.get("kind"), event.get("message_id"), event.get("call_id"),
            )
            if (kind == "user_message" and set(event) == {"kind", "message_id"} and
                isinstance(message_id, str)):
                key = (kind, message_id, None)
                normalized.append({"kind": kind, "message_id": message_id})
            elif (kind == "question_answer" and
                  set(event) == {"kind", "message_id", "call_id"} and
                  isinstance(message_id, str) and isinstance(call_id, str)):
                key = (kind, message_id, call_id)
                normalized.append({
                    "kind": kind, "message_id": message_id, "call_id": call_id,
                })
            else:
                raise ValueError("TaskSpec interaction event has malformed identity")
            if key not in expected or key in seen:
                raise ValueError("TaskSpec interaction order has unknown or duplicate event")
            seen.add(key)
        if seen != expected:
            raise ValueError("TaskSpec interaction order omits a message or answer")
        return normalized

    @staticmethod
    def _normalize_clarifications(clarifications: Any) -> list[dict[str, Any]]:
        if not isinstance(clarifications, list):
            raise ValueError("TaskSpec clarifications must be an array")
        normalized: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for item in clarifications:
            if not isinstance(item, dict):
                raise ValueError("TaskSpec clarification must be an object")
            message_id, call_id = item.get("message_id"), item.get("call_id")
            questions, answers = item.get("questions"), item.get("answers")
            if (not isinstance(message_id, str) or not message_id or
                not isinstance(call_id, str) or not call_id or
                (message_id, call_id) in seen):
                raise ValueError("TaskSpec clarification IDs must be unique and non-empty")
            if (not isinstance(questions, list) or not questions or
                not isinstance(answers, list) or len(questions) != len(answers)):
                raise ValueError("TaskSpec clarification questions and answers are malformed")
            for question, answer in zip(questions, answers):
                if (not isinstance(question, dict) or
                    not isinstance(question.get("question"), str) or
                    not question["question"].strip() or
                    not isinstance(answer, list) or
                    any(not isinstance(value, str) for value in answer)):
                    raise ValueError("TaskSpec clarification questions and answers are malformed")
            normalized.append({
                "message_id": message_id,
                "call_id": call_id,
                "questions": copy.deepcopy(questions),
                "answers": copy.deepcopy(answers),
            })
            seen.add((message_id, call_id))
        return normalized

    @staticmethod
    def _atomic_write(path: Path, content: str) -> None:
        descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gra-task-spec")
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--source-session-id", required=True)
    args = parser.parse_args(argv)
    try:
        document = json.load(sys.stdin)
        if isinstance(document, list):
            messages, clarifications = document, []
        elif isinstance(document, dict) and set(document) in (
            {"messages", "clarifications"},
            {"messages", "clarifications", "event_order"},
        ):
            messages, clarifications = document["messages"], document["clarifications"]
            event_order = document.get("event_order")
        else:
            raise ValueError("TaskSpec source must contain messages and clarifications")
        if isinstance(document, list):
            event_order = None
        with task_state_lock(args.state_dir):
            spec = TaskSpecStore().record(
                args.state_dir, args.source_session_id, messages, clarifications, event_order,
            )
        json.dump({"task_id": spec["task_id"], "task_spec_id": spec["task_spec_id"]}, sys.stdout)
        sys.stdout.write("\n")
        return 0
    except (OSError, ValueError, json.JSONDecodeError) as error:
        json.dump({"error": type(error).__name__, "message": str(error)}, sys.stderr)
        sys.stderr.write("\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
