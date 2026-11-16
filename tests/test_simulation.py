from __future__ import annotations

import copy
import json
import math
import struct
from pathlib import Path


from gnu_radio_compile import GrcCompiler
from gnu_radio_flowgraph_ir import FlowgraphIrRecorder
from gnu_radio_flowgraph_ir.current import write_pointer
from gnu_radio_grc.emitter import GrcEmitter
from gnu_radio_review import (
    DspReviewRecorder,
    ReviewContextBuilder,
    ReviewerClearanceRecorder,
)
from gnu_radio_review.task_spec import TaskSpecStore
from types import SimpleNamespace
from gnu_radio_review.designs import DesignStore
from gnu_radio_flowgraph_ir.current import advance_active_ir

from .test_flowgraph_ir import BLOCK_INDEX, ENVIRONMENT, flowgraph_document
from .test_review import review_document

SIMULATION_SESSION_ID = "test-simulation-session"
SIMULATION_TASK_ID = TaskSpecStore.task_id_for_session(SIMULATION_SESSION_ID)


def _installed_grc() -> bool:
    try:
        from gnuradio import gr
        return gr.version() == ENVIRONMENT["gnuradio_version"]
    except ImportError:
        return False


def _fixture(root: Path, output_path: str | None = None,
             hardware_required: bool = False, *, edit_ir=None,
             generate_grc: bool = True) -> tuple[SimpleNamespace, Path]:
    task_id = SIMULATION_TASK_ID
    conversation = root / task_id
    store = TaskSpecStore()
    store.record(conversation, SIMULATION_SESSION_ID, [{
        "message_id": "msg-simulation-user-1",
        "text": "Read a complex IQ file, calculate magnitude, and write a WAV file.",
    }])
    design = DesignStore(conversation).create("IQ magnitude", [{
        "id": "goal", "text": "Read finite complex IQ and write magnitude WAV at 48000 Hz.",
        "sources": [{"source_kind": "user_message", "source_ref": "msg-simulation-user-1"}],
    }], summary="Finite IQ magnitude conversion.")
    task_id = design["design_id"]
    state = root / task_id
    (state / "flowgraphs").mkdir()
    (state / "reviews").mkdir()
    task_spec = store.load(state)
    source = root / "tone.cf32"
    with source.open("wb") as stream:
        for index in range(9600):
            amplitude = 0.5 + 0.3 * math.cos(2 * math.pi * 1000 * index / 48000)
            stream.write(struct.pack("<ff", amplitude, 0.0))
    index = copy.deepcopy(BLOCK_INDEX)
    index["blocks"][0]["parameters"].append({
        "id": "repeat", "dtype": "enum", "has_default": True,
        "default": "True", "options": ["True", "False"],
    })
    document = flowgraph_document()
    document["hardware_binding"]["required"] = hardware_required
    environment = copy.deepcopy(ENVIRONMENT)
    if hardware_required:
        environment["devices"] = [{
            "device_id": "device-uhd-test", "kind": "sdr", "driver": "uhd",
            "direction_status": "verified", "capabilities": ["rx", "tx"],
        }]
        document["hardware_binding"]["devices"] = [{"device_id": "device-uhd-test"}]
    document["assets"][0]["path"] = str(source)
    document["assets"][1]["path"] = output_path or f"/tmp/{task_id}-tone.wav"
    document["nodes"][0]["parameters"]["repeat"] = {
        "kind": "catalog_symbol", "value": "False",
    }
    if edit_ir:
        edit_ir(document)
    ir = FlowgraphIrRecorder().record(document, index, environment)
    active = advance_active_ir(state, ir["artifact"]["ir_id"], changed=True, previous=None)
    write_pointer(state / "flowgraph-ir.json", ir)
    write_pointer(state / "active-ir.json", active)
    review_draft = review_document(ir["artifact"]["ir_id"])
    review_draft["verdict"] = "plausible"
    context = ReviewContextBuilder().build(ir, index, environment, task_spec, active)
    for field in ("task_spec_id", "active_ir_epoch", "review_state_id"):
        review_draft[field] = context[field]
    review = DspReviewRecorder().record(
        review_draft, ir, index, environment, task_spec, active,
    )
    clearance = ReviewerClearanceRecorder().record(
        ir, review, index, environment, task_spec, active,
    )
    for path, value in (
        (root / "index.json", index),
        (root / "environment.json", environment),
        (state / "flowgraphs" / f"{ir['artifact']['ir_id']}.json", ir),
        (state / "reviews" / f"{review['artifact']['review_id']}.json", review),
        (state / "dsp-review.json", review),
        (state / "reviewer-clearance.json", clearance),
    ):
        path.write_text(json.dumps(value), encoding="utf-8")
    from gnu_radio_review.evidence import EvidenceReader

    from .review_evidence import read_all
    reader = EvidenceReader(state, "original", context, task_spec)
    proof, _ = read_all(reader)
    reader.bind(review["artifact"]["review_id"],
                reader.approve(proof["reviewer_session"], proof["evidence_receipt"]))
    grc = state / "generated" / ir["artifact"]["ir_id"] / f"{task_id}.grc"
    if generate_grc:
        GrcEmitter().emit(ir, task_id, grc)
    fixture = SimpleNamespace(state_dir=state, task_id=task_id, block_index=root / "index.json", environment=root / "environment.json")
    fixture._compiler = lambda: GrcCompiler(state, task_id, fixture.block_index, fixture.environment)
    return fixture, grc
