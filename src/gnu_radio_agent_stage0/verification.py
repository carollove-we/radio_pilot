from __future__ import annotations

from typing import Any

from .agent import Stage0Agent
from .catalog import Catalog


def run_catalog_agent_suite(
    agent: Stage0Agent,
    catalog: Catalog,
    environment: dict[str, Any],
    utterances_per_scenario: int = 1,
) -> dict[str, Any]:
    """Exercise natural-language -> LLM -> contracts -> ScopeJudge for every scenario."""
    cases: list[dict[str, Any]] = []
    for scenario in catalog.by_kind("Scenario"):
        utterances = scenario.document["spec"]["utterances"][:utterances_per_scenario]
        for utterance in utterances:
            try:
                report = agent.inspect(utterance, environment)
                candidates = report["proposal"]["scenario_candidates"]
                top_candidate = candidates[0]["scenario"] if candidates else None
                decision = report["decision"]
                decision_consistent = (
                    decision["status"] == "need_more_information"
                    or decision.get("matched_scenario") == scenario.id
                    or decision.get("reason_code") in {
                        "missing_hardware", "missing_dependency", "unsupported_version",
                        "unsupported_python_version",
                    }
                )
                passed = top_candidate == scenario.id and decision_consistent
                cases.append({
                    "scenario": scenario.id,
                    "utterance": utterance,
                    "passed": passed,
                    "top_candidate": top_candidate,
                    "decision_status": decision["status"],
                    "reason": None if passed else "candidate or deterministic decision did not match the expected scenario",
                    "request_id": report["provider"]["request_id"],
                })
            except Exception as error:
                cases.append({
                    "scenario": scenario.id,
                    "utterance": utterance,
                    "passed": False,
                    "top_candidate": None,
                    "decision_status": "error",
                    "reason": f"{type(error).__name__}: {error}",
                    "request_id": None,
                })
    passed_count = sum(1 for case in cases if case["passed"])
    return {
        "summary": {"total": len(cases), "passed": passed_count, "failed": len(cases) - passed_count},
        "cases": cases,
    }
