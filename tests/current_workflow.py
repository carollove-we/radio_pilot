"""Test clients that submit the current design with the real concurrency tokens."""
from gnu_radio_artifacts import read_object
from gnu_radio_flowgraph_ir.current import task_binding


def submit_current(workflow, document, **kwargs):
    pointer = workflow.state_dir / "dsp-experiment.json"
    kwargs.setdefault("expected_epoch", task_binding(workflow.state_dir)["epoch"])
    kwargs.setdefault("expected_experiment_id", read_object(pointer)["artifact"]["experiment_id"] if pointer.exists() else None)
    return workflow.submit(document, **kwargs)
