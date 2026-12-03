"""Display recorded outcomes and identity links without executing file validation."""

from gnu_radio_artifact_schema import (
    validate_dsp_analysis,
    validate_dsp_compile_report,
    validate_dsp_simulation_report,
)
from gnu_radio_artifacts import content_id as _id
from gnu_radio_artifacts import read_object as _json
from gnu_radio_artifacts.reports import validate_report


def _matches(document, expected):
    if any(document.get(key) != value for key, value in expected.items()):
        raise ValueError("recorded report does not match current task evidence")


def results(workflow):
    context = workflow.recorded_context()
    experiment, review = context["experiment"], context["review"]
    simulation = delivery = analysis = None
    if experiment:
        identity = experiment["artifact"]["experiment_id"]
        base = workflow.experiment_directory(experiment)
        approved = experiment["artifact"].get("approved_method")
        sim_exp_id = (
            approved["simulation_experiment_id"]
            if isinstance(approved, dict) and approved.get("mode") == "reuse"
            else identity
        )
        sim_base = workflow.state_dir / "dsp-experiments" / sim_exp_id
        review_id = review["review_id"] if review else None
        binding = {"task_id": workflow.task_id, "experiment_id": identity,
                   "experiment_review_id": review_id}
        sim_binding = {"task_id": workflow.task_id, "experiment_id": sim_exp_id,
                       "experiment_review_id": review_id}

        def report(folder, relative, prefix, validate, expected):
            path = folder / relative / "report.json"
            if not path.is_file():
                return None
            document = _json(path)
            validate_report(document, task_id=workflow.task_id, expected=expected)
            return document

        dsp_compile = report(sim_base, "compilation", "dsp-compile-report", validate_dsp_compile_report, sim_binding)
        source = experiment["artifact"].get("execution_source")
        if source:
            path = workflow.state_dir / "dsp-experiments" / source["experiment_id"] / "compilation" / "report.json"
            dsp_compile = _json(path)
            validate_report(dsp_compile, task_id=workflow.task_id, expected={"experiment_id": source["experiment_id"], "experiment_review_id": source["review_id"]})
        simulation = report(sim_base, "simulation", "dsp-simulation-report", validate_dsp_simulation_report, sim_binding)
        if simulation:
            _matches(simulation, {"compile_report_id": dsp_compile["report_id"] if dsp_compile else None})
        original, clearance, index, environment = workflow.original()
        from gnu_radio_dsp_experiment.verification import current_delivery

        delivery = current_delivery(workflow, experiment, original, clearance)
        if delivery:
            if not simulation or simulation["outcome"] != "passed" or not review or review["document"]["verdict"] != "approved":
                raise ValueError("recorded delivery lacks an approved passing experiment")
            ir_id = original["artifact"]["ir_id"]
            compiled = None
            for path in (workflow.state_dir / "compilations" / ir_id).glob("*/report.json"):
                candidate = _json(path)
                if candidate.get("report_id") == delivery["compile_report_id"]:
                    compiled = candidate
                    break
            if compiled is None:
                raise ValueError("recorded delivery has no matching compilation")
            validate_report(compiled, task_id=workflow.task_id)
            _matches(compiled, {"task_id": workflow.task_id, "flowgraph_ir_id": ir_id,
                                "clearance_id": clearance["artifact"]["clearance_id"],
                                "block_snapshot_id": index["snapshot_id"],
                                "environment_snapshot_id": environment["snapshot_id"], "outcome": "compiled"})
            _matches(delivery, {**binding, "flowgraph_ir_id": ir_id,
                               "simulation_report_id": simulation["report_id"],
                               "compile_report_id": compiled["report_id"],
                               "compile_outcome": "compiled", "route": "release",
                               **{k: compiled[k] for k in ("grc_path", "grc_sha256", "python_path", "python_sha256")}})
        path = workflow.state_dir / "dsp-analysis.json"
        if path.is_file():
            analysis = _json(path)
            document = analysis["document"]
            validate_dsp_analysis(document)
            if (analysis["analysis_id"] != _id("dsp-analysis", document) or
                    _json(base / "analyses" / f"{analysis['analysis_id']}.json") != analysis):
                raise ValueError("recorded Analyst report differs from immutable history")
            _matches(document, {"experiment_id": identity,
                                "flowgraph_ir_id": experiment["document"]["flowgraph_ir_id"],
                                "experiment_review_id": binding["experiment_review_id"]})
            if document["route"] == "release" and not delivery:
                raise ValueError("recorded Analyst release lacks current delivery")
    return {"context": context, "simulation": simulation, "delivery": delivery, "analysis": analysis}
