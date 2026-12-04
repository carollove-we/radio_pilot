"""Complete experiment input provenance and frozen measurement contracts."""

from typing import Any
from gnu_radio_review.evidence import EvidenceError, reference_index
from .cases import case_plans
from .measurements import validate_measurement_program


def _external_device_or_network(block_id: str, block: dict[str, Any]) -> bool:
    name = block_id.lower()
    return (
        block.get("semantics", {}).get("hardware_related", False)
        or name.startswith(
            (
                "qtgui_",
                "audio_",
                "video_",
                "uhd_",
                "soapy_",
                "osmosdr_",
                "iio_",
                "zeromq_",
            )
        )
        or any(token in name for token in ("_udp_", "_tcp_", "_socket_"))
    )


def check_input_basis(
    document: dict[str, Any], original: dict[str, Any], task_spec: dict[str, Any]
) -> None:
    basis = document["simulation_plan"]["input_basis"]

    def invalid(message: str):
        refs = reference_index(task_spec)
        raise EvidenceError(
            message,
            scope="task",
            task_id=task_spec["task_id"],
            **refs,
        )

    if basis["task_spec_id"] != task_spec["task_spec_id"]:
        invalid("simulation input basis does not cite the current TaskSpec")
    if task_spec.get("schema_version") != "task-spec/v4":
        invalid("complete experiments require current task-spec/v4 design requirements")
    required = {r["id"] for r in task_spec["requirements"]}
    cited = set()
    for claim in basis["claims"]:
        if claim["source_kind"] == "requirement" and claim["source_ref"] in required:
            cited.add(claim["source_ref"])
        elif (
            claim["source_kind"] == "original_ir"
            and claim["source_ref"] == original["artifact"]["ir_id"]
        ):
            continue
        else:
            invalid(
                "input basis must cite current design requirement IDs or the original IR"
            )
    if cited != required:
        invalid("input basis must cover all current effective requirements")


def validate_predictions(document: dict[str, Any]) -> None:
    for case_id, plan in case_plans(document["simulation_plan"]):
        try:
            _validate_case_predictions({**plan, "assets": document["simulation_flowgraph"]["assets"]})
        except ValueError as error:
            if case_id is None:
                raise
            raise ValueError(f"case {case_id}: {error}") from error


def _validate_case_predictions(plan: dict[str, Any]) -> None:
    if not plan.get("measurement_program"):
        raise ValueError("experiments require an Analyst-defined measurement_program")
    validate_measurement_program(plan)
    outputs = {a["id"] for a in plan["assets"] if a["direction"] == "output"}
    contract = {item["asset_id"] for item in plan["measurement_program"]["outputs"]}
    if outputs != contract:
        raise ValueError(
            "measurement contract must cover exactly the declared output assets"
        )
    if any("value_type" not in p for p in plan["predictions"]):
        raise ValueError("Analyst-defined predictions must declare value_type")
