from __future__ import annotations

from typing import Any

from .catalog import Catalog, Record
from .diagnostics import Diagnostic


class ConstraintValidator:
    """Validate names in the structured constraint DSL; it is not a solver."""

    def validate(self, catalog: Catalog) -> list[Diagnostic]:
        diagnostics: list[Diagnostic] = []
        for record in sorted(catalog.records.values(), key=lambda item: item.id):
            diagnostics.extend(self.validate_record(record))
        return diagnostics

    def validate_record(self, record: Record) -> list[Diagnostic]:
        spec = record.document["spec"]
        variables = set(spec.get("parameters", {}))
        variables.update(port["name"] + ".rate" for key in ("inputs", "outputs") for port in spec.get(key, []))
        if record.kind == "Fragment":
            variables.update(item["name"] for item in spec.get("external_inputs", []))
            variables.update(item["name"] for item in spec.get("external_outputs", []))
            variables.update(node["id"] + "." + parameter for node in spec["nodes"] for parameter in node.get("parameters", {}))
        diagnostics: list[Diagnostic] = []
        for index, constraint in enumerate(spec.get("constraints", [])):
            for side in ("left", "right"):
                value: Any = constraint.get(side)
                if isinstance(value, str) and value not in variables:
                    diagnostics.append(Diagnostic("constraint.unknown_variable", f"unknown constraint variable {value!r}", str(record.source), f"$/spec/constraints/{index}/{side}"))
        return diagnostics
