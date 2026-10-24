"""Execute and independently check the documented finite float32 gain experiment.

This checker never authors reviews or releases. Run it only after OpenCode's
Planner, independent Reviewers and Analyst have completed the model experiment.
The final original graph is executed on the host, with a 20-second stop guard.
"""

import argparse
import hashlib
import json
import re
import shutil
import struct
import threading
from pathlib import Path

from gnu_radio_artifacts import read_object
from gnu_radio_dsp_experiment import DspExperimentWorkflow
from gnu_radio_execution import FinalFlowgraphExecutor
from gnu_radio_flowgraph_ir.paths import absolute_path
from gnu_radio_review.planner_stage import stage_context


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task_id")
    parser.add_argument(
        "--output", type=Path, default=Path("outputs/workflow-real-model-20261023")
    )
    parser.add_argument(
        "--events", type=Path,
        default=Path(".cache/workflow-refactor-model/events.jsonl"),
    )
    args = parser.parse_args()
    if not re.fullmatch(r"task-[0-9a-f]{16}", args.task_id):
        parser.error("task_id must be a verified GNU Radio artifact task ID")
    output = args.output.resolve()
    state = Path(".cache/gnu-radio-agent/runs") / args.task_id
    status = stage_context(state, verify_evidence=True)
    assert status["phase"] == "release", status
    assert not (state / "dsp-core-review.json").exists(), "Expected two-review path"
    workflow = DspExperimentWorkflow(
        state,
        args.task_id,
        Path(".cache/gnu-radio-blocks/index.json"),
        Path(".cache/gnu-radio-environment/snapshot.json"),
    )
    experiment, review = workflow.approved()
    simulation = workflow.run_get()
    analysis = workflow.analysis_get()
    original_review = read_object(state / "dsp-review.json")
    reviewer_ids = []
    for review_id in (original_review["artifact"]["review_id"], review["review_id"]):
        proof = read_object(state / "review-evidence/approvals" / f"{review_id}.json")
        reviewer_ids.append(proof["reviewer_session_id"])
        shutil.copy2(
            state / "review-evidence/approvals" / f"{review_id}.json",
            output / f"{review_id}-proof.json",
        )
    spec = read_object(state / "task-spec.json")
    assert len(set(reviewer_ids)) == 2
    assert spec["source_session_id"] not in reviewer_ids
    events = [json.loads(line) for line in args.events.read_text().splitlines()]
    assert any(
        event.get("part", {}).get("tool") == "skill"
        and event["part"]["state"].get("status") == "completed"
        for event in events
    ), "No completed native skill load"
    for session_id in reviewer_ids:
        matching = [
            event["part"]["state"] for event in events
            if event.get("sessionID") == spec["source_session_id"]
            and event.get("part", {}).get("tool") == "task"
            and event["part"]["state"].get("status") == "completed"
            and event["part"]["state"].get("metadata", {}).get("sessionId") == session_id
        ]
        assert len(matching) == 1, "Reviewer proof lacks its native host event"
        assert matching[0]["input"]["subagent_type"] == "dsp-reviewer"
        assert matching[0]["metadata"]["model"] == {
            "modelID": "deepseek-flash", "providerID": "deepseek1"
        }
    input_bytes = (output / "input.f32").read_bytes()
    values = [((n % 17) - 8) / 16 for n in range(2048)]
    assert input_bytes == struct.pack("<2048f", *values)
    executor = FinalFlowgraphExecutor(
        state,
        args.task_id,
        workflow.block_index,
        workflow.environment,
        expected_epoch=status["active_ir"]["epoch"],
        expected_ir_id=status["active_ir"]["flowgraph_ir_id"],
        expected_experiment_id=experiment["artifact"]["experiment_id"],
        expected_review_id=review["review_id"],
    )
    guard = threading.Timer(20, executor.stop)
    guard.start()
    try:
        execution = executor.run()
    finally:
        guard.cancel()
    (output / "final-execution.json").write_text(json.dumps(execution, indent=2))
    assert execution["outcome"] == "executed", execution
    actual_bytes = (output / "output.f32").read_bytes()
    expected_bytes = struct.pack("<2048f", *[2 * x for x in values])
    assert len(actual_bytes) == len(expected_bytes)
    actual = struct.unpack("<2048f", actual_bytes)
    max_error = max(abs(y - 2 * x) for x, y in zip(values, actual))
    report = {
        "real_model_e2e": True,
        "provider": "deepseek1/deepseek-flash",
        "task_id": args.task_id,
        "root_session_id": spec["source_session_id"],
        "task_spec_id": spec["task_spec_id"],
        "flowgraph_ir_id": status["active_ir"]["flowgraph_ir_id"],
        "experiment_id": experiment["artifact"]["experiment_id"],
        "experiment_review_id": review["review_id"],
        "analysis_id": analysis["analysis_id"],
        "phase": status["phase"],
        "reviewer_sessions": reviewer_ids,
        "independent_reviews": 2,
        "standalone_core_review": False,
        "task_binding": status.get("task_binding"),
        "structured_model_handoff": spec.get("schema_version") == "task-spec/v4",
        "no_core_file": not (state / "dsp-core.json").exists(),
        "prediction_checks": simulation["prediction_checks"],
        "final_execution_outcome": execution["outcome"],
        "output_samples": len(actual),
        "max_abs_error": max_error,
        "exact_float32_bytes_match": actual_bytes == expected_bytes,
        "input_sha256": hashlib.sha256(input_bytes).hexdigest(),
        "output_sha256": hashlib.sha256(actual_bytes).hexdigest(),
        "real_hardware_execution": False,
    }
    for filename in (
        "task-spec.json", "flowgraph-ir.json", "dsp-review.json",
        "dsp-core.json", "dsp-experiment.json", "dsp-experiment-review.json",
        "dsp-analysis.json",
    ):
        if (state / filename).exists():
            shutil.copy2(state / filename, output / filename)
    delivery = read_object(workflow.experiment_directory(experiment) / "delivery.json")
    for key in ("grc_path", "python_path"):
        source = absolute_path(delivery[key])
        shutil.copy2(source, output / source.name)
    (output / "experiment-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    )
    shutil.copy2(args.events, output / "model-events.jsonl")
    assert report["exact_float32_bytes_match"], report
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
