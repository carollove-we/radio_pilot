from __future__ import annotations

from pathlib import Path

from .catalog import Catalog
from .constraint_validation import ConstraintValidator
from .diagnostics import Diagnostic
from .graph_validation import GraphValidator
from .reference_validation import ReferenceValidator
from .schema_validation import SchemaValidator
from .scenario_validation import ScenarioValidator


def validate_catalog(catalog: Catalog, schema_root: str | Path) -> list[Diagnostic]:
    """Integration facade; individual validators remain directly testable."""
    diagnostics = SchemaValidator(schema_root).validate_catalog(catalog)
    if diagnostics:
        return sorted(diagnostics)
    for validator in (ReferenceValidator(), GraphValidator(), ConstraintValidator(), ScenarioValidator()):
        diagnostics.extend(validator.validate(catalog))
    return sorted(diagnostics)
