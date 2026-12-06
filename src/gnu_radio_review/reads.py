"""Content coverage in the existing task/session evidence ledger; no content cache."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from gnu_radio_flowgraph_ir.current import write_immutable, write_pointer
from gnu_radio_validation import read_json


def ledger_path(state: Path, session: str) -> Path:
    if not session:
        raise ValueError("host session ID is required")
    return (
        state
        / "review-evidence"
        / hashlib.sha256(session.encode()).hexdigest()
        / "reads.json"
    )


def ledger(state: Path, session: str, agent: str) -> dict:
    path = ledger_path(state, session)
    value = read_json(path) if path.exists() else {}
    if value.get("session_id") != session or value.get("agent") != agent:
        value = {"session_id": session, "agent": agent, "items": {}}
    return value


def save_item(state: Path, value) -> str:
    from .evidence import digest

    identity = "evidence-" + digest(value)
    write_immutable(state / "review-evidence" / "objects" / f"{identity}.json", value)
    return identity


def load_item(state: Path, identity: str):
    import re

    from .evidence import digest

    if not re.fullmatch(r"evidence-[a-f0-9]{64}", identity):
        raise ValueError("invalid evidence artifact ID")
    path = state / "review-evidence" / "objects" / f"{identity}.json"
    if not path.exists():
        from .evidence import EvidenceError
        raise EvidenceError("evidence object is unavailable; reload its current context",
                            code="EVIDENCE_UNAVAILABLE", artifact_id=identity,
                            retry_with={"task_id": state.name, "scope": "task"})
    value = read_json(path)
    if "evidence-" + digest(value) != identity:
        raise ValueError("immutable evidence content changed")
    return value


def remember(state: Path, session: str, agent: str, value, reference: dict) -> None:
    from .evidence import _missing_sources

    if _missing_sources(value):
        return
    identity = save_item(state, value)
    record = ledger(state, session, agent)
    record["items"][identity] = {"complete": True, "reference": reference}
    write_pointer(ledger_path(state, session), record)


def remember_context(reader, session: str, agent: str, record: dict) -> None:
    """Only record objects actually delivered, resolving local refs for hashing."""
    definitions = reader.content.get("definitions", {})

    def resolve(value):
        if isinstance(value, dict):
            if set(value) == {"$ref"} and value["$ref"].startswith("#/definitions/"):
                return resolve(definitions[value["$ref"].split("/")[-1]])
            return {k: resolve(v) for k, v in value.items()}
        return [resolve(v) for v in value] if isinstance(value, list) else value

    covered = ledger(reader.state_dir, session, agent)

    def visit(value, pointer):
        if isinstance(value, dict):
            if "$artifact" in value:
                identity = value["$artifact"]
                if record.get("objects", {}).get(identity, {}).get("offset") != len(
                    reader.objects[identity]
                ):
                    return
                value = json.loads(reader.objects[identity])
                visit(value, pointer)
                return
            if (
                ("id" in value and "parameters" in value)
                or "report_id" in value
                or "source_url" in value
            ):
                from .evidence import _missing_sources

                full = resolve(value)
                if not _missing_sources(full):
                    identity = save_item(reader.state_dir, full)
                    covered["items"][identity] = {
                        "complete": True,
                        "reference": {
                            "context_id": reader.context_id,
                            "pointer": pointer,
                        },
                    }
            for key, child in value.items():
                if key != "definitions":
                    visit(child, f"{pointer}/{key}")
        elif isinstance(value, list):
            for i, child in enumerate(value):
                visit(child, f"{pointer}/{i}")

    if record.get("root"):
        visit(reader.root, "#")
    write_pointer(ledger_path(reader.state_dir, session), covered)


def read_item(
    state: Path,
    session: str,
    agent: str,
    value,
    *,
    reread=False,
    cursor=None,
    metadata=None,
) -> dict:
    from .evidence import EvidenceError, chunk_response, encoded, output_budget

    identity = save_item(state, value)
    record = ledger(state, session, agent)
    previous = record["items"].get(identity, {})
    base = {"artifact_id": identity, "sha256": identity[9:], **(metadata or {})}
    if previous.get("complete") and not reread:
        return {
            **base,
            "unchanged": True,
            "complete": True,
            "reference": previous.get("reference", {"artifact_id": identity}),
            "reread_with": {"artifact_id": identity, "reread": True},
        }
    if reread:
        previous = {}
    if cursor != previous.get("cursor"):
        raise EvidenceError(
            "cursor is not this session's next chunk", missing=[identity]
        )
    result = chunk_response(
        encoded(value), base, previous.get("offset", 0), output_budget()
    )
    complete = result["artifact_complete"]
    record["items"][identity] = {
        "complete": complete,
        "offset": result["end_byte"],
        "cursor": result["next_cursor"],
        "reference": {"artifact_id": identity},
    }
    write_pointer(ledger_path(state, session), record)
    return {**result, "complete": complete}


def read_report(state: Path, session: str, agent: str, report) -> dict:
    """Planner gets verified key results; full content stays explicitly readable.

    Coverage of this small view never counts as coverage of the full report.
    Reviewer/Analyst reading and all business validation remain unchanged.
    """
    if agent != "gnu-radio-block-planner":
        return read_item(state, session, agent, report)
    document = report.get("document", report)
    fields = (
        "report_id",
        "route",
        "outcome",
        "stage",
        "remaining_uncertainty",
        "python_path",
        "python_sha256",
        "grc_path",
        "grc_sha256",
    )
    view = {key: document[key] for key in fields if key in document}
    checks = document.get("prediction_checks", document.get("prediction_results", []))
    if checks:
        view["predictions"] = {
            "passed": sum(c["passed"] for c in checks),
            "total": len(checks),
        }
    if "cases" in document:
        view["cases"] = [
            {
                "id": case["id"],
                "outcome": case["report"]["outcome"],
                **({"exit_code": case["report"]["runtime"].get("exit_code")}
                   if case["report"]["outcome"] != "passed" else {}),
                **({"measurement_error": case["report"]["measurement"]["error"][-500:]}
                   if (case["report"].get("measurement") or {}).get("error") else {}),
                "predictions": [
                    {
                        "asset_id": check["prediction"]["asset_id"],
                        "metric": check["prediction"]["metric"],
                        "observed": check.get("observed"),
                        "passed": check["passed"],
                    }
                    for check in case["report"]["prediction_checks"]
                ],
            }
            for case in document["cases"]
        ]
    if "outputs" in document:
        view["outputs"] = [
            {
                key: output[key]
                for key in ("case_id", "asset_id", "bytes", "sha256")
                if key in output
            }
            for output in document["outputs"]
        ]
    value = {
        "view": "summary",
        "report": view,
        "full_report_ref": {"artifact_id": save_item(state, report)},
    }
    return read_item(state, session, agent, value)
