"""Reproduce a complete software DSP integration experiment without hardware.

Trusted inputs/reviewer sessions are deterministic test fixtures. GNU Radio,
compilation, generated input, measurements and delivery are real. This is not
an acceptance test of a real model's intent handling or independent judgment.
"""

import argparse
import json
import math
import shutil
import wave
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from gnu_radio_artifacts import read_object
from gnu_radio_artifacts.storage import write_pointer
from gnu_radio_dsp_experiment import DspExperimentWorkflow
from gnu_radio_execution import FinalFlowgraphExecutor
from gnu_radio_flowgraph_ir.paths import absolute_path
from gnu_radio_review.planner_stage import stage_context
from gnu_radio_review.task_spec import TaskSpecStore
from gnu_radio_web.activity import ActivityEvidence
from gnu_radio_web.artifacts import Artifacts
from types import SimpleNamespace

from tests.test_dsp_experiment import _document, _review
from tests.review_evidence import read_all
from tests.test_simulation import _fixture


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("outputs")
        / (
            "workflow-refactor-"
            + datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d-%H%M%S")
        ),
    )
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    runner, grc = _fixture(
        output / "artifacts", output_path=str(output / "original-envelope.wav")
    )
    grc.unlink()  # Original graph is compiled only after the experiment passes.
    workflow = DspExperimentWorkflow(
        runner.state_dir, runner.task_id, runner.block_index, runner.environment
    )
    original = workflow.original()[0]
    original_review = read_object(
        workflow.state_dir / "reviews" / f"{workflow.original()[1]['review_id']}.json"
    )
    write_pointer(workflow.state_dir / "dsp-review.json", original_review)
    workflow.core_submit(
        {
            "schema_version": "dsp-core-selection/v1",
            "flowgraph_ir_id": original["artifact"]["ir_id"],
            "core_node_ids": ["envelope"],
        }
    )
    document = _document(workflow)
    document.update(schema_version="dsp-experiment/v2", core_review_id=None)
    predictions = document["simulation_plan"]["predictions"]
    for metric, expected, tolerance in (
        ("frames", 4800, 0),
        ("peak_amplitude", 0.8, 2 / 32768),
        ("rms_amplitude", math.sqrt(0.5**2 + 0.3**2 / 2), 2 / 32768),
    ):
        predictions.append(
            {
                "asset_id": "test_output",
                "metric": metric,
                "value_type": "integer" if metric == "frames" else "number",
                "expected": expected,
                "abs_tolerance": tolerance,
                "derivation": "Positive 0.5 + 0.3*cos(2*pi*1000*n/48000), 4800 samples, magnitude preserves the envelope; PCM16 quantization is bounded.",
            }
        )
    submitted = workflow.submit(document)
    review_reader = workflow.evidence_reader("experiment")
    proof, _ = read_all(review_reader, session="fixture-experiment-reviewer")
    reviewed = workflow.review(_review(document, submitted["experiment_id"]), **proof)
    assert not (workflow.state_dir / "dsp-core-review.json").exists()
    execution = workflow.execute()
    if execution["route"] != "awaiting_analysis":
        raise RuntimeError(json.dumps(execution, ensure_ascii=False))
    simulation = workflow.run_get()
    # Independently compare every output sample, outside the measurement program.
    capture = absolute_path(simulation["outputs"][0]["artifact"])
    with wave.open(str(capture), "rb") as stream:
        samples = (
            np.frombuffer(stream.readframes(stream.getnframes()), dtype="<i2").astype(
                float
            )
            / 32768
        )
    expected = 0.5 + 0.3 * np.cos(2 * np.pi * 1000 * np.arange(len(samples)) / 48000)
    error = float(np.max(np.abs(samples - expected)))
    assert len(samples) == 4800 and error < 2 / 32768
    release = workflow.report(
        {
            "schema_version": "dsp-analysis/v1",
            "route": "release",
            "stage": "delivery",
            "summary": "Real software execution passed four frozen predictions and independent sample comparison.",
            "evidence": [simulation["report_id"], f"Independent sample error {error}"],
            "self_check": [
                "Input is a positive real envelope; magnitude equals the analytic waveform; PCM16 error bounded."
            ],
            "remaining_uncertainty": [
                "Deterministic reviewer fixtures do not validate model semantic reasoning.",
                "No hardware, GUI or audio playback was exercised.",
            ],
        }
    )
    workflow.analysis_get()
    executor = FinalFlowgraphExecutor(
        workflow.state_dir,
        workflow.task_id,
        workflow.block_index,
        workflow.environment,
        expected_ir_id=original["artifact"]["ir_id"],
        expected_experiment_id=submitted["experiment_id"],
        expected_review_id=reviewed["review_id"],
    )
    final_execution = executor.run()
    assert final_execution["outcome"] == "executed", final_execution
    with wave.open(str(output / "original-envelope.wav"), "rb") as stream:
        original_samples = (
            np.frombuffer(stream.readframes(stream.getnframes()), dtype="<i2").astype(
                float
            )
            / 32768
        )
    original_expected = 0.5 + 0.3 * np.cos(
        2 * np.pi * 1000 * np.arange(len(original_samples)) / 48000
    )
    original_error = float(np.max(np.abs(original_samples - original_expected)))
    assert len(original_samples) == 9600 and original_error < 2 / 32768
    before = (workflow.state_dir / "task-spec.json").read_bytes()
    approvals = {
        name: (workflow.state_dir / name).read_bytes()
        for name in ("dsp-review.json", "dsp-experiment-review.json")
    }
    store = TaskSpecStore()
    spec = store.load(workflow.state_dir)
    store.record(
        workflow.state_dir,
        spec["source_session_id"],
        [
            *store.conversation(workflow.state_dir)["messages"],
            {
                "message_id": "experiment-status-query",
                "text": "为什么失败？只解释已有结果，不要重试或修改需求。",
            },
        ],
    )
    assert before == (workflow.state_dir / "task-spec.json").read_bytes()
    assert all(
        data == (workflow.state_dir / name).read_bytes()
        for name, data in approvals.items()
    )
    activity = ActivityEvidence(
        Artifacts(SimpleNamespace(runs=workflow.state_dir.parent))
    )
    records = activity.collect(workflow.task_id)
    assert len(records) == len(set(k for k, t in records))
    assert "artifact:" + simulation["report_id"] in dict(records)
    final = stage_context(workflow.state_dir)
    assert final["phase"] == "release"
    delivery = execution["delivery"]
    files = {}
    for key in ("grc_path", "python_path"):
        source = absolute_path(delivery[key])
        target = output / source.name
        shutil.copy2(source, target)
        files[key] = str(target)
    shutil.copy2(capture, output / "captured-envelope.wav")
    report = {
        "experiment": "48 kHz / 1 kHz deterministic complex-IQ magnitude to PCM16 WAV",
        "real_model_e2e": False,
        "review_mode": "deterministic independent-session fixtures",
        "real_gnu_radio_execution": True,
        "final_original_execution": final_execution,
        "original_output_samples": len(original_samples),
        "original_max_sample_error": original_error,
        "real_hardware_execution": False,
        "task_id": workflow.task_id,
        "task_spec_id": spec["task_spec_id"],
        "experiment_id": submitted["experiment_id"],
        "experiment_review_id": reviewed["review_id"],
        "analysis_id": release["analysis_id"],
        "phase": final["phase"],
        "independent_reviews": 2,
        "reviewer_sessions": [
            "test-independent-reviewer",
            "fixture-experiment-reviewer",
        ],
        "prediction_checks": simulation["prediction_checks"],
        "output_samples": len(samples),
        "independent_max_sample_error": error,
        "sample_error_limit": 2 / 32768,
        "activity_records": len(records),
        "activity_report_deduplicated": True,
        "ordinary_chat_preserved_task_spec_and_approvals": True,
        "artifacts": str(workflow.state_dir),
        "delivery": delivery,
        "files": files,
        "remaining_uncertainty": read_object(workflow.state_dir / "dsp-analysis.json")[
            "document"
        ]["remaining_uncertainty"],
    }
    write_pointer(output / "experiment-report.json", report)
    print(
        json.dumps(
            {
                "output": str(output),
                "phase": final["phase"],
                "prediction_count": len(simulation["prediction_checks"]),
                "max_sample_error": error,
                "real_model_e2e": False,
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
