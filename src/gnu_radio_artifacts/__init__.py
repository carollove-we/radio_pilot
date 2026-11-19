"""Content identities and immutable artifacts shared by all workflow stages."""

import hashlib
import json
import sys
from datetime import datetime, timezone

from gnu_radio_validation import read_json


def content_id(prefix, value, *, ensure_ascii=False):
    content = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=ensure_ascii
    )
    return f"{prefix}-{hashlib.sha256(content.encode()).hexdigest()[:16]}"


def report_id(prefix, report, *, ensure_ascii=False):
    return content_id(
        prefix,
        {k: v for k, v in report.items() if k != "report_id"},
        ensure_ascii=ensure_ascii,
    )


def read_object(path):
    value = read_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"expected JSON object: {path}")
    return value


def read_document(argument):
    """Read a CLI JSON object, using stdin for large submissions."""
    value = json.load(sys.stdin) if argument == "-" else json.loads(argument)
    if not isinstance(value, dict):
        raise ValueError("document must be a JSON object")
    return value


def utc_now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
