"""Workflow roles and transitions shared by scheduling and presentation."""

# One stage definition supplies role, reader scope, submit tool and result pointer.
STAGES = {
    "original_review": (
        "dsp-reviewer",
        "original",
        "gnu-radio-dsp-review_submit",
        "original_review",
        "Compare the complete design to trusted requirements, rates, interfaces and hardware conditions. Investigate only unresolved facts that could change this verdict; required evidence unavailable means blocked.",
    ),
    "experiment_design": (
        "simulation-analyst",
        "experiment",
        "gnu-radio-dsp-experiment_submit",
        "experiment",
    ),
    "experiment_review": (
        "dsp-reviewer",
        "experiment",
        "gnu-radio-dsp-experiment_review",
        "experiment_review",
        "Check the complete experiment graph against the current requirements and approved original, including functional coverage, simulation substitutions, representative inputs, measurement source and frozen typed predictions. Required source or semantic evidence unavailable means blocked.",
    ),
    "experiment_execution": (
        "simulation-analyst",
        "experiment",
        "gnu-radio-dsp-experiment_report",
        "analysis",
    ),
}


def assignment(stage):
    role, scope, submit, *_ = STAGES[stage]
    result = {"role": role, "reader_scope": scope, "submit_tool": submit}
    if len(STAGES[stage]) > 4:
        result["review_goal"] = STAGES[stage][4]
    return result


def current_artifacts(values, ir_id):
    """Filter superseded pointers, including tasks written by older versions.

    This is scheduling metadata, not execution authorization. Full validators
    still verify hashes, immutable history and independent review evidence.
    """
    from gnu_radio_dsp_experiment.cases import uses_retired_method

    values = dict(values)
    exp_doc = values.get("experiment", {}).get("document", {})
    exp_artifact = values.get("experiment", {}).get("artifact", {})
    approved = exp_artifact.get("approved_method")
    clearance = values.get("clearance")
    clearance_id = (clearance or {}).get("artifact", {}).get("clearance_id")

    for key in tuple(values):
        value = values[key]
        document = value.get("document", value)
        if document.get("flowgraph_ir_id", ir_id) != ir_id:
            root_review = (
                key == "experiment_review"
                and isinstance(approved, dict)
                and exp_doc.get("flowgraph_ir_id") == ir_id
                and value.get("review_id") == approved.get("source_experiment_review_id")
                and document.get("experiment_id") == approved.get("source_experiment_id")
            )
            if not root_review:
                values.pop(key)

    if "experiment" in values:
        action = (clearance or {}).get("experiment_action", {})
        stale_clearance = clearance is None or (
            clearance_id is not None
            and exp_artifact.get("original_clearance_id") != clearance_id
        )
        stale_decision = (
            isinstance(approved, dict) and action.get("decision") != approved.get("mode")
        )
        if stale_clearance or stale_decision or uses_retired_method(values["experiment"]):
            values.pop("experiment", None)
            values.pop("experiment_review", None)
            values.pop("analysis", None)

    for child, parent, field, identity in (
        ("experiment_review", "experiment", "experiment_id", "experiment_id"),
        ("analysis", "experiment", "experiment_id", "experiment_id"),
        ("analysis", "experiment_review", "experiment_review_id", "review_id"),
    ):
        if child not in values:
            continue
        parent_value = values.get(parent, {})
        parent_artifact = parent_value.get("artifact", parent_value)
        expected = parent_artifact.get(identity)
        if child == "experiment_review" and isinstance(
            parent_artifact.get("approved_method"), dict
        ):
            expected = parent_artifact["approved_method"].get("source_experiment_id")
        document = values[child].get("document", values[child])
        if field in document and document[field] != expected:
            values.pop(child)
    return values


def release_ready(delivery, analysis):
    if not delivery or not analysis:
        return False
    document = analysis.get("document", analysis)
    return (
        document.get("route") == "release"
        and delivery.get("compile_outcome") == "compiled"
        and all(
            document.get(field) is not None and document.get(field) == delivery.get(field)
            for field in (
                "flowgraph_ir_id",
                "experiment_id",
                "experiment_review_id",
                "simulation_report_id",
            )
        )
        and document.get("original_compile_report_id") is not None
        and document["original_compile_report_id"] == delivery.get("compile_report_id")
    )
