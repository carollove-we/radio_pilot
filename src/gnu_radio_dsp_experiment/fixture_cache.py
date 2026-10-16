"""Persist deterministic synthesis digests across short-lived CLI processes."""

import hashlib
import json
import platform
import re
import sys
from pathlib import Path

from gnu_radio_flowgraph_ir.current import write_pointer
from gnu_radio_validation import depend, read_json


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode()).hexdigest()


class FixtureCache:
    def __init__(self, directory: Path, implementation: str):
        self.directory = directory
        self.runtime = {"implementation": implementation, "python": sys.version,
                        "platform": platform.platform(), "libc": platform.libc_ver(),
                        "byteorder": sys.byteorder}

    def path(self, spec):
        key = _digest({"spec": spec, "runtime": self.runtime})
        return self.directory / f"{key}.json", key

    def get(self, spec):
        path, key = self.path(spec)
        try:
            record = read_json(path)
            value = record["sha256"]
            if (record["key"] == key and isinstance(value, str) and
                    re.fullmatch(r"[a-f0-9]{64}", value) and
                    record["content_id"] == _digest({"key": key, "sha256": value})):
                return value
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return None

    def put(self, spec, value):
        path, key = self.path(spec)
        record = {"key": key, "sha256": value}
        write_pointer(path, {**record, "content_id": _digest(record)})
        depend(path)

    def expected(self, spec, synthesize):
        value = self.get(spec)
        if value is None:
            value = hashlib.sha256(synthesize(spec)).hexdigest()
            self.put(spec, value)
        return value
