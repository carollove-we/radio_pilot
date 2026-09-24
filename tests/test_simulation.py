from __future__ import annotations

import copy
import json
import math
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

from gnu_radio_flowgraph_ir import FlowgraphIrRecorder
from gnu_radio_grc.emitter import GrcEmitter
from gnu_radio_review import DspReviewRecorder, ReviewerClearanceRecorder
from gnu_radio_simulation import SimulationRunner

from .test_flowgraph_ir import BLOCK_INDEX, ENVIRONMENT, flowgraph_document
from .test_review import review_document


def _installed_grc() -> bool:
    try:
        from gnuradio import gr
        return gr.version() == ENVIRONMENT["gnuradio_version"]
    except ImportError:
        return False


def _network_sandbox_available() -> bool:
    if not shutil.which("bwrap"):
        return False
    result = subprocess.run(
        ["bwrap", "--unshare-net", "--ro-bind", "/", "/", "/usr/bin/true"],
        capture_output=True, timeout=5, check=False,
    )
    return result.returncode == 0


def _fixture(root: Path, output_path: str | None = None) -> tuple[SimulationRunner, Path]:
    task_id = "task-aaaaaaaaaaaaaaaa"
    state = root / task_id
    (state / "flowgraphs").mkdir(parents=True)
    (state / "reviews").mkdir()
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
    document["assets"][0]["path"] = str(source)
    document["assets"][1]["path"] = output_path or f"/tmp/{task_id}-tone.wav"
    document["nodes"][0]["parameters"]["repeat"] = {
        "kind": "catalog_symbol", "value": "False",
    }
    ir = FlowgraphIrRecorder().record(document, index, ENVIRONMENT)
    review_draft = review_document(ir["artifact"]["ir_id"])
    review_draft["verdict"] = "plausible"
    review = DspReviewRecorder().record(review_draft, ir, index, ENVIRONMENT)
    clearance = ReviewerClearanceRecorder().record(ir, review, index, ENVIRONMENT)
    for path, value in (
        (root / "index.json", index),
        (root / "environment.json", ENVIRONMENT),
        (state / "flowgraphs" / f"{ir['artifact']['ir_id']}.json", ir),
        (state / "reviews" / f"{review['artifact']['review_id']}.json", review),
        (state / "reviewer-clearance.json", clearance),
    ):
        path.write_text(json.dumps(value), encoding="utf-8")
    grc = state / "generated" / ir["artifact"]["ir_id"] / f"{task_id}.grc"
    GrcEmitter().emit(ir, task_id, grc)
    return SimulationRunner(state, task_id, root / "index.json", root / "environment.json"), grc


@unittest.skipUnless(_installed_grc(), "requires installed GNU Radio 3.10.9.2 GRC")
class SimulationContractTests(unittest.TestCase):
    def test_grc_layout_changes_do_not_change_executable_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            runner, grc = _fixture(Path(directory))
            content = yaml.safe_load(grc.read_text(encoding="utf-8"))
            content["blocks"][0]["states"]["coordinate"] = [100, 200]
            grc.write_text(yaml.safe_dump(content), encoding="utf-8")
            self.assertTrue(runner._prepare()["grc_hash"])

    def test_rejects_semantically_changed_grc(self):
        with tempfile.TemporaryDirectory() as directory:
            runner, grc = _fixture(Path(directory))
            content = yaml.safe_load(grc.read_text(encoding="utf-8"))
            content["blocks"][0]["id"] = "blocks_vector_source_x"
            grc.write_text(yaml.safe_dump(content), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "executable content"):
                runner._prepare()

    def test_rejects_output_outside_private_tmp(self):
        with tempfile.TemporaryDirectory() as directory:
            runner, _ = _fixture(Path(directory), "/var/tmp/gra-simulation-forbidden.wav")
            with self.assertRaisesRegex(ValueError, "under /tmp"):
                runner._prepare()


@unittest.skipUnless(
    _installed_grc() and _network_sandbox_available(),
    "requires GNU Radio, grcc, and network-capable bubblewrap isolation",
)
class SimulationIntegrationTests(unittest.TestCase):
    def test_real_compile_run_measure_and_detect_output_tamper(self):
        with tempfile.TemporaryDirectory() as directory:
            host_output = Path(directory) / "host-output.wav"
            host_output.write_bytes(b"keep this existing file")
            runner, _ = _fixture(Path(directory), str(host_output))
            report = runner.run()
            self.assertEqual("executed", report["outcome"], report)
            self.assertEqual(b"keep this existing file", host_output.read_bytes())
            self.assertEqual(0, report["compile"]["exit_code"])
            self.assertEqual(0, report["runtime"]["exit_code"])
            self.assertEqual(48000, report["outputs"][0]["wav"]["sample_rate_hz"])
            self.assertAlmostEqual(1000, report["outputs"][0]["wav"]["dominant_frequency_hz"], delta=5)
            self.assertEqual(report["report_id"], runner.get()["report_id"])
            self.assertEqual(report["report_id"], runner.run()["report_id"])
            Path(report["outputs"][0]["artifact"]).write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError, "output was modified"):
                runner.get()
