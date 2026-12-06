from __future__ import annotations

import json
from functools import lru_cache
from importlib.resources import files
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker


@lru_cache(maxsize=None)
def _schema(filename: str) -> dict[str, Any]:
    resource = files(__package__).joinpath("schemas", filename)
    schema = json.loads(resource.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return schema


@lru_cache(maxsize=None)
def _validator(filename: str) -> Draft202012Validator:
    return Draft202012Validator(_schema(filename), format_checker=FormatChecker())


FLOWGRAPH_SCHEMA_VERSION = _schema("flowgraph-ir-v1.schema.json")["properties"][
    "schema_version"
]["const"]
REVIEW_SCHEMA_VERSION = _schema("dsp-review-v1.schema.json")["properties"]["schema_version"][
    "const"
]
CLEARANCE_SCHEMA_VERSION = _schema("reviewer-clearance-v1.schema.json")["properties"][
    "schema_version"
]["const"]
COMPILE_SCHEMA_VERSION = _schema("compile-run-v1.schema.json")["properties"][
    "schema_version"
]["const"]
DSP_EXPERIMENT_SCHEMA_VERSION = _schema("dsp-experiment-v3.schema.json")["properties"]["schema_version"]["const"]
DSP_EXPERIMENT_REVIEW_SCHEMA_VERSION = _schema("dsp-experiment-review-v1.schema.json")["properties"]["schema_version"]["const"]


def validate_document(document: Any, filename: str, label: str) -> None:
    errors = sorted(
        _validator(filename).iter_errors(document),
        key=lambda error: [str(part) for part in error.absolute_path],
    )
    if not errors:
        return
    error = errors[0]
    location = ".".join(str(part) for part in error.absolute_path) or "$"
    raise ValueError(f"{label} schema violation at {location}: {error.message}")


def _node_description_view(graph: Any) -> Any:
    """Validate legacy artifacts without rewriting the bytes covered by their IDs."""
    if not isinstance(graph, dict) or not isinstance(graph.get("nodes"), list):
        return graph
    nodes = []
    for node in graph["nodes"]:
        if isinstance(node, dict) and "role" in node and "description" not in node:
            node = dict(node)
            node["description"] = node.pop("role")
        nodes.append(node)
    return {**graph, "nodes": nodes}


def validate_flowgraph_draft(document: Any) -> None:
    validate_document(_node_description_view(document), "flowgraph-ir-v1.schema.json", "flowgraph IR")


def validate_review_draft(document: Any) -> None:
    validate_document(document, "dsp-review-v1.schema.json", "DSP review")


def validate_clearance_artifact(document: Any) -> None:
    validate_document(
        document,
        "reviewer-clearance-v1.schema.json",
        "reviewer clearance",
    )


def validate_compile_report(document: Any) -> None:
    validate_document(document, "compile-run-v1.schema.json", "compile report")


def validate_dsp_experiment(document: Any, *, allow_legacy: bool = False) -> None:
    if isinstance(document, dict):
        if "simulation_flowgraph" in document:
            document = {**document, "simulation_flowgraph": _node_description_view(document["simulation_flowgraph"])}
        plan = document.get("simulation_plan")
        if allow_legacy and isinstance(plan, dict):
            # Keep stored declarations and their content IDs intact.
            plan = dict(plan)
            if type(plan.get("fresh_execution_required")) is bool:
                del plan["fresh_execution_required"]
            if "cases" not in plan:
                case = {"id": "default"}
                for field in ("fixtures", "predictions"):
                    if field in plan:
                        case[field] = plan.pop(field)
                plan["cases"] = [case]
            document = {**document, "simulation_plan": plan}
    validate_document(document, "dsp-experiment-v3.schema.json", "DSP experiment")


def validate_dsp_experiment_review(document: Any) -> None:
    validate_document(document, "dsp-experiment-review-v1.schema.json", "DSP experiment review")


def validate_dsp_compile_report(document: Any) -> None:
    validate_document(document, "dsp-compile-run-v1.schema.json", "DSP compilation report")


def validate_dsp_simulation_report(document: Any) -> None:
    validate_document(document, "dsp-simulation-run-v1.schema.json", "DSP simulation report")


def validate_dsp_analysis(document: Any) -> None:
    validate_document(document, "dsp-analysis-v1.schema.json", "DSP Analyst report")
