"""Transient public text and activity metadata between OpenCode part commits."""

import copy
import time


class LiveMessages:
    def __init__(self):
        self.parts = {}
        self.published = {}

    def update(self, part, *, now=None):
        if part.get("type") not in {"text", "reasoning"}:
            return
        key = (part.get("sessionID"), part.get("messageID"), part.get("id"))
        if not all(key):
            return
        now = now if now is not None else int(time.time() * 1000)
        current = self.parts.get(key)
        text = part.get("text", "")
        self.parts[key] = {
            "phase": "reasoning" if part["type"] == "reasoning" else "responding",
            "started_at_ms": part.get("time", {}).get("start", now),
            "updated_at_ms": current["updated_at_ms"] if current else now,
            "received_characters": max(
                len(text), current["received_characters"] if current else 0
            ),
            "ended": bool(part.get("time", {}).get("end")),
            # Reasoning is counted, never retained in this live presentation cache.
            "text": text if part["type"] == "text" else "",
        }
        if len(self.parts) > 256:
            oldest = min(self.parts, key=lambda key: self.parts[key]["updated_at_ms"])
            self.parts.pop(oldest)
            self.published.pop(oldest, None)

    def delta(self, properties, *, now=None):
        key = tuple(
            properties.get(name) for name in ("sessionID", "messageID", "partID")
        )
        part = self.parts.get(key)
        delta = properties.get("delta")
        if not part or properties.get("field") != "text" or not isinstance(delta, str):
            return False
        now = now if now is not None else int(time.time() * 1000)
        part["updated_at_ms"] = now
        part["received_characters"] += len(delta)
        if part["phase"] == "responding" and len(part["text"]) < 2_000_000:
            part["text"] += delta
        interval = 250 if part["phase"] == "responding" else 1000
        if now - self.published.get(key, 0) < interval:
            return False
        self.published[key] = now
        return True

    def finish(self, session, message):
        for key in list(self.parts):
            if key[:2] == (session, message):
                self.parts.pop(key)
                self.published.pop(key, None)

    def merge(self, session, messages):
        result = copy.deepcopy(messages)
        for message in result:
            info = message.get("info", {})
            active = []
            pending = info.get("role") == "assistant" and not info.get("time", {}).get(
                "completed"
            )
            if not pending:
                self.finish(session, info.get("id"))
            for part in message.get("parts", []):
                part.setdefault("sessionID", session)
                part.setdefault("messageID", info.get("id"))
                key = (session, info.get("id"), part.get("id"))
                if pending and key not in self.parts:
                    self.update(part)
                live = self.parts.get(key)
                if part.get("type") == "reasoning":
                    part["text"] = ""
                if not live or not pending:
                    continue
                if part.get("type") == "text" and len(live["text"]) > len(
                    part.get("text", "")
                ):
                    part["text"] = live["text"]
                if not live["ended"]:
                    active.append(live)
            if active:
                info["model_activity"] = {
                    key: value
                    for key, value in max(
                        active, key=lambda row: row["updated_at_ms"]
                    ).items()
                    if key not in {"text", "ended"}
                }
        return result
