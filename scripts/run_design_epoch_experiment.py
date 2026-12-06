"""Persist a real GNU Radio software run plus deterministic epoch acceptance checks.

Host identities, conversation and review opinions are fixtures, not model judgment.
Use the separate real-model experiment to assess model-authored handoffs/reviews.
"""
import argparse
import copy
import json
import shutil
import sys
import wave
from pathlib import Path

import numpy as np

from gnu_radio_execution import FinalFlowgraphExecutor
from gnu_radio_flowgraph_ir.current import task_binding
from gnu_radio_flowgraph_ir.paths import absolute_path
from gnu_radio_review.designs import DesignStore
from gnu_radio_review.task_spec import TaskSpecStore
from gnu_radio_web.repository import Repository
from gnu_radio_web.settings import Settings
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests.review_evidence import evidence_args
from tests.test_complete_experiment import complete_fixture


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    settings = Settings(output / "site")
    settings.runs.mkdir(parents=True)
    workflow, document = complete_fixture(settings.runs)
    spec = TaskSpecStore().load(workflow.state_dir)
    submitted = workflow.submit(document, expected_epoch=2)
    review = workflow.review({
        "schema_version": "dsp-experiment-review/v1", "flowgraph_ir_id": document["flowgraph_ir_id"],
        "experiment_id": submitted["experiment_id"], "verdict": "approved",
        "summary": "Fixture review: complete magnitude graph and typed analytic predictions checked.", "findings": [],
    }, **evidence_args(workflow, "experiment"))
    result = workflow.execute()
    assert result["simulation"]["outcome"] == "passed", result
    simulation = workflow.run_get()
    workflow.report({"schema_version": "dsp-analysis/v1", "route": "release", "stage": "delivery",
        "summary": "Software experiment and original compilation passed.", "evidence": [simulation["report_id"]],
        "self_check": ["Measured samples, magnitude and output length."],
        "remaining_uncertainty": ["Review opinions are fixtures; no hardware behavior established."]})
    conversation = settings.runs / spec["conversation_id"]
    transcript = TaskSpecStore().conversation(conversation)
    session = spec["source_session_id"] + "-independent"
    other = settings.runs / TaskSpecStore.task_id_for_session(session)
    TaskSpecStore().record(other, session, transcript["messages"], capture_only=True)
    store = DesignStore(other)
    second = store.create("Independent design B", spec["requirements"],
                          summary="Second design in a separate conversation.")
    second_state = store.state(second["design_id"])
    a = second["task_spec"]
    requirements = copy.deepcopy(a["requirements"])
    requirements[0]["text"] += " Apply the revised constraint."
    b = store.requirements(second_state.name, a["task_spec_id"], requirements,
                           summary="Revised B", expected_epoch=1)
    restored = store.requirements(second_state.name, b["task_spec_id"], a["requirements"],
                                  summary=a["summary"], expected_epoch=2)
    try:
        store.requirements(second_state.name, restored["task_spec_id"], requirements,
                           summary="Delayed stale update", expected_epoch=1)
    except ValueError as error:
        stale = str(error)
    else:
        raise AssertionError("Old epoch accepted after requirements ABA")
    assert task_binding(workflow.state_dir)["epoch"] == 2
    executor = FinalFlowgraphExecutor(workflow.state_dir, workflow.task_id, workflow.block_index,
        workflow.environment, expected_epoch=2, expected_ir_id=document["flowgraph_ir_id"],
        expected_experiment_id=submitted["experiment_id"], expected_review_id=review["review_id"])
    final = executor.run()
    assert final["outcome"] == "executed", final
    original = workflow.original()[0]
    target = next(a for a in original["assets"] if a["direction"] == "output")
    with wave.open(str(absolute_path(target["path"])), "rb") as source:
        count = source.getnframes()
        actual = np.frombuffer(source.readframes(count), dtype="<i2").astype(float) / 32768
    expected = 0.5 + 0.3 * np.cos(2 * np.pi * 1000 * np.arange(len(actual)) / 48000)
    error = float(np.max(np.abs(actual - expected)))
    assert count == 9600 and error < 2 / 32768, (count, error)
    for target, source in ((settings.index, workflow.block_index), (settings.environment, workflow.environment)):
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    Repository(settings.database).register(spec["conversation_id"], spec["source_session_id"], "Epoch experiment")
    assert not (workflow.state_dir / "dsp-core.json").exists()
    assert not (workflow.state_dir / "task-specs").exists()
    report = {"software_execution_real": True, "model_judgment": False,
        "task_id": workflow.task_id, "other_task_id": second_state.name,
        "task_binding": task_binding(workflow.state_dir), "other_task_binding": task_binding(second_state),
        "stale_write_rejected": stale, "original_design_execution": final["outcome"],
        "prediction_checks": simulation["prediction_checks"], "original_output_samples": count,
        "max_sample_error": error, "no_core_file": True, "only_latest_handoff": True,
        "site_root": str(settings.root), "hardware_used": False}
    (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
