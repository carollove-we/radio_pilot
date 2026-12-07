"""Independent checks of fixture semantics and the full public E06 protocol."""

import copy
import hashlib
import json
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

import numpy as np

from gnu_radio_dsp_experiment.fixture_engine import (
    FixtureSpecError,
    fingerprint,
    generate,
    infer,
)
from gnu_radio_dsp_experiment.fixture_store import materialize, verify
from gnu_radio_dsp_experiment.measurements import measure_program

from .fixture_specs import tone_fixture


def node(identity, op, **args):
    return {"id": identity, "op": op, "args": args}


def spec(nodes, output=None, **extra):
    return {
        "asset_id": "iq",
        "sample_format": "cf32_le",
        "sample_rate_hz": 48000,
        "nodes": nodes,
        "output": output or nodes[-1]["id"],
        **extra,
    }


class FixtureEngineTests(unittest.TestCase):
    def samples(self, declaration):
        with tempfile.TemporaryDirectory() as temporary:
            result = generate(declaration, Path(temporary))
            return np.fromfile(Path(temporary) / result["signal"]["path"], dtype="<c8")

    def test_static_validation_never_synthesizes_or_reads_an_input_file(self):
        declaration = tone_fixture()
        with (
            patch("numpy.exp", side_effect=AssertionError("synthesized")),
            patch("builtins.open", side_effect=AssertionError("read input")),
        ):
            self.assertEqual(128, infer(declaration)["sample_count"])
        for op, args in [
            ("python", {"source": "pass"}),
            ("read_file", {"path": "secret.cf32"}),
        ]:
            with self.subTest(op=op), self.assertRaises(FixtureSpecError) as rejected:
                infer(spec([node("bad", op, **args)]))
            self.assertEqual(
                "FIXTURE_OP_UNSUPPORTED", rejected.exception.details["code"]
            )

    def test_types_forward_references_cycles_unknown_fields_and_budgets(self):
        cases = [
            spec([node("x", "gain", input="x", value=1)]),
            spec([node("x", "bytes", hex="01")]),
            spec([node("x", "tone", count=10, frequency_hz=24000)]),
            spec([node("x", "constant", count=True)]),
            spec([node("x", "constant", count=10, filename="secret")]),
            spec([node("x", "constant", count=100_000_000)]),
            spec(
                [
                    node("x", "constant", count=10),
                    node("y", "constant", count=11),
                    node("z", "add", inputs=["x", "y"]),
                ]
            ),
        ]
        for declaration in cases:
            with self.subTest(declaration=declaration), self.assertRaises(ValueError):
                infer(declaration)
        with self.assertRaisesRegex(ValueError, "legacy"):
            infer({"asset_id": "iq", "waveform": "complex_exponential"})

    def test_signed_tone_and_explicit_gain_and_frequency_shift(self):
        declaration = spec(
            [
                node("x", "tone", count=4800, frequency_hz=-1000),
                node("y", "gain", input="x", value=[0, 2]),
                node("z", "frequency_shift", input="y", frequency_hz=3000),
            ]
        )
        x = self.samples(declaration)
        np.testing.assert_allclose(
            x, 2j * np.exp(2j * np.pi * 2000 * np.arange(4800) / 48000), atol=2e-7
        )

    def test_pad_repeat_slice_and_rate_inference(self):
        declaration = spec(
            [
                node("x", "values", values=[1, 2], rate_hz=12000),
                node("p", "pad", input="x", before=1, after=1, block_size=1),
                node("r", "repeat", input="p", times=2),
                node("s", "slice", input="r", start=1, count=6),
                node("u", "upsample", input="s", factor=4),
            ]
        )
        expected = np.zeros(24, dtype=complex)
        expected[::4] = [1, 0, 0, 2, 0, 0]
        np.testing.assert_array_equal(self.samples(declaration), expected)
        self.assertEqual(48000, infer(declaration)["nodes"]["u"]["rate_hz"])

    def test_fir_modes_have_explicit_length_and_alignment(self):
        nodes = [
            node("x", "values", values=[1, 2, 3], rate_hz=48000),
            node("t", "values", values=[1, 2, 1]),
        ]
        for mode, expected in [
            ("full", [1, 4, 8, 8, 3]),
            ("same", [4, 8, 8]),
            ("valid", [8]),
        ]:
            with self.subTest(mode=mode):
                declaration = spec(
                    nodes + [node("y", "fir", input="x", taps="t", mode=mode)]
                )
                np.testing.assert_array_equal(self.samples(declaration), expected)

    def test_fractional_delay_phase_and_zero_extension(self):
        cases = (
            ([0, 1, 0], 0.5, "full", [0, 0.5, 0.5, 0]),
            ([1, 2], 0.5, "full", [0.5, 1.5, 1]),
            ([1, 2], 0.5, "same", [0.5, 1.5]),
            (
                [[1, -2], [2, 3]],
                1.25,
                "full",
                [0, 0.75 - 1.5j, 1.75 + 1.75j, 0.5 + 0.75j],
            ),
            ([1, 2], 0, "same", [1, 2]),
            ([1, 2], 2, "full", [0, 0, 1, 2]),
            ([1, 2], 3.25, "same", [0, 0]),
        )
        for values, delay, mode, expected in cases:
            with self.subTest(values=values, delay=delay, mode=mode):
                declaration = spec(
                    [
                        node("x", "values", values=values, rate_hz=48000),
                        node("y", "delay", input="x", samples=delay, mode=mode),
                    ]
                )
                self.assertEqual(len(expected), infer(declaration)["sample_count"])
                np.testing.assert_array_equal(self.samples(declaration), expected)

    def test_random_streams_are_seeded_and_independent_of_node_order(self):
        a = spec([node("noise", "noise", count=100_000, std=0.2)], seed=42)
        b = copy.deepcopy(a)
        b["nodes"].insert(0, node("unused", "random_bytes", count=10))
        x = self.samples(a)
        np.testing.assert_array_equal(x, self.samples(a))
        np.testing.assert_array_equal(x, self.samples(b))
        b["seed"] = 43
        self.assertFalse(np.array_equal(x, self.samples(b)))
        self.assertAlmostEqual(0.2, float(x.real.std()), delta=0.002)
        self.assertAlmostEqual(0.2, float(x.imag.std()), delta=0.002)
        self.assertAlmostEqual(0.08, float(np.mean(abs(x) ** 2)), delta=0.002)

    def test_frames_are_big_endian_and_crc_covers_only_header_and_payload(self):
        declaration = spec(
            [
                node("p", "bytes", hex="313233343536373839"),
                node(
                    "f",
                    "frames",
                    input="p",
                    payload_bytes=9,
                    preamble_hex="aabb",
                    seq_start=258,
                ),
                node("b", "bits", input="f"),
                node(
                    "s",
                    "map_symbols",
                    input="b",
                    points=[[1, 0], [-1, 0]],
                    symbol_rate_hz=48000,
                ),
            ],
            references=["f"],
        )
        with tempfile.TemporaryDirectory() as temporary:
            receipt = generate(declaration, Path(temporary))
            raw = (Path(temporary) / receipt["references"]["f"]["path"]).read_bytes()
            self.assertEqual(b"\xaa\xbb\x01\x02\x00\x09" + b"123456789", raw[:-4])
            self.assertEqual(
                zlib.crc32(raw[2:-4]) & 0xFFFFFFFF, int.from_bytes(raw[-4:], "big")
            )
            self.assertEqual(0xCBF43926, zlib.crc32(b"123456789"))

    def test_receipt_reuse_tampering_and_engine_change(self):
        declaration = tone_fixture()
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            first = materialize(folder, declaration)
            with patch(
                "gnu_radio_dsp_experiment.fixture_store.run_worker",
                side_effect=AssertionError("regenerated"),
            ):
                self.assertEqual(first, materialize(folder, declaration))
            with (
                patch(
                    "gnu_radio_dsp_experiment.fixture_store.fingerprint",
                    return_value={**fingerprint(), "version": "changed"},
                ),
                self.assertRaisesRegex(ValueError, "engine"),
            ):
                verify(folder, declaration)
            path = folder / first["signal"]["path"]
            data = bytearray(path.read_bytes())
            data[-1] ^= 1
            path.write_bytes(data)
            with self.assertRaisesRegex(ValueError, "modified"):
                verify(folder, declaration)

    def test_worker_failure_retains_diagnostics_and_no_success_receipt(self):
        declaration = tone_fixture()
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            result = {
                "stdout": "",
                "stderr": "fixture worker broke",
                "exit_code": 2,
                "timed_out": False,
            }
            with (
                patch(
                    "gnu_radio_dsp_experiment.fixture_store.run_worker",
                    return_value=result,
                ),
                self.assertRaisesRegex(ValueError, "worker broke"),
            ):
                materialize(folder, declaration)
            self.assertIn("worker broke", (folder / "stderr.log").read_text())
            self.assertFalse((folder / "manifest.json").exists())

    def test_measurement_cannot_read_unmounted_formal_input(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "formal-input.cf32").write_bytes(b"private")
            (root / "capture.bin").write_bytes(b"observed")
            program = {
                "language": "python",
                "source": "import os\ndef measure(captures):\n return {'out': {'private_visible':os.path.exists("
                + repr(str(root / "formal-input.cf32"))
                + ")}}\n",
                "outputs": [
                    {
                        "asset_id": "out",
                        "metrics": [
                            {"name": "private_visible", "value_type": "boolean"}
                        ],
                    }
                ],
            }
            metrics, evidence = measure_program(
                {"measurement_program": program},
                [{"asset_id": "out", "path": "capture.bin"}],
                root,
            )
            self.assertEqual("passed", evidence["status"], evidence.get("error"))
            self.assertFalse(metrics["out"]["private_visible"])

    def test_rrc_matches_analytic_coefficients_including_singular_limits(self):
        for alpha in (0.0, 0.35, 0.5, 1.0):
            declaration = spec(
                [
                    node("t", "rrc", sps=4, alpha=alpha, num_taps=17, gain=1),
                    node("impulse", "constant", count=1, value=1),
                    node("wave", "fir", input="impulse", taps="t", mode="full"),
                ]
            )
            expected = []
            for t in (np.arange(17) - 8) / 4:
                if alpha == 0:
                    value = np.sinc(t)
                elif t == 0:
                    value = 1 + alpha * (4 / np.pi - 1)
                elif abs(abs(t) - 1 / (4 * alpha)) < 1e-12:
                    value = (
                        alpha
                        / np.sqrt(2)
                        * (
                            (1 + 2 / np.pi) * np.sin(np.pi / (4 * alpha))
                            + (1 - 2 / np.pi) * np.cos(np.pi / (4 * alpha))
                        )
                    )
                else:
                    value = (
                        np.sin(np.pi * (1 - alpha) * t)
                        + 4 * alpha * t * np.cos(np.pi * (1 + alpha) * t)
                    ) / (np.pi * t * (1 - (4 * alpha * t) ** 2))
                expected.append(value)
            expected = np.array(expected)
            expected /= expected.sum()
            with self.subTest(alpha=alpha):
                actual = self.samples(declaration)
                np.testing.assert_allclose(actual, expected, atol=3e-8)
                np.testing.assert_allclose(actual, actual[::-1], atol=1e-9)
                self.assertAlmostEqual(1, float(actual.real.sum()), places=6)


