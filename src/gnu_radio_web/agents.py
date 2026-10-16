"""Small public subagent activity snapshots, excluding reasoning and tool bodies."""

import hashlib
import json


def invocation_messages(messages, since=None, until=None):
    """A resumed child is one session with several distinct Planner handoffs."""
    return [
        message
        for message in messages
        if (created := message.get("info", {}).get("time", {}).get("created")) is None
        or ((since is None or created >= since) and (until is None or created <= until))
    ]


def public_events(messages):
    """Conversation order, public text and tool state only; never tool payloads."""
    events = []
    for message in messages:
        info = message.get("info", {})
        if info.get("role") != "assistant":
            continue
        for index, part in enumerate(message.get("parts", [])):
            event = {
                "id": part.get("id", f"{info.get('id')}-{index}"),
                "type": part.get("type"),
            }
            if (
                part.get("type") == "text"
                and not part.get("synthetic")
                and part.get("text")
            ):
                event["text"] = part["text"][:4000]
                event["truncated"] = len(part["text"]) > 4000
            elif part.get("type") == "tool":
                state = part.get("state", {})
                event.update(
                    tool=part.get("tool"), status=state.get("status", "pending")
                )
                if state.get("error"):
                    event["error"] = str(state["error"])[:2000]
            else:
                continue
            events.append(event)
        error = info.get("error")
        if error:
            events.append(
                {
                    "id": info.get("id", "") + "-error",
                    "type": "error",
                    "text": "本轮已停止"
                    if error.get("name") == "MessageAbortedError"
                    else str(error)[:2000],
                }
            )
        elif info.get("finish") == "length":
            events.append(
                {
                    "id": info.get("id", "") + "-limit",
                    "type": "error",
                    "text": "达到模型输出上限，本阶段中断",
                }
            )
    return events


def snapshot(session, messages, status, state):
    assistant = [m for m in messages if m.get("info", {}).get("role") == "assistant"]
    latest = assistant[-1] if assistant else {}
    info = latest.get("info", {})
    parts = [p for m in assistant for p in m.get("parts", [])]
    tools = [p for p in parts if p.get("type") == "tool"]
    tool = tools[-1] if tools else None
    text = [
        p.get("text", "")
        for p in parts
        if p.get("type") == "text" and not p.get("synthetic")
    ]
    running = status.get("type") in {"busy", "retry"}
    error = info.get("error")
    stopped = isinstance(error, dict) and error.get("name") == "MessageAbortedError"
    finish = info.get("finish")
    progress = []
    key = hashlib.sha256(session["id"].encode()).hexdigest()
    for path in sorted((state / "review-evidence" / key).glob("*.json")):
        try:
            record = json.loads(path.read_text())
            if record.get("session_id") != session["id"]:
                continue
            progress.append(
                {
                    "scope": path.stem,
                    "read_bytes": record.get("offset", 0),
                    "total_bytes": record.get("total_bytes"),
                    "complete": record.get("complete", False),
                }
            )
        except (OSError, ValueError):
            continue
    return {
        "session_id": session["id"],
        "title": session.get("title", ""),
        "agent": info.get("agent", "subagent"),
        "status": "running"
        if running
        else "stopped"
        if stopped
        else "interrupted"
        if error or finish == "length"
        else "completed"
        if finish == "stop"
        else "idle",
        "message": text[-1][-1200:] if text else "",
        "error": (
            "Model output limit reached; phase did not finish"
            if finish == "length"
            else str(error)[:1000]
            if error and not stopped
            else None
        ),
        "tool": (
            {
                "name": tool.get("tool"),
                "status": tool.get("state", {}).get("status"),
                "error": str(tool["state"]["error"])[:1000]
                if tool.get("state", {}).get("error")
                else None,
            }
            if tool
            else None
        ),
        "evidence": progress,
    }
