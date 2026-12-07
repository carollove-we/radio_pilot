"""The recorded experiment contract and its per-case plan views."""

from gnu_radio_artifact_schema import DSP_EXPERIMENT_SCHEMA_VERSION
from gnu_radio_artifacts import read_object

_ARTIFACT_FIELDS = {
    "experiment_id", "original_clearance_id", "fixture_generator", "task_binding",
    "experiment_epoch", "recorded_at", "verification",
}
_PLAN_FIELDS = {"input_basis", "measurement_program", "cases"}


def has_current_experiment_contract(value):
    """Identify current records before applying their full evidence validators."""
    if not isinstance(value, dict):
        return False
    artifact = value.get("artifact")
    document = value.get("document")
    if not isinstance(artifact, dict) or not isinstance(document, dict):
        return False
    plan = document.get("simulation_plan")
    return (
        _ARTIFACT_FIELDS <= artifact.keys() <= _ARTIFACT_FIELDS | {"approved_method"}
        and document.get("schema_version") == DSP_EXPERIMENT_SCHEMA_VERSION
        and isinstance(plan, dict)
        and plan.keys() == _PLAN_FIELDS
        and isinstance(plan["cases"], list)
        and bool(plan["cases"])
    )


def read_current_experiment(state):
    path = state / "dsp-experiment.json"
    if path.is_file():
        value = read_object(path)
        if has_current_experiment_contract(value):
            return value
    return None


def case_plans(plan):
    shared = {key: value for key, value in plan.items() if key != "cases"}
    return [
        (case["id"], {**shared, "fixtures": case["fixtures"], "predictions": case["predictions"]})
        for case in plan["cases"]
    ]
