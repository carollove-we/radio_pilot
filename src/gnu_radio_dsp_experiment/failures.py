"""Persist execution faults and require attribution before further mutations."""

import traceback
from functools import wraps
from pathlib import Path

from gnu_radio_artifacts import content_id, read_object, utc_now
from gnu_radio_artifacts.attempts import ExecutionCancelled, attempt_directory
from gnu_radio_artifacts.storage import write_pointer
from gnu_radio_flowgraph_ir.current import read_active_ir, task_binding
from gnu_radio_flowgraph_ir.paths import absolute_path
from gnu_radio_review.reads import load_item, save_item


def execution_binding(state):
    experiment = read_object(state / "dsp-experiment.json")
    review = read_object(state / "dsp-experiment-review.json")
    return {
        "task_binding": task_binding(state),
        "flowgraph_ir_id": read_active_ir(state)["flowgraph_ir_id"],
        "experiment_id": experiment["artifact"]["experiment_id"],
        "experiment_review_id": review["review_id"],
    }


def current_failure(state):
    experiment_path = state / "dsp-experiment.json"
    if not experiment_path.is_file():
        return None
    artifact = read_object(experiment_path).get("artifact", {})
    experiment_id = artifact.get("experiment_id")
    if not experiment_id:
        return None
    path = state / "dsp-experiments" / experiment_id / "execution-failure.json"
    if not path.is_file():
        return None
    if not (state / "dsp-experiment-review.json").is_file():
        return None
    binding = execution_binding(state)
    identity = read_object(path)["failure_id"]
    record = load_item(state, identity)
    if record.get("binding") != binding:
        return None
    return {**record, "failure_id": identity}


def feedback(state, failure):
    base = state / "dsp-experiments" / failure["binding"]["experiment_id"]
    result = {
        "status": "needs_attribution", "failure_id": failure["failure_id"],
        "operation": failure["operation"], "failure_code": failure["failure_code"],
        "allowed_routes": failure["allowed_routes"],
        "allowed_actions": ["gnu-radio-context_read", "gnu-radio-dsp-experiment_report"],
        "available_reports": [str((base / stage / "report.json").relative_to(state))
                              for stage in ("generation", "compilation", "simulation")
                              if (base / stage / "report.json").is_file()],
        "read_with": {
            "task_id": state.name, "artifact_id": failure["failure_id"],
        },
        "instruction": "Pass read_with unchanged to gnu-radio-context_read; it is an independent artifact. Submit one attributed report, then return to Planner.",
        **{k: v for k, v in failure["diagnostic"].items()
           if k in {"attempt_id", "stderr_excerpt", "measurement_error", "failed_checks", "failed_check_count", "failed_cases", "failed_case_ids", "capture_ids", "report_ref"}},
    }
    analysis_path = state / "dsp-analysis.json"
    if analysis_path.is_file():
        analysis = read_object(analysis_path)
        if analysis["document"].get("failure_id") == failure["failure_id"]:
            result.update(
                status="reported", analysis_id=analysis["analysis_id"],
                allowed_actions=["gnu-radio-context_read"],
                instruction="The failure analysis is recorded. Return its analysis_id to Planner and end this assignment.",
            )
    return result


def require_execution(state):
    failure = current_failure(state)
    if failure is None:
        return
    recovery_path = state / "workflow-recovery.json"
    if recovery_path.is_file():
        from gnu_radio_review.workflow_control import recovery_phase

        recovery = read_object(recovery_path)
        if (recovery.get("failure_id") == failure["failure_id"]
                and recovery_phase(state) == "experiment_execution"):
            return
    error = ValueError("Execution stopped after a recorded failure; complete attribution and hand off to Planner")
    error.details = feedback(state, failure)
    raise error


