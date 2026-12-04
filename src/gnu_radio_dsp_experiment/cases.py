"""Shared experiment method with a separate stimulus and predictions per case."""


def case_plans(plan):
    if "cases" not in plan:
        return [(None, plan)]
    shared = {key: value for key, value in plan.items() if key != "cases"}
    return [
        (case["id"], {**shared, "fixtures": case["fixtures"], "predictions": case["predictions"]})
        for case in plan["cases"]
    ]
