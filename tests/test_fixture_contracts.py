"""Encoding choices must account for file readers as well as stream types."""

import copy
import io
import tempfile
import unittest
import wave
from pathlib import Path

from gnu_radio_dsp_experiment.fixture_engine import generate, infer
from gnu_radio_dsp_experiment.fixtures import (
    FixtureError,
    contracts,
    validate,
    verify_file,
)
from gnu_radio_flowgraph_ir.file_formats import encodings

from .fixture_specs import tone_fixture
from .test_complete_experiment import complete_fixture
from .test_execution_failures import approve
from .test_simulation import _installed_grc


def graph(block="blocks_wavfile_source", format_name=None):
    asset = {"id": "audio", "direction": "input", "path": "fixture://audio"}
    if format_name:
        asset["format"] = format_name
    return {
        "assets": [asset],
        "variables": [],
        "nodes": [
            {
                "id": "source",
                "block_id": block,
                "parameters": {"file": {"kind": "asset_ref", "asset_id": "audio"}},
            }
        ],
    }


def fixture(**changes):
    return tone_fixture("audio", count=changes.get("count",4800),
        frequency=changes.get("frequency",1000), amplitude=changes.get("amplitude",.5),
        rate=changes.get("rate",48000), format=changes.get("format","wav_pcm16"),
        real=changes.get("real",True), offset=changes.get("offset",0))

def data(spec):
    with tempfile.TemporaryDirectory() as directory:
        receipt=generate(spec,Path(directory))
        return (Path(directory)/receipt["signal"]["path"]).read_bytes()


PORTS = {"source": {"outputs": [{"dtype": "float"}]}}


