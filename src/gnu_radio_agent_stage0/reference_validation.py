from __future__ import annotations

from .catalog import Catalog, Record
from .diagnostics import Diagnostic


class ReferenceValidator:
    """Check that all catalog references exist and have the expected kind."""

    def validate(self, catalog: Catalog) -> list[Diagnostic]:
        diagnostics: list[Diagnostic] = []
        for record in catalog.by_kind("Fragment"):
            for index, node in enumerate(record.document["spec"]["nodes"]):
                diagnostics.extend(
                    self._check(catalog, record, node["capability"], "Capability", f"$/spec/nodes/{index}/capability")
                )
        for record in catalog.by_kind("Scenario"):
            spec = record.document["spec"]
            for field, expected in (("source", "Capability"), ("sink", "Capability")):
                diagnostics.extend(
                    self._check(catalog, record, spec[field]["ref"], expected, f"$/spec/{field}/ref")
                )
            for index, fragment in enumerate(spec.get("fragments", [])):
                diagnostics.extend(
                    self._check(catalog, record, fragment["ref"], "Fragment", f"$/spec/fragments/{index}/ref")
                )
            for index, capability in enumerate(spec.get("capabilities", [])):
                diagnostics.extend(
                    self._check(catalog, record, capability["ref"], "Capability", f"$/spec/capabilities/{index}/ref")
                )
        return sorted(diagnostics)

    @staticmethod
    def _check(
        catalog: Catalog,
        owner: Record,
        target_id: str,
        expected_kind: str,
        path: str,
    ) -> list[Diagnostic]:
        target = catalog.get(target_id)
        if target is None:
            return [Diagnostic("reference.missing", f"unknown reference {target_id!r}", str(owner.source), path)]
        if target.kind != expected_kind:
            return [Diagnostic("reference.kind", f"{target_id!r} is {target.kind}, expected {expected_kind}", str(owner.source), path)]
        return []
