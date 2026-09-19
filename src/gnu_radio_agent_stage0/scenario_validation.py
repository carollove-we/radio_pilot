from __future__ import annotations

from .catalog import Catalog
from .composition import CompositionValidator
from .diagnostics import Diagnostic


class ScenarioValidator:
    """Validate executable-scenario composition and scenario-local invariants."""

    def validate(self, catalog: Catalog) -> list[Diagnostic]:
        diagnostics: list[Diagnostic] = []
        composition = CompositionValidator(catalog)
        for record in catalog.by_kind("Scenario"):
            spec = record.document["spec"]
            pipeline = [spec["source"]["ref"]]
            pipeline.extend(item["ref"] for item in spec.get("fragments", []))
            pipeline.extend(item["ref"] for item in spec.get("capabilities", []))
            pipeline.append(spec["sink"]["ref"])
            for item in composition.validate(pipeline):
                diagnostics.append(Diagnostic("scenario." + item.code, item.message, str(record.source), item.path.replace("$/composition/pipeline", "$/spec")))
            declared = set(spec["parameters"])
            required = set(spec["required_parameters"])
            questions = set(spec["questions"])
            if not required <= declared:
                diagnostics.append(Diagnostic("scenario.parameter_missing_definition", "every required parameter must have a definition", str(record.source), "$/spec/required_parameters"))
            if questions != required:
                diagnostics.append(Diagnostic("scenario.question_mismatch", "questions must exactly cover required parameters", str(record.source), "$/spec/questions"))
            if spec["requires_hardware"] != bool(spec["hardware_drivers"]):
                diagnostics.append(Diagnostic("scenario.hardware_mismatch", "requires_hardware and hardware_drivers disagree", str(record.source), "$/spec/requires_hardware"))
        return sorted(diagnostics)