class FixtureContractTests(unittest.TestCase):
    def test_float_stream_readers_require_different_file_encodings(self):
        wav = contracts(graph(), PORTS)[0]
        raw = contracts(graph("blocks_file_source"), PORTS)[0]
        self.assertEqual(["wav_pcm16"], wav["allowed_encodings"])
        self.assertEqual(["f32_le"], raw["allowed_encodings"])
        self.assertNotIn("burst_example", wav)
        self.assertEqual("wav_pcm16", wav["default_encoding"])

    def test_flexible_reader_keeps_multiple_choices_until_another_reader_constrains_it(
        self,
    ):
        value = graph("epy_block", ["f32_le", "wav_pcm16"])
        contract = contracts(value, PORTS)[0]
        self.assertEqual(["f32_le", "wav_pcm16"], contract["allowed_encodings"])
        self.assertNotIn("default_encoding", contract)
        validate([fixture(format="f32_le")], value, PORTS)
        validate([fixture(format="wav_pcm16")], value, PORTS)
        value["nodes"].append(
            {
                "id": "raw",
                "block_id": "blocks_file_source",
                "parameters": {"file": {"kind": "asset_ref", "asset_id": "audio"}},
            }
        )
        ports = {**PORTS, "raw": {"outputs": [{"dtype": "float"}]}}
        self.assertEqual(["f32_le"], contracts(value, ports)[0]["allowed_encodings"])

    def test_all_readers_of_one_asset_must_agree(self):
        value = graph("blocks_file_source", "wav_pcm16")
        value["nodes"].append(
            {
                "id": "writer",
                "block_id": "epy_block",
                "parameters": {
                    "input_path": {"kind": "asset_ref", "asset_id": "audio"}
                },
            }
        )
        contract = contracts(value, PORTS)[0]
        self.assertEqual("format_conflict", contract["status"])
        self.assertEqual([], contract["allowed_encodings"])
        with self.assertRaises(FixtureError) as rejected:
            validate([fixture()], value, PORTS)
        self.assertEqual(
            2, len(rejected.exception.details["input_contract"]["readers"])
        )

    def test_legacy_format_labels_normalize_without_rewriting_the_asset(self):
        value = graph(format_name="wav, pcm_s16le, 48000 Hz, mono")
        original = copy.deepcopy(value)
        contract = contracts(value, PORTS)[0]
        self.assertEqual({"wav_pcm16"}, encodings("wav_pcm16"))
        self.assertEqual(48000, contract["sample_rate_hz"])
        self.assertEqual(1, contract["channels"])
        self.assertEqual(original, value)
        validate([fixture()], value, PORTS)

    def test_unsupported_and_unspecified_epb_encodings_are_explained(self):
        for format_name, status in (
            ("csv", "unsupported_encoding"),
            ("wav, pcm_s24le", "unsupported_encoding"),
            (None, "encoding_unspecified"),
        ):
            with self.subTest(format=format_name):
                value = graph("epy_block", format_name)
                contract = contracts(value, {})[0]
                self.assertEqual(status, contract["status"])
                self.assertEqual([], contract["allowed_encodings"])
                with self.assertRaises(FixtureError):
                    validate([fixture()], value, {})

    def test_declared_rate_channels_and_waveform_are_enforced(self):
        value = graph(format_name="wav_pcm16")
        value["assets"][0]["metadata"] = {"sample_rate_hz": 48000, "channels": 1}
        for changes in (
            {"rate": 44100},
            {"format": "f32_le"},
            {"real":False},
            {"offset":[0,.5]},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                validate([fixture(**changes)], value, PORTS)
        value["assets"][0]["metadata"]["channels"] = 2
        self.assertEqual("format_conflict", contracts(value, PORTS)[0]["status"])

    def test_pcm16_wav_is_deterministic_and_has_the_declared_header_and_samples(self):
        spec = fixture(count=4, frequency=12000, amplitude=1)
        payload = data(spec)
        self.assertEqual(payload, data(spec))
        with wave.open(io.BytesIO(payload), "rb") as stream:
            self.assertEqual(
                (48000, 1, 2, 4),
                (
                    stream.getframerate(),
                    stream.getnchannels(),
                    stream.getsampwidth(),
                    stream.getnframes(),
                ),
            )
            self.assertEqual(b"\xff\x7f\x00\x00\x00\x80\x00\x00", stream.readframes(4))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.wav"
            path.write_bytes(payload)
            verify_file(path, spec)
            path.write_bytes(payload[:-2])
            with self.assertRaises(ValueError):
                verify_file(path, spec)
        with self.assertRaisesRegex(ValueError, "integer"):
            infer(fixture(rate=48000.5))


@unittest.skipUnless(_installed_grc(), "requires installed GNU Radio")
class FixtureSubmissionTests(unittest.TestCase):
    def test_incompatible_submission_preserves_the_current_experiment_and_lists_readers(
        self,
    ):
        with tempfile.TemporaryDirectory() as temporary:
            workflow, document = complete_fixture(Path(temporary))
            document["simulation_flowgraph"]["assets"][0]["format"] = ["cf32_le"]
            receipt = workflow.submit(document, expected_epoch=2)
            pointer = workflow.state_dir / "dsp-experiment.json"
            previous = pointer.read_bytes()
            changed = copy.deepcopy(document)
            changed["simulation_plan"]["cases"][0]["fixtures"][0] = tone_fixture(format="wav_pcm16",real=True)
            with self.assertRaises(FixtureError) as rejected:
                workflow.submit(
                    changed,
                    expected_epoch=2,
                    expected_experiment_id=receipt["experiment_id"],
                )
            self.assertEqual(
                ["cf32_le"],
                rejected.exception.details["input_contract"]["allowed_encodings"],
            )
            self.assertEqual("tone", rejected.exception.details["case_id"])
            self.assertEqual(previous, pointer.read_bytes())
            self.assertEqual(
                ["cf32_le"],
                workflow.design_context()["fixture_contract"]["inputs"][0][
                    "allowed_encodings"
                ],
            )

    def test_pcm16_wav_fixture_runs_through_an_inherited_header_reading_epb(self):
        source = """import wave
import numpy as np
from gnuradio import gr

class blk(gr.sync_block):
    def __init__(self, file=""):
        gr.sync_block.__init__(self, name="wav_to_complex", in_sig=None, out_sig=[np.complex64])
        self.file = file

    def start(self):
        with wave.open(self.file, "rb") as stream:
            self.values = np.frombuffer(stream.readframes(stream.getnframes()), dtype="<i2").astype(np.float32) / 32768
        self.offset = 0
        return True

    def work(self, input_items, output_items):
        count = min(len(output_items[0]), len(self.values) - self.offset)
        if count == 0:
            return -1
        output_items[0][:count] = self.values[self.offset:self.offset + count]
        self.offset += count
        return count
"""

        def edit_ir(document):
            asset = document["assets"][0]
            asset.update(
                format="wav_pcm16", metadata={"sample_rate_hz": 48000, "channels": 1}
            )
            Path(asset["path"]).write_bytes(
                data(fixture(count=128, frequency=0, amplitude=0.25))
            )
            node = document["nodes"][0]
            node.update(
                block_id="epy_block",
                parameters={"file": {"kind": "asset_ref", "asset_id": asset["id"]}},
                embedded_python={
                    "source": source,
                    "inputs": [],
                    "outputs": [
                        {"id": "0", "domain": "stream", "dtype": "complex", "vlen": 1}
                    ],
                },
            )

        with tempfile.TemporaryDirectory() as temporary:
            workflow, document = complete_fixture(Path(temporary), edit_ir=edit_ir)
            node = document["simulation_flowgraph"]["nodes"][0]
            node.pop("embedded_python")
            node.update(parameters={}, original_epb=node["id"])
            document["simulation_plan"]["cases"][0]["fixtures"][0] = tone_fixture(format="wav_pcm16",real=True,frequency=0)
            receipt = workflow.submit(document, expected_epoch=2)
            approve(workflow, document, receipt)
            result = workflow.execute()
            self.assertEqual("awaiting_analysis", result["route"])
            self.assertEqual(
                {"passed": 2, "total": 2}, result["simulation"]["predictions"]
            )
            generated = Path(workflow.run_get()["inputs"][0]["path"])
            self.assertEqual(".wav", generated.suffix)
            self.assertIn("tone", generated.parts)
