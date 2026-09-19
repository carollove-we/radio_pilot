from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .catalog import Catalog
from .contract_validation import ContractValidator
from .intent import IntentAnalyzer
from .scope import ScopeJudge
from .validation import validate_catalog


class Stage0InspectionError(RuntimeError):
    pass


@dataclass(frozen=True)
class Stage0Agent:
    """Orchestrate LLM understanding and deterministic phase-0 authority."""

    analyzer: IntentAnalyzer
    catalog: Catalog
    judge: ScopeJudge
    schema_root: Path

    def inspect(
        self,
        user_text: str,
        environment: dict[str, Any],
        approved_operations: frozenset[str] = frozenset(),
    ) -> dict[str, Any]:
        contracts = ContractValidator(self.schema_root)
        trace: list[dict[str, str]] = []
        catalog_diagnostics = validate_catalog(self.catalog, self.schema_root)
        if catalog_diagnostics:
            summary = "; ".join(f"{item.path}: {item.message}" for item in catalog_diagnostics[:6])
            raise Stage0InspectionError(f"catalog preflight failed: {summary}")
        trace.append({"stage": "catalog_preflight", "status": "passed"})
        self._require_valid(contracts, "version-matrix.schema.json", self.judge.version_matrix, "<version-matrix>")
        self._require_valid(contracts, "safety-policy.schema.json", self.judge.safety_policy, "<safety-policy>")
        trace.append({"stage": "configuration_contracts", "status": "passed"})
        self._require_valid(contracts, "environment-snapshot.schema.json", environment, "<environment>")
        trace.append({"stage": "environment_contract", "status": "passed"})

        analysis = self.analyzer.analyze(user_text)
        self._require_valid(contracts, "intent-proposal.schema.json", analysis.proposal, "<deepseek>")
        trace.append({"stage": "semantic_proposal", "status": "passed"})

        request = {
            "scenario_candidates": analysis.proposal["scenario_candidates"],
            "parameters": analysis.proposal["parameters"],
            "environment": environment,
        }
        if "composition" in analysis.proposal:
            request["composition"] = analysis.proposal["composition"]
        self._require_valid(contracts, "scope-request.schema.json", request, "<scope-request>")
        trace.append({"stage": "scope_request_contract", "status": "passed"})

        decision = self.judge.decide(request, approved_operations)
        self._require_valid(contracts, "scope-decision.schema.json", decision, "<scope-decision>")
        trace.append({"stage": "deterministic_scope_decision", "status": "passed"})

        report = {
            "user_text": user_text,
            "provider": {
                "name": "deepseek",
                "model": analysis.model,
                "request_id": analysis.request_id,
                "usage": analysis.usage,
            },
            "proposal": analysis.proposal,
            "request": request,
            "decision": decision,
            "trace": trace + [{"stage": "inspection_report_contract", "status": "passed"}],
        }
        self._require_valid(contracts, "agent-inspection-report.schema.json", report, "<inspection-report>")
        return report

    @staticmethod
    def _require_valid(
        validator: ContractValidator,
        schema_name: str,
        document: dict[str, Any],
        source: str,
    ) -> None:
        diagnostics = validator.validate(schema_name, document, source)
        if diagnostics:
            summary = "; ".join(f"{item.path}: {item.message}" for item in diagnostics[:6])
            raise Stage0InspectionError(f"{schema_name} validation failed: {summary}")
