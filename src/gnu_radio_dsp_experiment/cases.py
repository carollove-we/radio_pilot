"""Shared experiment method with a separate stimulus and predictions per case."""


def uses_retired_method(experiment):
    """Recognize recorded declarations that require a new experiment."""
    document = experiment.get("document", {})
    plan = document.get("simulation_plan")
    return "execution_source" in experiment.get("artifact", {}) or (
        document.get("schema_version") == "dsp-experiment/v3"
        and isinstance(plan, dict)
        and (
            "fresh_execution_required" in plan
            or ("cases" not in plan and {"fixtures", "predictions"} <= plan.keys())
        )
    )


def case_plans(plan):
    shared = {key: value for key, value in plan.items() if key != "cases"}
    return [
        (case["id"], {**shared, "fixtures": case["fixtures"], "predictions": case["predictions"]})
        for case in plan["cases"]
    ]
