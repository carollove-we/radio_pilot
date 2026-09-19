from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from .catalog import Catalog, Record
from .diagnostics import Diagnostic


SCHEMA_FILES = {
    "Capability": "capability.schema.json",
    "Fragment": "fragment.schema.json",
    "Scenario": "scenario.schema.json",
}


class SchemaValidator:
    """Validate one record against its public JSON Schema."""

    def __init__(self, schema_root: str | Path):
        self.schema_root = Path(schema_root)
        self._validators: dict[str, Draft202012Validator] = {}

    def validate_document(
        self, kind: str, document: dict[str, Any], source: str = "<memory>"
    ) -> list[Diagnostic]:
        validator = self._validator(kind)
        return [
            Diagnostic(
                "schema.invalid",
                error.message,
                source,
                "$" + "".join(f"/{part}" for part in error.absolute_path),
            )
            for error in sorted(validator.iter_errors(document), key=lambda item: list(item.path))
        ]

    def validate_record(self, record: Record) -> list[Diagnostic]:
        return self.validate_document(record.kind, record.document, str(record.source))

    def validate_catalog(self, catalog: Catalog) -> list[Diagnostic]:
        return [
            diagnostic
            for record in sorted(catalog.records.values(), key=lambda item: item.id)
            for diagnostic in self.validate_record(record)
        ]

    def _validator(self, kind: str) -> Draft202012Validator:
        if kind not in SCHEMA_FILES:
            raise ValueError(f"unknown record kind: {kind}")
        if kind not in self._validators:
            schema = json.loads(
                (self.schema_root / SCHEMA_FILES[kind]).read_text(encoding="utf-8")
            )
            Draft202012Validator.check_schema(schema)
            self._validators[kind] = Draft202012Validator(
                schema, format_checker=FormatChecker()
            )
        return self._validators[kind]
