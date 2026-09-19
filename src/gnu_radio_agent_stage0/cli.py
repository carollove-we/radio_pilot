from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import yaml

from .catalog import CatalogLoader
from .agent import Stage0Agent, Stage0InspectionError
from .contract_validation import ContractValidator
from .deepseek import DeepSeekChatClient, DeepSeekConfig, DeepSeekError
from .intent import DeepSeekIntentAnalyzer, IntentAnalysisError
from .scope import ScopeJudge
from .validation import validate_catalog
from .verification import run_catalog_agent_suite


def _load_yaml(path: str | Path) -> dict[str, Any]:
    value = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path}: expected YAML object")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gra-stage0")
    subparsers = parser.add_subparsers(dest="command", required=True)
    validate_parser = subparsers.add_parser("validate-catalog")
    validate_parser.add_argument("catalog")
    validate_parser.add_argument("--schemas", default="schemas")
    config_parser = subparsers.add_parser("validate-config")
    config_parser.add_argument("--schemas", default="schemas")
    config_parser.add_argument("--version-matrix", default="config/version_matrix.yaml")
    config_parser.add_argument("--safety-policy", default="config/safety_policy.yaml")
    decide_parser = subparsers.add_parser("decide")
    decide_parser.add_argument("request")
    decide_parser.add_argument("--catalog", default="catalog")
    decide_parser.add_argument("--version-matrix", default="config/version_matrix.yaml")
    decide_parser.add_argument("--safety-policy", default="config/safety_policy.yaml")
    decide_parser.add_argument("--approve-operation", action="append", default=[], choices=["transmit"], help="trusted operator approval; never sourced from the semantic agent")
    agent_parser = subparsers.add_parser("agent-check", help="run text -> DeepSeek -> deterministic scope decision")
    agent_parser.add_argument("text")
    agent_parser.add_argument("--environment", default="examples/environment-full.yaml")
    agent_parser.add_argument("--catalog", default="catalog")
    agent_parser.add_argument("--schemas", default="schemas")
    agent_parser.add_argument("--version-matrix", default="config/version_matrix.yaml")
    agent_parser.add_argument("--safety-policy", default="config/safety_policy.yaml")
    agent_parser.add_argument("--approve-operation", action="append", default=[], choices=["transmit"])
    suite_parser = subparsers.add_parser("agent-suite", help="run DeepSeek over every catalog scenario (uses paid API calls)")
    suite_parser.add_argument("--environment", default="examples/environment-full.yaml")
    suite_parser.add_argument("--catalog", default="catalog")
    suite_parser.add_argument("--schemas", default="schemas")
    suite_parser.add_argument("--version-matrix", default="config/version_matrix.yaml")
    suite_parser.add_argument("--safety-policy", default="config/safety_policy.yaml")
    suite_parser.add_argument("--all-utterances", action="store_true", help="check all 40 utterances instead of one per scenario")
    args = parser.parse_args(argv)

    if args.command == "validate-catalog":
        catalog = CatalogLoader().load(args.catalog)
        diagnostics = validate_catalog(catalog, args.schemas)
        print(json.dumps([item.as_dict() for item in diagnostics], ensure_ascii=False, indent=2))
        return 1 if diagnostics else 0
    if args.command == "validate-config":
        validator = ContractValidator(args.schemas)
        diagnostics = validator.validate("version-matrix.schema.json", _load_yaml(args.version_matrix), args.version_matrix)
        diagnostics.extend(validator.validate("safety-policy.schema.json", _load_yaml(args.safety_policy), args.safety_policy))
        print(json.dumps([item.as_dict() for item in sorted(diagnostics)], ensure_ascii=False, indent=2))
        return 1 if diagnostics else 0
    catalog = CatalogLoader().load(args.catalog)
    if args.command in {"agent-check", "agent-suite"}:
        try:
            client = DeepSeekChatClient(DeepSeekConfig.from_env())
            analyzer = DeepSeekIntentAnalyzer(client, catalog, args.schemas)
            judge = ScopeJudge(catalog, _load_yaml(args.version_matrix), _load_yaml(args.safety_policy))
            agent = Stage0Agent(analyzer, catalog, judge, Path(args.schemas))
            environment = _load_yaml(args.environment)
            if args.command == "agent-check":
                report = agent.inspect(args.text, environment, frozenset(args.approve_operation))
                print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
                return 0
            suite = run_catalog_agent_suite(agent, catalog, environment, 10 if args.all_utterances else 1)
            print(json.dumps(suite, ensure_ascii=False, indent=2, sort_keys=True))
            return 1 if suite["summary"]["failed"] else 0
        except (DeepSeekError, IntentAnalysisError, Stage0InspectionError) as error:
            print(json.dumps({"status": "error", "error": str(error)}, ensure_ascii=False), file=sys.stderr)
            return 4
    contracts = ContractValidator("schemas")
    request = _load_yaml(args.request)
    request_errors = contracts.validate("scope-request.schema.json", request, args.request)
    if request_errors:
        print(json.dumps([item.as_dict() for item in request_errors], ensure_ascii=False, indent=2))
        return 2
    judge = ScopeJudge(catalog, _load_yaml(args.version_matrix), _load_yaml(args.safety_policy))
    decision = judge.decide(request, frozenset(args.approve_operation))
    decision_errors = contracts.validate("scope-decision.schema.json", decision, "<decision>")
    if decision_errors:
        print(json.dumps([item.as_dict() for item in decision_errors], ensure_ascii=False, indent=2))
        return 3
    print(json.dumps(decision, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