def execution_step(operation, stage):
    def decorate(function):
        @wraps(function)
        def call(workflow, *args, **kwargs):
            # Reject stale or unapproved requests before recording a stage fault.
            approved = workflow.approved(for_execution=True)
            binding = execution_binding(workflow.state_dir)
            base = workflow.state_dir / "dsp-experiments" / binding["experiment_id"]
            if operation == "compile":
                reuses_sim = workflow._reuses_simulation(approved[0])
                if not reuses_sim and not (base / "generated" / f"{workflow.task_id}.grc").is_file():
                    raise ValueError("approved DSP simulation GRC has not been generated")
            if operation == "run":
                workflow.compile_get()
            if operation == "finalize":
                simulation = workflow.run_get()
                if simulation["outcome"] != "passed":
                    raise ValueError("original flowgraph cannot be compiled before DSP prediction passes")
            # Only a validated recovery can reach this point with an active fault.
            # Consume it once so later stages can proceed after analysis invalidation.
            (workflow.state_dir / "dsp-experiments" / binding["experiment_id"] /
             "execution-failure.json").unlink(missing_ok=True)
            try:
                result = function(workflow, *args, **kwargs)
            except (ExecutionCancelled, InterruptedError):
                raise
            except (OSError, ValueError, RuntimeError, ImportError) as error:
                details = getattr(error, "details", {})
                if details.get("failure_id"):
                    raise
                directory = details.get("diagnostic_directory")
                if directory:
                    details = {**details, **_log_excerpt(workflow.state_dir, Path(directory))}
                owner = details.get("failure_owner")
                routes = {"planner": ["revise_planner"], "analyst": ["revise_analyst"]}.get(owner, ["blocked"])
                failure = record_failure(workflow.state_dir, binding, operation, stage, routes,
                                         str(error), details, traceback.format_exc())
                error.details = {**details, **feedback(workflow.state_dir, failure)}
                raise
            outcome = result.get("outcome", result.get("compile_outcome"))
            if outcome is not None and outcome not in {"compiled", "passed"}:
                routes = ["revise_planner", "blocked"] if operation == "finalize" else [
                    "revise_analyst", "revise_planner", "blocked",
                ]
                report = result.pop("failed_compile", result)
                runtimes = [report.get("runtime", {})]
                runtimes.extend(case["report"]["runtime"] for case in report.get("cases", []))
                startup_failed = any(item.get("failure_kind") == "startup_failed"
                                     for item in (report, report.get("stage", {}), *runtimes))
                if startup_failed:
                    routes = ["blocked"]
                failed_stage = "prediction" if outcome == "prediction_mismatch" else stage
                measurement_error = (result.get("measurement") or {}).get("error")
                failed_cases = _failed_cases(report)
                failed_case_ids = [case["case_id"] for case in failed_cases]
                failed = [{"asset_id": c["prediction"]["asset_id"], "metric": c["prediction"]["metric"],
                           "observed": c.get("observed"),
                           **({"case_id": c["case_id"]} if "case_id" in c else {}),
                           **{k: v for k, v in c["prediction"].items()
                              if k in {"expected", "minimum", "maximum", "tolerance", "abs_tolerance", "rel_tolerance"}}}
                          for c in result.get("prediction_checks", []) if not c["passed"]]
                diagnostic = {
                    "failure_code": "STARTUP_FAILED" if startup_failed else outcome.upper(),
                    "report_id": report.get("report_id"),
                    "report_ref": {"task_id": workflow.task_id, "artifact_id": save_item(workflow.state_dir, report)},
                    "capture_ids": list(dict.fromkeys(item["asset_id"] for item in result.get("outputs", []))),
                }
                if failed_cases:
                    diagnostic["failed_cases"] = failed_cases
                    diagnostic["failed_case_ids"] = failed_case_ids
                if report.get("attempt_id"):
                    diagnostic["attempt_id"] = report["attempt_id"]
                    stage_dir = base / ("compilation" if operation == "compile" else "simulation")
                    if operation == "finalize":
                        stage_dir = (workflow.state_dir / "compilations"
                                     / report["flowgraph_ir_id"] / report["compile_id"])
                    try:
                        directory = attempt_directory(stage_dir, report)
                    except (OSError, ValueError):
                        pass
                    else:
                        first_case = failed_case_ids[0] if failed_case_ids else None
                        diagnostic.update(_log_excerpt(workflow.state_dir, directory, case_id=first_case))
                if measurement_error:
                    diagnostic["measurement_error"] = measurement_error[-2000:]
                if failed:
                    diagnostic.update(failed_checks=failed[:8], failed_check_count=len(failed))
                default_message = (
                    f"{outcome} in case(s) {', '.join(failed_case_ids)}"
                    if failed_case_ids
                    else outcome
                )
                record_failure(workflow.state_dir, binding, operation, failed_stage, routes,
                               measurement_error or diagnostic.get("stderr_excerpt")
                               or result.get("diagnostic_excerpt") or default_message, diagnostic)
            return result
        return call
    return decorate


