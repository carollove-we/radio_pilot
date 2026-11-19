"""Read the project's append-only, conversation-scoped model call statistics."""

import json
from collections import defaultdict

TOKEN_FIELDS = (
    "input_tokens",
    "output_tokens",
    "reasoning_tokens",
    "other_output_tokens",
    "total_tokens",
)


def _totals():
    return {
        "calls": 0,
        "missing_usage": 0,
        "incomplete_reasons": {},
        "missing_output_breakdown": 0,
        "known": dict.fromkeys(TOKEN_FIELDS, 0),
        **dict.fromkeys(TOKEN_FIELDS, 0),
    }


def usage_summary(root, conversation_id, root_session_id):
    totals = _totals()
    roles = defaultdict(_totals)
    log = root / ".cache/gnu-radio-usage" / f"{conversation_id}.jsonl"
    seen = set()
    try:
        if log.is_symlink():
            raise ValueError("Usage log must be a regular conversation file")
        with log.open("rb") as stream:
            for line in stream:
                # An append interrupted before its newline is not a completed record.
                if not line.endswith(b"\n"):
                    continue
                try:
                    row = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if (
                    not isinstance(row, dict)
                    or row.get("schema_version") != "llm-call/v1"
                    or row.get("root_session_id") != root_session_id
                    or row.get("conversation_id") != conversation_id
                    or not isinstance(row.get("call_id"), str)
                    or not isinstance(row.get("role"), str)
                    or row["call_id"] in seen
                ):
                    continue
                seen.add(row["call_id"])
                values = {
                    field: value if type(value) is int and value >= 0 else None
                    for field in TOKEN_FIELDS
                    for value in (row.get(field),)
                }
                for bucket in [totals, roles[row["role"]]]:
                    bucket["calls"] += 1
                    if (
                        values["input_tokens"] is None
                        or values["output_tokens"] is None
                    ):
                        bucket["missing_usage"] += 1
                        reason = row.get("finish_reason") or "unknown"
                        if reason not in {
                            "aborted",
                            "timeout",
                            "transport_error",
                            "stream_incomplete",
                            "http_error",
                            "context_overflow",
                            "provider_error",
                        }:
                            reason = "unknown"
                        reasons = bucket["incomplete_reasons"]
                        reasons[reason] = reasons.get(reason, 0) + 1
                    elif (
                        values["reasoning_tokens"] is None
                        or values["other_output_tokens"] is None
                    ):
                        bucket["missing_output_breakdown"] += 1
                    for field, value in values.items():
                        if value is not None:
                            bucket[field] += value
                            bucket["known"][field] += 1
    except FileNotFoundError:
        pass
    return {
        "conversation_id": conversation_id,
        **totals,
        "roles": [{"role": role, **bucket} for role, bucket in sorted(roles.items())],
    }
