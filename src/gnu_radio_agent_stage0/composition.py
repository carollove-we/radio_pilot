from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .catalog import Catalog, Record
from .diagnostics import Diagnostic


@dataclass(frozen=True)
class CompositionValidator:
    """Validate a linear, white-listed phase-0 composition proposal."""

    catalog: Catalog

    def validate(self, pipeline: list[str]) -> list[Diagnostic]:
        if len(pipeline) < 2:
            return [Diagnostic("composition.length", "pipeline needs at least a source and sink", "<request>", "$/composition/pipeline")]
        records: list[Record] = []
        diagnostics: list[Diagnostic] = []
        for index, record_id in enumerate(pipeline):
            record = self.catalog.get(record_id)
            if record is None:
                diagnostics.append(Diagnostic("composition.not_whitelisted", f"unknown catalog item {record_id!r}", "<request>", f"$/composition/pipeline/{index}"))
            else:
                records.append(record)
        if diagnostics:
            return diagnostics
        if records[0].kind != "Capability" or records[0].document["spec"].get("inputs"):
            diagnostics.append(Diagnostic("composition.source", "first item must be a source capability", "<request>", "$/composition/pipeline/0"))
        if records[-1].kind != "Capability" or records[-1].document["spec"].get("outputs"):
            diagnostics.append(Diagnostic("composition.sink", "last item must be a sink capability", "<request>", f"$/composition/pipeline/{len(records)-1}"))
        for index, (left, right) in enumerate(zip(records, records[1:])):
            output = self._external_port(left, "output")
            input_ = self._external_port(right, "input")
            if output is None or input_ is None:
                diagnostics.append(Diagnostic("composition.endpoint", f"{left.id!r} and {right.id!r} cannot be chained", "<request>", f"$/composition/pipeline/{index}"))
            elif any(output.get(field) != input_.get(field) for field in ("domain", "dtype", "semantic")):
                diagnostics.append(Diagnostic("composition.contract_mismatch", f"{left.id!r} output is incompatible with {right.id!r} input", "<request>", f"$/composition/pipeline/{index}"))
        return diagnostics

    def expand(self, pipeline: list[str]) -> tuple[list[str], list[str]]:
        fragments: set[str] = set()
        capabilities: set[str] = set()
        for record_id in pipeline:
            record = self.catalog.get(record_id)
            if not record:
                continue
            if record.kind == "Capability":
                capabilities.add(record.id)
            elif record.kind == "Fragment":
                fragments.add(record.id)
                capabilities.update(node["capability"] for node in record.document["spec"]["nodes"])
        return sorted(fragments), sorted(capabilities)

    @staticmethod
    def _external_port(record: Record, direction: str) -> dict[str, Any] | None:
        if record.kind == "Capability":
            key = "outputs" if direction == "output" else "inputs"
            ports = record.document["spec"].get(key, [])
        elif record.kind == "Fragment":
            key = "external_outputs" if direction == "output" else "external_inputs"
            ports = record.document["spec"].get(key, [])
        else:
            return None
        return ports[0] if len(ports) == 1 else None