def _failed_cases(report):
    items = []
    for case in report.get("cases", []):
        case_report = case["report"]
        if case_report["outcome"] == "passed":
            continue
        runtime = case_report.get("runtime", {})
        entry = {
            "case_id": case["id"],
            "outcome": case_report["outcome"],
            "exit_code": runtime.get("exit_code"),
            "timed_out": runtime.get("timed_out"),
        }
        if runtime.get("failure_kind"):
            entry["failure_kind"] = runtime["failure_kind"]
        missing = [
            output["asset_id"]
            for output in case_report.get("outputs", [])
            if not output.get("exists")
            or (not output.get("bytes") and not output.get("allow_empty", False))
        ]
        if missing:
            entry["missing_outputs"] = missing
        measurement_error = (case_report.get("measurement") or {}).get("error")
        if measurement_error:
            entry["measurement_error"] = measurement_error[-500:]
        items.append(entry)
    return items


def _log_excerpt(state, directory, *, case_id=None):
    candidates = [directory / "process-stderr.log"]
    if case_id:
        candidates.append(directory / "cases" / case_id / "runtime.log")
    candidates.append(directory / "runtime.log")
    for path in candidates:
        try:
            if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(state.resolve()):
                continue
            with path.open("rb") as stream:
                stream.seek(0, 2)
                stream.seek(max(0, stream.tell() - 4000))
                excerpt = stream.read(4000).decode("utf-8", "replace").strip()
        except (OSError, RuntimeError):
            continue
        if excerpt:
            return {"stderr_excerpt": excerpt}
    return {}


def record_failure(state, binding, operation, stage, routes, message, diagnostic, trace=""):
    record = {
        "kind": "experiment-execution-failure/v1", "binding": binding,
        "operation": diagnostic.get("operation", operation), "stage": stage,
        "failure_code": diagnostic.get("failure_code", "EXECUTION_STAGE_FAILED"),
        "allowed_routes": routes, "message": message, "diagnostic": diagnostic,
        "traceback": trace[-16000:], "recorded_at": utc_now(),
    }
    identity = save_item(state, record)
    write_pointer(state / "dsp-experiments" / binding["experiment_id"] /
                  "execution-failure.json", {"failure_id": identity})
    return {**record, "failure_id": identity}


def verify_failure_report(workflow, document):
    identity = document.get("failure_id")
    if identity is None:
        return
    record = load_item(workflow.state_dir, identity)
    if (record.get("kind") != "experiment-execution-failure/v1"
            or record.get("binding") != execution_binding(workflow.state_dir)):
        raise ValueError("Failure evidence belongs to another design, epoch or experiment")
    if document["stage"] != record["stage"] or document["route"] not in record["allowed_routes"]:
        error = ValueError("Analysis must use the failed stage and an allowed attribution route")
        error.details = feedback(workflow.state_dir, {**record, "failure_id": identity})
        raise error


def require_experiment_change(state):
    failure = current_failure(state)
    if failure is None:
        return
    path = state / "dsp-analysis.json"
    if path.is_file():
        recorded = read_object(path)
        analysis = recorded["document"]
        if (recorded["analysis_id"] == content_id("dsp-analysis", analysis)
                and analysis.get("failure_id") == failure["failure_id"]
                and analysis.get("route") == "revise_analyst"
                and "revise_analyst" in failure["allowed_routes"]):
            return
    require_execution(state)


def reject_output_conditions(workflow, conditions):
    # Captures are produced by execution. Requiring them before resume creates
    # a circular dependency between recovery and the operation it must allow.
    experiment = workflow.experiment()
    graph = experiment["simulation_flowgraph"]
    declared = experiment["document"]["simulation_flowgraph"]
    original = workflow.original()[0]
    output_paths = {
        absolute_path(asset["path"])
        for document in (graph, original, declared)
        for asset in document["assets"] if asset["direction"] == "output"
    }
    if any(condition["kind"] == "file" and absolute_path(condition["value"]) in output_paths
           for condition in conditions):
        raise ValueError("Recovery conditions must describe a missing prerequisite; capture outputs are created during execution")
