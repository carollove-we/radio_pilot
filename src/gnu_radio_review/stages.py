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
    "core_selection": (
        "simulation-analyst",
        "core",
        "gnu-radio-dsp-experiment_core_submit",
        "core",
    ),
    "core_review": (
        "dsp-reviewer",
        "core",
        "gnu-radio-dsp-experiment_core_review",
        "core_review",
        "Check exact projection, parameters, internal edges, boundaries and coverage of the required computation. Do not re-derive the approved original block transfer functions or design fixtures here. A demonstrated original fault still routes to Planner.",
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
        "Check core coverage, exact original projection and boundaries together with the complete input plan, measurement source, typed predictions and the block behavior those derivations depend on. Required source or semantic evidence unavailable means blocked, never approval by assumption.",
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
            values.pop(key)
    for child, parent, field, identity in (
        ("core_review", "core", "core_id", "core_id"),
        ("experiment", "core", "core_id", "core_id"),
        ("experiment_review", "experiment", "experiment_id", "experiment_id"),
        ("analysis", "experiment", "experiment_id", "experiment_id"),
        ("analysis", "experiment_review", "experiment_review_id", "review_id"),
    ):
        if child not in values:
            continue
        parent_value = values.get(parent, {})
        expected = parent_value.get("artifact", parent_value).get(identity)
        document = values[child].get("document", values[child])
        if field in document and document[field] != expected:
            values.pop(child)
    return values


def release_ready(delivery, analysis):
    if not delivery or not analysis:
        return False
    document = analysis.get("document", analysis)
    return document.get("route") == "release" and all(
        document.get(field) is not None and document.get(field) == delivery.get(target)
        for field, target in (
            ("flowgraph_ir_id", "flowgraph_ir_id"),
            ("experiment_id", "experiment_id"),
            ("experiment_review_id", "experiment_review_id"),
            ("simulation_report_id", "simulation_report_id"),
            ("original_compile_report_id", "compile_report_id"),
        )
    )
