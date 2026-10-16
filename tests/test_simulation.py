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
from unittest import mock

import yaml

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
from gnu_radio_simulation import SimulationRunner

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


def _network_sandbox_available() -> bool:
    if not shutil.which("bwrap"):
        return False
    result = subprocess.run(
        ["bwrap", "--unshare-net", "--ro-bind", "/", "/", "/usr/bin/true"],
        capture_output=True, timeout=5, check=False,
    )
    return result.returncode == 0


def _fixture(root: Path, output_path: str | None = None,
             hardware_required: bool = False) -> tuple[SimulationRunner, Path]:
    task_id = SIMULATION_TASK_ID
    state = root / task_id
    (state / "flowgraphs").mkdir(parents=True)
    (state / "reviews").mkdir()
    task_spec = TaskSpecStore().record(state, SIMULATION_SESSION_ID, [{
        "message_id": "msg-simulation-user-1",
        "text": "Read a complex IQ file, calculate magnitude, and write a WAV file.",
    }])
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
            "capabilities": ["rx", "tx"],
        }]
        document["hardware_binding"]["devices"] = [{"device_id": "device-uhd-test"}]
    document["assets"][0]["path"] = str(source)
    document["assets"][1]["path"] = output_path or f"/tmp/{task_id}-tone.wav"
    document["nodes"][0]["parameters"]["repeat"] = {
        "kind": "catalog_symbol", "value": "False",
    }
    ir = FlowgraphIrRecorder().record(document, index, environment)
    active = {"schema_version": "active-ir/v1",
              "flowgraph_ir_id": ir["artifact"]["ir_id"], "epoch": 1}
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
    GrcEmitter().emit(ir, task_id, grc)
    return SimulationRunner(state, task_id, root / "index.json", root / "environment.json"), grc


@unittest.skipUnless(_installed_grc(), "requires installed GNU Radio 3.10.9.2 GRC")
class SimulationContractTests(unittest.TestCase):
    def test_separate_compilation_receipt_and_hardware_runtime_boundary(self):
        with tempfile.TemporaryDirectory() as directory:
            runner, _ = _fixture(Path(directory), hardware_required=True)
            compiler = runner._compiler()
            self.assertTrue(compiler._prepare()["compile_id"])

            def fake_command(_command, cwd, _timeout):
                (cwd / "compiled" / f"{runner.task_id.replace('-', '_')}.py").write_text(
                    "print('compiled but never executed')\n", encoding="utf-8"
                )
                return {"exit_code": 0, "timed_out": False, "stdout": "ok\n",
                        "stderr": "", "log_truncated": False}

            with mock.patch.object(GrcCompiler, "_compile_command", return_value=["grcc"]), \
                    mock.patch.object(GrcCompiler, "_command", side_effect=fake_command):
                report = compiler.run()
            self.assertEqual("compiled", report["outcome"])
            self.assertEqual(report["report_id"], compiler.get()["report_id"])
            self.assertEqual(report["report_id"], compiler.run()["report_id"])
            with self.assertRaisesRegex(ValueError, "hardware-bound"):
                runner.run()
            Path(report["python_path"]).write_text("tampered\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "compiled Python was modified"):
                compiler.get()

    def test_compiler_failure_persists_without_python_and_runtime_refuses_it(self):
        with tempfile.TemporaryDirectory() as directory:
            runner, _ = _fixture(Path(directory))
            compiler = runner._compiler()
            result = {"exit_code": 1, "timed_out": False, "stdout": "",
                      "stderr": "GRC diagnostic\n", "log_truncated": False}
            with mock.patch.object(GrcCompiler, "_compile_command", return_value=["grcc"]), \
                    mock.patch.object(GrcCompiler, "_command", return_value=result):
                report = compiler.run()
            self.assertEqual("compile_failed", compiler.get()["outcome"])
            self.assertIsNone(report["python_path"])
            self.assertIn("GRC diagnostic", report["diagnostic_excerpt"])
            self.assertIn("GRC diagnostic", Path(report["stage"]["log"]).read_text())
            with self.assertRaisesRegex(ValueError, "compilation is not successful"):
                runner.run()

    def test_runtime_requires_independent_compilation(self):
        with tempfile.TemporaryDirectory() as directory:
            runner, _ = _fixture(Path(directory))
            with self.assertRaises(FileNotFoundError):
                runner.run()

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
    def test_separate_real_compile_run_measure_and_detect_output_tamper(self):
        with tempfile.TemporaryDirectory() as directory:
            host_output = Path(directory) / "host-output.wav"
            host_output.write_bytes(b"keep this existing file")
            runner, _ = _fixture(Path(directory), str(host_output))
            compilation = runner._compiler().run()
            self.assertEqual("compiled", compilation["outcome"], compilation)
            report = runner.run()
            self.assertEqual("executed", report["outcome"], report)
            self.assertEqual(b"keep this existing file", host_output.read_bytes())
            self.assertEqual(0, report["compile"]["exit_code"])
            self.assertEqual(compilation["report_id"], report["compile_report_id"])
            self.assertEqual(0, report["runtime"]["exit_code"])
            self.assertEqual(48000, report["outputs"][0]["wav"]["sample_rate_hz"])
            self.assertAlmostEqual(1000, report["outputs"][0]["wav"]["dominant_frequency_hz"], delta=5)
            self.assertEqual(report["report_id"], runner.get()["report_id"])
            self.assertEqual(report["report_id"], runner.run()["report_id"])
            Path(report["outputs"][0]["artifact"]).write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError, "output was modified"):
                runner.get()