class E06FixtureTests(unittest.TestCase):
    def test_full_independent_bpsk_fixture_has_training_200_frames_and_zero_ber(self):
        from gnuradio.filter import firdes

        declaration = json.loads(
            (Path(__file__).parent / "fixtures/e06-bpsk.fixture.json").read_text()
        )
        static = infer(declaration)
        self.assertEqual(3_572_800, static["sample_count"])
        self.assertEqual(28_582_400, static["output_bytes"])
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            receipt = materialize(folder, declaration)
            x = np.fromfile(folder / receipt["signal"]["path"], dtype="<c8")
            self.assertAlmostEqual(0.4, float(abs(x).max()), places=6)
            self.assertTrue(np.all(x[:499_950] == 0))
            self.assertTrue(np.all(x[3_072_050:] == 0))
            payload = (folder / receipt["references"]["payload"]["path"]).read_bytes()
            frame_bytes = (
                folder / receipt["references"]["frames"]["path"]
            ).read_bytes()
            training_bits = np.fromfile(
                folder / receipt["references"]["training_bits"]["path"], dtype=np.uint8
            )
            self.assertEqual(
                "2f06cbd77e868b590677ecd9d6b44146786b400924c4e04465516450c3c93a3b",
                hashlib.sha256(np.packbits(training_bits).tobytes()).hexdigest(),
            )
            np.testing.assert_array_equal(
                1 - 2 * training_bits[:8].astype(int), [-1, 1, 1, 1, 1, 1, 1, -1]
            )
            for i in range(200):
                frame = frame_bytes[i * 144 : (i + 1) * 144]
                self.assertEqual(bytes.fromhex("1acffc1d1acffc1d"), frame[:8])
                self.assertEqual(i, int.from_bytes(frame[8:10], "big"))
                self.assertEqual(128, int.from_bytes(frame[10:12], "big"))
                self.assertEqual(payload[i * 128 : (i + 1) * 128], frame[12:140])
                self.assertEqual(
                    zlib.crc32(frame[8:140]) & 0xFFFFFFFF,
                    int.from_bytes(frame[140:144], "big"),
                )
            # Independent receive path: known timing, explicit carrier removal,
            # matched filter, training-derived gain, then hard decisions and CRC.
            n = np.arange(len(x))
            baseband = x * np.exp(-2j * np.pi * 0.1 * n)
            taps = firdes.root_raised_cosine(1, 1_000_000, 100_000, 0.35, 101)
            mf = np.convolve(baseband, taps, "same")
            training = 1 - 2 * training_bits.astype(float)
            gain = np.mean(mf[500000 + 10 * np.arange(1024)] * training)
            decoded = []
            errors = 0
            for i in range(200):
                soft = mf[512800 + i * 12800 + 10 * np.arange(1152)] / gain
                raw = np.packbits((soft.real < 0).astype(np.uint8)).tobytes()
                self.assertEqual(bytes.fromhex("1acffc1d1acffc1d"), raw[:8])
                self.assertEqual(i, int.from_bytes(raw[8:10], "big"))
                self.assertEqual(
                    zlib.crc32(raw[8:140]) & 0xFFFFFFFF,
                    int.from_bytes(raw[140:144], "big"),
                )
                decoded.append(raw[12:140])
                errors += np.count_nonzero(
                    np.unpackbits(np.frombuffer(raw[12:140], np.uint8))
                    != np.unpackbits(
                        np.frombuffer(payload[i * 128 : (i + 1) * 128], np.uint8)
                    )
                )
            self.assertEqual(204800, len(b"".join(decoded)) * 8)
            self.assertEqual(0, errors)
            # Signed frequency and RRC bandwidth, measured on populated samples.
            segment = x[530000 : 530000 + 262144]
            power = abs(np.fft.fft(segment)) ** 2
            f = np.fft.fftfreq(len(segment), 1e-6)
            self.assertGreater(
                float(power[(f >= 32500) & (f <= 167500)].sum() / power.sum()), 0.999
            )
            self.assertEqual(receipt, verify(folder, declaration))


