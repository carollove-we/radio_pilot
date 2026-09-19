from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from .diagnostics import Diagnostic


class ContractValidator:
    """Validate non-catalog YAML/JSON documents against a named public schema."""

    def __init__(self, schema_root: str | Path):
        self.schema_root = Path(schema_root)

    def validate(self, schema_name: str, document: dict[str, Any], source: str = "<memory>") -> list[Diagnostic]:
        schema = json.loads((self.schema_root / schema_name).read_text(encoding="utf-8"))
        validator = Draft202012Validator(schema, format_checker=FormatChecker())
        return [
            Diagnostic("contract.invalid", error.message, source, "$" + "".join(f"/{part}" for part in error.absolute_path))
            for error in sorted(validator.iter_errors(document), key=lambda item: list(item.path))
        ]
