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
    values = dict(values)
    for key in tuple(values):
        value = values[key]
        document = value.get("document", value)
        if document.get("flowgraph_ir_id", ir_id) != ir_id:
            action = values.get("clearance", {}).get("experiment_action", {})
            exp_artifact = values.get("experiment", {}).get("artifact", {})
            experiment_id = exp_artifact.get("experiment_id")
            rerun = exp_artifact.get("method_rerun")
            retained = (
                key in {"experiment", "experiment_review", "analysis"}
                and action.get("decision") == "reuse"
                and action.get("experiment_id") == experiment_id
            ) or (
                key == "experiment_review"
                and isinstance(rerun, dict)
                and value.get("review_id") == rerun.get("source_experiment_review_id")
                and document.get("experiment_id") == rerun.get("source_experiment_id")
            )
            if not retained:
                values.pop(key)
    clearance = values.get("clearance")
    if clearance and "experiment" in values:
        exp_artifact = values["experiment"].get("artifact", {})
        action = clearance.get("experiment_action", {})
        is_reused = (
            action.get("decision") == "reuse"
            and action.get("experiment_id") == exp_artifact.get("experiment_id")
        )
        if not is_reused:
            clearance_id = clearance.get("artifact", {}).get("clearance_id")
            rerun = exp_artifact.get("method_rerun")
            stale_clearance = exp_artifact.get("original_clearance_id") != clearance_id
            stale_rerun = isinstance(rerun, dict) and action.get("decision") != "rerun_method"
            if stale_clearance or stale_rerun:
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
        if child == "experiment_review" and isinstance(parent_artifact.get("method_rerun"), dict):
            expected = parent_artifact["method_rerun"].get("source_experiment_id")
        document = values[child].get("document", values[child])
        if field in document and document[field] != expected:
            values.pop(child)
    return values


def release_ready(delivery, analysis):
    if not delivery or not analysis:
        return False
    document = analysis.get("document", analysis)
    common = all(document.get(field) is not None and document.get(field) == delivery.get(field)
                 for field in ("experiment_id", "experiment_review_id", "simulation_report_id"))
    if document.get("route") != "release" or not common:
        return False
    same_compile = document.get("original_compile_report_id") is not None and document["original_compile_report_id"] == delivery.get("compile_report_id")
    reused = delivery.get("verification_reuse")
    if reused:
        from gnu_radio_artifacts import content_id
        source_analysis_id = reused.get("source_analysis_id")
        return ((same_compile or (source_analysis_id is not None and source_analysis_id == content_id("dsp-analysis", document)))
                and document.get("flowgraph_ir_id") is not None
                and reused.get("source_flowgraph_ir_id") == document["flowgraph_ir_id"]
                and reused.get("original_clearance_id") == delivery.get("original_clearance_id")
                and delivery.get("compile_outcome") == "compiled")
    return same_compile and document.get("flowgraph_ir_id") is not None and document["flowgraph_ir_id"] == delivery.get("flowgraph_ir_id")