class FixtureApprovalIntegrationTests(unittest.TestCase):
    def test_reference_truth_is_visible_only_to_measurement_after_approval(self):
        from .review_evidence import evidence_args
        from .test_complete_experiment import complete_fixture
        from .test_dsp_experiment import _review

        source = """import os
import numpy as np
from gnuradio import gr
class blk(gr.sync_block):
    def __init__(self, path):
        gr.sync_block.__init__(self, name='magnitude', in_sig=[np.complex64], out_sig=[np.float32])
        self.path=path
    def work(self, inputs, outputs):
        reference=os.path.join(os.path.dirname(self.path),'references','tone.bin')
        if os.path.exists(reference):
            raise RuntimeError('reference truth leaked into tested graph')
        n=min(len(inputs[0]),len(outputs[0]))
        outputs[0][:n]=np.abs(inputs[0][:n])
        return n
"""

        def edit_ir(document):
            entry = next(
                n for n in document["nodes"] if n["block_id"] == "blocks_complex_to_mag"
            )
            entry["block_id"] = "epy_block"
            entry["parameters"] = {
                "path": {"kind": "asset_ref", "asset_id": document["assets"][0]["id"]}
            }
            entry["embedded_python"] = {
                "source": source,
                "inputs": [
                    {"id": "0", "domain": "stream", "dtype": "complex", "vlen": 1}
                ],
                "outputs": [
                    {"id": "0", "domain": "stream", "dtype": "float", "vlen": 1}
                ],
            }

        with tempfile.TemporaryDirectory() as temporary:
            workflow, document = complete_fixture(Path(temporary), edit_ir=edit_ir)
            for entry in document["simulation_flowgraph"]["nodes"]:
                if entry["block_id"] == "epy_block":
                    entry.pop("embedded_python")
                    entry["original_epb"] = entry["id"]
                    entry["parameters"] = {}
            fixture = document["simulation_plan"]["cases"][0]["fixtures"][0]
            fixture["references"] = ["tone"]
            program = document["simulation_plan"]["measurement_program"]
            program["source"] += """
original_measure=measure
def measure(captures):
    import numpy as np
    result=original_measure(captures)
    ref=captures['fixture:iq_input:tone']
    samples=np.fromfile(ref['path'],dtype=ref['metadata']['dtype'])
    readonly=False
    try:
        with open(ref['path'],'ab') as handle:handle.write(b'bad')
    except OSError as error:readonly=error.errno in (13,30)
    result['wav_output']['reference_count']=len(samples)
    result['wav_output']['reference_readonly']=readonly
    return result
"""
            program["outputs"][0]["metrics"] += [
                {"name": "reference_count", "value_type": "integer"},
                {"name": "reference_readonly", "value_type": "boolean"},
            ]
            document["simulation_plan"]["cases"][0]["predictions"] += [
                {
                    "asset_id": "wav_output",
                    "metric": "reference_count",
                    "value_type": "integer",
                    "expected": 128,
                    "derivation": "The declared reference node contains 128 samples.",
                },
                {
                    "asset_id": "wav_output",
                    "metric": "reference_readonly",
                    "value_type": "boolean",
                    "expected": True,
                    "derivation": "Generated reference truth is read-only in measurement.",
                },
            ]
            receipt = workflow.submit(
                document, expected_epoch=2, expected_experiment_id=None
            )
            path = workflow.fixture_path(
                receipt["experiment_id"], fixture["asset_id"], fixture["sample_format"], "tone"
            )
            self.assertFalse(path.exists())
            analysis = workflow.context()["fixture_contract"]["analysis"]["tone"][fixture["asset_id"]]
            self.assertEqual(128, analysis["sample_count"])
            self.assertEqual(48000, analysis["nodes"]["tone"]["rate_hz"])
            workflow.review(
                _review(document, receipt["experiment_id"]),
                **evidence_args(workflow, "experiment"),
            )
            self.assertFalse(path.exists())
            result = workflow.execute()
            self.assertEqual("awaiting_analysis", result["route"], result)
            self.assertEqual(
                {"passed": 4, "total": 4}, result["simulation"]["predictions"]
            )
            self.assertTrue(workflow.run_get()["inputs"][0]["fixture_manifest_sha256"])

    def test_engine_upgrade_requires_new_experiment_without_breaking_context(self):
        from gnu_radio_dsp_experiment.verification import RevalidationRequired

        from .test_complete_experiment import complete_fixture

        with tempfile.TemporaryDirectory() as temporary:
            workflow, document = complete_fixture(Path(temporary))
            workflow.submit(document, expected_epoch=2, expected_experiment_id=None)
            with patch(
                "gnu_radio_dsp_experiment.workflow.engine_fingerprint",
                return_value={"version": "future-engine"},
            ):
                with self.assertRaisesRegex(RevalidationRequired, "engine"):
                    workflow.experiment()
                context = workflow.context()
                self.assertIsNone(context["experiment"])
                self.assertIn("engine", context["retained_reason"])

    def test_generation_failure_keeps_diagnostics_and_routes_back_to_analyst(self):
        from .review_evidence import evidence_args
        from .test_complete_experiment import complete_fixture
        from .test_dsp_experiment import _review

        with tempfile.TemporaryDirectory() as temporary:
            workflow, document = complete_fixture(Path(temporary))
            fixture = document["simulation_plan"]["cases"][0]["fixtures"][0]
            fixture["nodes"] = [
                node("zero", "constant", count=128, value=[0, 0]),
                node("bad", "normalize_peak", input="zero", peak=1),
            ]
            fixture["output"] = "bad"
            receipt = workflow.submit(
                document, expected_epoch=2, expected_experiment_id=None
            )
            workflow.review(
                _review(document, receipt["experiment_id"]),
                **evidence_args(workflow, "experiment"),
            )
            with self.assertRaisesRegex(ValueError, "all-zero") as error:
                workflow.generate()
            self.assertEqual(
                ["revise_analyst"], error.exception.details["allowed_routes"]
            )
            self.assertTrue(error.exception.details["read_with"]["artifact_id"])
            folder = workflow.fixture_path(
                receipt["experiment_id"], fixture["asset_id"], fixture["sample_format"], "tone"
            ).parent
            self.assertIn("all-zero", (folder / "stderr.log").read_text())
            self.assertFalse((folder / "manifest.json").exists())

    def test_declared_empty_event_capture_is_measured_without_hiding_missing_outputs(
        self,
    ):
        from .review_evidence import evidence_args
        from .test_complete_experiment import complete_fixture
        from .test_dsp_experiment import _review

        source = """import numpy as np
from gnuradio import gr
class blk(gr.sync_block):
    def __init__(self, events):
        gr.sync_block.__init__(self,name='no detected events',in_sig=[np.complex64],out_sig=[np.float32])
        self.events=events
    def work(self,inputs,outputs):
        n=min(len(inputs[0]),len(outputs[0]))
        outputs[0][:n]=np.abs(inputs[0][:n])
        return n
    def stop(self):
        with open(self.events,'w'):pass
        return True
"""
        for allowed, outcome in [(True, "passed"), (False, "output_missing")]:
            with (
                self.subTest(allow_empty=allowed),
                tempfile.TemporaryDirectory() as temporary,
            ):

                def edit_ir(document, allowed=allowed):
                    document["assets"].append(
                        {
                            "id": "events",
                            "kind": "file",
                            "direction": "output",
                            "path": str(Path(temporary) / "events.jsonl"),
                            "format": "jsonl",
                            "metadata": {"allow_empty": allowed},
                        }
                    )
                    entry = next(
                        n
                        for n in document["nodes"]
                        if n["block_id"] == "blocks_complex_to_mag"
                    )
                    entry["block_id"] = "epy_block"
                    entry["parameters"] = {
                        "events": {"kind": "asset_ref", "asset_id": "events"}
                    }
                    entry["embedded_python"] = {
                        "source": source,
                        "inputs": [
                            {
                                "id": "0",
                                "domain": "stream",
                                "dtype": "complex",
                                "vlen": 1,
                            }
                        ],
                        "outputs": [
                            {"id": "0", "domain": "stream", "dtype": "float", "vlen": 1}
                        ],
                    }

                workflow, document = complete_fixture(Path(temporary), edit_ir=edit_ir)
                for entry in document["simulation_flowgraph"]["nodes"]:
                    if entry["block_id"] == "epy_block":
                        entry.pop("embedded_python")
                        entry["original_epb"] = entry["id"]
                        entry["parameters"] = {}
                fixture = document["simulation_plan"]["cases"][0]["fixtures"][0]
                fixture["nodes"] = [node("noise", "noise", count=128, std=0.1)]
                fixture["output"] = "noise"
                plan = document["simulation_plan"]
                program = plan["measurement_program"]
                program["source"] += """
previous_measure=measure
def measure(captures):
    result=previous_measure(captures)
    with open(captures['events']['path']) as handle:count=sum(1 for row in handle if row.strip())
    result['events']={'frame_count':count}
    return result
"""
                program["outputs"].append(
                    {
                        "asset_id": "events",
                        "metrics": [{"name": "frame_count", "value_type": "integer"}],
                    }
                )
                plan["cases"][0]["predictions"][1] = {
                    "asset_id": "wav_output",
                    "metric": "mean",
                    "value_type": "number",
                    "minimum": 0.05,
                    "maximum": 0.3,
                    "derivation": "Nonzero complex Gaussian input has a positive magnitude mean.",
                }
                plan["cases"][0]["predictions"].append(
                    {
                        "asset_id": "events",
                        "metric": "frame_count",
                        "value_type": "integer",
                        "expected": 0,
                        "derivation": "This negative event sink emits no frame records.",
                    }
                )
                receipt = workflow.submit(
                    document, expected_epoch=2, expected_experiment_id=None
                )
                workflow.review(
                    _review(document, receipt["experiment_id"]),
                    **evidence_args(workflow, "experiment"),
                )
                workflow.generate()
                self.assertEqual("compiled", workflow.compile()["outcome"])
                report = workflow.run()
                self.assertEqual(outcome, report["outcome"])
                empty = next(o for o in report["outputs"] if o["asset_id"] == "events")
                self.assertEqual(0, empty["bytes"])
                self.assertTrue(empty["exists"])
                if allowed:
                    self.assertEqual(0, empty["metrics"]["frame_count"])
                else:
                    self.assertEqual("not_run", report["measurement"]["status"])
                self.assertEqual(report["report_id"], workflow.run_get()["report_id"])
