"""Shared report envelope validation; execution additionally verifies actual files."""

from gnu_radio_artifact_schema.validator import validate_document
from . import content_id, report_id

REPORTS = {
    "compile-run/v1": ("compile-run-v1.schema.json", "compile-report", True),
    "dsp-compile-run/v1": (
        "dsp-compile-run-v1.schema.json",
        "dsp-compile-report",
        False,
    ),
    "dsp-simulation-run/v1": (
        "dsp-simulation-run-v1.schema.json",
        "dsp-simulation-report",
        False,
    ),
}


def validate_report(value, *, task_id=None, expected=None):
    version = value["schema_version"]
    schema, prefix, ascii_identity = REPORTS[version]
    if version == "dsp-simulation-run/v1" and "cases" not in value:
        raise ValueError("DSP simulation report must contain the cases suite")
    validate_document(value, schema, "execution report")
    identity = (
        report_id(prefix, value, ensure_ascii=True)
        if ascii_identity
        else content_id(prefix, {k: v for k, v in value.items() if k != "report_id"})
    )
    if value["report_id"] != identity:
        raise ValueError("Report content does not match its identity")
    if task_id is not None and value["task_id"] != task_id:
        raise ValueError("Report belongs to another task")
    if any(value.get(k) != v for k, v in (expected or {}).items()):
        raise ValueError("Report does not match current task evidence")
    return value
