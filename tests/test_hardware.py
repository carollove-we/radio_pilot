
from .current_workflow import submit_current

"""Hardware contract tests; simulated adapters never emit RF."""

import copy
import json
import sys
import tempfile
import time
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from gnu_radio_compile.compiler import _sha256
from gnu_radio_environment.snapshots import publish_snapshot
from gnu_radio_flowgraph_ir.current import write_pointer
from gnu_radio_hardware.configuration import requests, selectors
from gnu_radio_hardware.probe_worker import CHECKS, probe, ranges_support
from gnu_radio_hardware.readback import effective_configuration
from gnu_radio_hardware.service import HardwareExecution
from gnu_radio_review.hardware import hardware_review_issues

ROOT = Path(__file__).resolve().parents[1]
INSTALLED = ROOT / ".cache/gnu-radio-blocks/index.json"


def literal(value):
    return {"kind": "literal", "value": value}


def device_request():
    return {
        "node_id": "radio",
        "device_id": "device-test",
        "block_id": "uhd_usrp_source",
        "backend": "uhd",
        "driver": "uhd",
        "selectors": {"serial": "TEST-ONLY"},
        "serial": "TEST-ONLY",
        "channels": [0],
        "direction": "rx",
        "sample_rate_hz": 48000.0,
        "frequencies_hz": [100e6],
        "cpu_format": "fc32",
        "otw_format": "",
        "stream_args": "",
    }


def observations(context, _directory):
    return [
        {
            "node_id": d["node_id"],
            "device_id": d["device_id"],
            "checks": {
                name: {"status": "passed", "evidence": "test-only simulated capability"}
                for name in CHECKS
            },
        }
        for d in context["devices"]
    ]


class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        if not INSTALLED.exists():
            self.skipTest("installed catalog required")
        self.index = json.loads(INSTALLED.read_text())
        self.env = {
            "devices": [
                {
                    "device_id": "device-test",
                    "kind": "sdr",
                    "driver": "uhd",
                    "serial": "TEST-ONLY",
                    "direction_status": "verified",
                    "capabilities": ["rx", "tx"],
                }
            ]
        }
        self.ir = {
            "hardware_binding": {
                "required": True,
                "devices": [{"device_id": "device-test"}],
            },
            "variables": [{"id": "samp_rate", "value": 48000}],
            "nodes": [
                {
                    "id": "radio",
                    "block_id": "uhd_usrp_source",
                    "parameters": {
                        "dev_addr": literal("serial=TEST-ONLY"),
                        "center_freq0": literal(100e6),
                    },
                }
            ],
        }

    def test_resolves_defaults_variables_exact_identity_and_channels(self):
        found, errors = requests(self.ir, self.index, self.env)
        self.assertFalse(errors)
        self.assertEqual(device_request(), found[0])
        self.ir["nodes"][0]["parameters"].update(
            nchan=literal(2), stream_chans=literal([1, 0]), center_freq1=literal(101e6)
        )
        found, errors = requests(self.ir, self.index, self.env)
        self.assertFalse(errors)
        self.assertEqual([1, 0], found[0]["channels"])
        self.assertEqual([100e6, 101e6], found[0]["frequencies_hz"])

    def test_rejects_default_device_ambiguous_serial_invalid_channel_and_dynamic_rf(
        self,
    ):
        variants = [
            {"dev_addr": literal("")},
            {"dev_addr": literal("serial=wrong")},
            {"dev_addr": literal("serial=TEST-ONLY,master_clock_rate=200e6")},
            {"dev_addr": literal("serial=TEST-ONLY,serial=TEST-ONLY")},
            {"stream_chans": literal([-1])},
            {
                "center_freq0": {
                    "kind": "catalog_symbol",
                    "value": "uhd.tune_request(1e8)",
                }
            },
            {"clock_rate": literal(200e6)},
            {"samp_rate": literal(float("nan"))},
        ]
        for variant in variants:
            with self.subTest(variant=variant):
                ir = copy.deepcopy(self.ir)
                ir["nodes"][0]["parameters"].update(variant)
                self.assertTrue(requests(ir, self.index, self.env)[1])
        with self.assertRaises(ValueError):
            selectors("serial=x,serial=y")

    def test_soapy_uses_installed_template_driver_and_scanned_plugin(self):
        self.env["devices"][0]["driver"] = "rtlsdr"
        self.ir["nodes"][0].update(
            block_id="soapy_rtlsdr_source",
            parameters={
                "dev_args": literal("serial=TEST-ONLY"),
                "center_freq": literal(100e6),
            },
        )
        found, errors = requests(self.ir, self.index, self.env)
        self.assertFalse(errors)
        self.assertEqual("rtlsdr", found[0]["driver"])
        self.assertEqual([], hardware_review_issues(self.ir, self.index, self.env))
        self.env["devices"][0]["driver"] = "hackrf"
        self.assertTrue(requests(self.ir, self.index, self.env)[1])

    def test_duplicate_serial_is_rejected_even_when_only_one_device_is_bound(self):
        duplicate = {**self.env["devices"][0], "device_id": "device-other"}
        self.env["devices"].append(duplicate)
        found, errors = requests(self.ir, self.index, self.env)
        self.assertEqual([], found)
        self.assertIn("exactly one", errors[0]["message"])

    def test_uhd_and_soapy_backends_do_not_confuse_same_driver_and_serial(self):
        native = self.env["devices"][0]
        native["discovery_backend"] = "uhd"
        self.env["devices"].append({
            **native, "device_id": "soapy-uhd", "discovery_backend": "soapy"
        })
        found, errors = requests(self.ir, self.index, self.env)
        self.assertEqual([], errors)
        self.assertEqual("device-test", found[0]["device_id"])
        self.assertEqual([], hardware_review_issues(self.ir, self.index, self.env))

    def test_scanned_direction_must_be_verified_and_supported(self):
        device = self.env["devices"][0]
        device["capabilities"] = ["rx"]
        self.ir["nodes"][0]["block_id"] = "uhd_usrp_sink"
        found, errors = requests(self.ir, self.index, self.env)
        self.assertEqual([], found)
        self.assertIn("does not support TX", errors[0]["message"])
        self.ir["nodes"][0]["block_id"] = "uhd_usrp_source"
        device["direction_status"] = "unknown"
        found, errors = requests(self.ir, self.index, self.env)
        self.assertEqual([], found)
        self.assertIn("not verified", errors[0]["message"])


class Range:
    def __init__(self, low, high, step=0):
        self.low, self.high, self.stride = low, high, step

    def minimum(self):
        return self.low

    def maximum(self):
        return self.high

    def step(self):
        return self.stride


class ProbeTests(unittest.TestCase):
    def test_disjoint_and_discrete_ranges_do_not_accept_gaps(self):
        ranges = [Range(100, 200, 10), Range(500, 600)]
        for value, expected in [
            (120, True),
            (125, False),
            (300, False),
            (550, True),
            (601, False),
        ]:
            self.assertEqual(expected, ranges_support(ranges, value)[0])
        with self.assertRaises(ValueError):
            ranges_support([Range(2, 1)], 1)

    def fake_soapy(self, *, count=1, permission=False, wrong_driver=False):
        owner = self

        class Device:
            @staticmethod
            def enumerate(args):
                owner.assertEqual({"serial": "TEST-ONLY", "driver": "rtlsdr"}, args)
                return [args]

            def __init__(self, args):
                if permission:
                    raise PermissionError("USB access denied")

            def getDriverKey(self):
                return "hackrf" if wrong_driver else "rtlsdr"

            def getNumChannels(self, direction):
                return count if direction == 0 else 0

            def getFrequencyRange(self, direction, channel):
                return [Range(80e6, 120e6)]

            def getSampleRateRange(self, direction, channel):
                return [Range(48000, 96000, 48000)]

            def __getattr__(self, name):
                raise AssertionError("unapproved mutating driver method: " + name)

        return types.SimpleNamespace(Device=Device, SOAPY_SDR_RX=0, SOAPY_SDR_TX=1)

    def test_readonly_probe_queries_all_seven_checks_and_rejects_rate_channel_permissions(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "compiled.py"
            source.write_text(
                'raise AssertionError("preflight must not import generated graph")'
            )
            d = device_request()
            d.update(
                backend="soapy",
                driver="rtlsdr",
                selectors={"serial": "TEST-ONLY", "driver": "rtlsdr"},
            )
            request = {
                "device": d,
                "modules": [],
                "python_path": str(source),
                "gui": False,
                "inputs": [],
                "outputs": [],
                "gnuradio_version": "3.10.9.2",
            }
            with patch.dict(
                sys.modules,
                {
                    "SoapySDR": self.fake_soapy(),
                    "gnuradio.soapy": types.ModuleType("gnuradio.soapy"),
                },
            ):
                checks = probe(request)
                self.assertTrue(
                    all(v["status"] == "passed" for v in checks.values()), checks
                )
                d["sample_rate_hz"] = 50000
                self.assertEqual(
                    "failed", probe(request)["sample_rate_supported"]["status"]
                )
                d["channels"] = [1]
                self.assertEqual(
                    "failed", probe(request)["channel_supported"]["status"]
                )
            with patch.dict(
                sys.modules, {"SoapySDR": self.fake_soapy(permission=True)}
            ):
                self.assertEqual(
                    "failed", probe(request)["permissions_valid"]["status"]
                )
            with patch.dict(
                sys.modules, {"SoapySDR": self.fake_soapy(wrong_driver=True)}
            ):
                self.assertEqual(
                    "failed", probe(request)["device_accessible"]["status"]
                )

    def test_effective_driver_coercion_blocks_start(self):
        r = device_request()
        radio = types.SimpleNamespace(
            get_samp_rate=lambda: 48001,
            get_center_freq=lambda c: 100e6,
            get_usrp_info=lambda c: {"mboard_serial": "TEST-ONLY"},
        )
        with self.assertRaisesRegex(ValueError, "coerced"):
            effective_configuration(types.SimpleNamespace(radio=radio), [r])

    def test_soapy_preflight_rejects_missing_wrong_and_duplicate_serials(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "compiled.py"
            source.write_text(
                'raise AssertionError("preflight must not execute graph")'
            )
            d = device_request()
            d.update(
                backend="soapy",
                driver="rtlsdr",
                selectors={"serial": "TEST-ONLY", "driver": "rtlsdr"},
            )
            request = {
                "device": d,
                "modules": [],
                "python_path": str(source),
                "gui": False,
                "inputs": [],
                "outputs": [],
                "gnuradio_version": "3.10.9.2",
            }
            fake = self.fake_soapy()
            for found in (
                [{"driver": "rtlsdr"}],
                [{"serial": "WRONG"}],
                [d["selectors"]] * 2,
            ):
                with (
                    self.subTest(found=found),
                    patch.dict(
                        sys.modules,
                        {
                            "SoapySDR": fake,
                            "gnuradio.soapy": types.ModuleType("gnuradio.soapy"),
                        },
                    ),
                    patch.object(fake.Device, "enumerate", return_value=found),
                ):
                    checks = probe(request)
                    self.assertEqual("failed", checks["device_accessible"]["status"])

    def test_runtime_rejects_serial_mismatch_for_uhd_and_soapy(self):
        r = device_request()
        radio = types.SimpleNamespace(
            get_samp_rate=lambda: 48000,
            get_center_freq=lambda c: 100e6,
            get_usrp_info=lambda c: {"mboard_serial": "WRONG"},
            get_sample_rate=lambda c: 48000,
            get_frequency=lambda c: 100e6,
            get_hardware_info=lambda: {"serial": "WRONG"},
        )
        for backend in ("uhd", "soapy"):
            with self.subTest(backend=backend):
                r["backend"] = backend
                with self.assertRaisesRegex(ValueError, "identity differs"):
                    effective_configuration(types.SimpleNamespace(radio=radio), [r])


SURROGATE = """from gnuradio import gr, analog, blocks
class RadioReadback:
    def get_samp_rate(self): return 48000.
    def get_center_freq(self, channel): return 100e6
    def get_usrp_info(self, channel): return {'mboard_serial': 'TEST-ONLY'}
class task_1234567890abcdef(gr.top_block):
    def __init__(self):
        super().__init__('test-only offline hardware runner surrogate')
        self.radio = RadioReadback()
        self.source = analog.sig_source_f(48000, analog.GR_SIN_WAVE, 1000, .5)
        self.throttle = blocks.throttle(gr.sizeof_float, 48000, True)
        self.sink = blocks.null_sink(gr.sizeof_float)
        self.connect(self.source, self.throttle, self.sink)
"""


class ApprovalRunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = self.root / "task-1234567890abcdef"
        self.state.mkdir()
        (self.state / "task-spec.json").write_text(json.dumps({"source_session_id": "hardware-runner-test"}))
        self.source = self.root / "approved.py"
        self.source.write_text(SURROGATE)
        self.service = HardwareExecution(
            self.state,
            self.state.name,
            self.root / "index.json",
            self.root / "env.json",
            expected_ir_id="ir-test",
            expected_experiment_id="exp-test",
            expected_review_id="review-test",
        )
        devices = [device_request()]
        binding = {
            "flowgraph_ir_id": "ir-test",
            "devices": devices,
            "python_sha256": _sha256(self.source),
            "epoch": 1,
        }
        self.context = {
            "binding": binding,
            "devices": devices,
            "errors": [],
            "outputs": [],
            "inputs": [],
            "gui": False,
            "compiled": {
                "python_path": str(self.source),
                "python_sha256": _sha256(self.source),
            },
            "ir": {"nodes": []},
            "index": {"blocks": []},
            "environment": {"gnuradio_version": "3.10.9.2"},
        }
        self.context_patch = patch.object(
            self.service, "context", side_effect=lambda: copy.deepcopy(self.context)
        )
        self.context_patch.start()
        self.probes_patch = patch.object(
            self.service, "probes", side_effect=observations
        )
        self.probes_patch.start()

    def tearDown(self):
        self.context_patch.stop()
        self.probes_patch.stop()
        self.tmp.cleanup()

    def approved(self):
        preflight = self.service.preflight()
        approval = self.service.approve(preflight["preflight_id"], confirmed=True)
        return preflight, approval

    def test_unknown_or_configuration_errors_cannot_be_approved(self):
        for name in CHECKS:

            def unknown(context, directory, name=name):
                result = observations(context, directory)
                result[0]["checks"][name]["status"] = "unknown"
                return result

            self.service.probes.side_effect = unknown
            preflight = self.service.preflight()
            self.assertFalse(preflight["passed"])
            with self.assertRaisesRegex(ValueError, "passing"):
                self.service.approve(preflight["preflight_id"], confirmed=True)
        self.context["errors"] = [{"message": "unsupported backend"}]
        report = self.service.preflight()
        self.assertEqual(7, len(report["checks"]))
        self.assertFalse(report["passed"])

    def test_explicit_approval_tx_confirmation_staleness_and_expiry(self):
        preflight = self.service.preflight()
        with self.assertRaisesRegex(ValueError, "explicit"):
            self.service.approve(preflight["preflight_id"], confirmed=False)
        self.context["binding"]["epoch"] = 2
        with self.assertRaisesRegex(ValueError, "stale"):
            self.service.approve(preflight["preflight_id"], confirmed=True)
        self.context["binding"]["epoch"] = 1
        with (
            patch(
                "gnu_radio_hardware.service.time.time",
                return_value=preflight["expires_at"] + 1,
            ),
            self.assertRaisesRegex(ValueError, "expired"),
        ):
            self.service.approve(preflight["preflight_id"], confirmed=True)
        self.context["devices"][0]["direction"] = "tx"
        preflight = self.service.preflight()
        with self.assertRaisesRegex(ValueError, "transmit"):
            self.service.approve(preflight["preflight_id"], confirmed=True)
        self.service.approve(
            preflight["preflight_id"], confirmed=True, transmit_confirmed=True
        )
        self.context["binding"]["termination"] = "changed"
        with self.assertRaisesRegex(ValueError, "stale"):
            self.service.check_approval(
                preflight["preflight_id"],
                HardwareExecution.read(self.state, "approval")["approval_id"],
            )

    def test_single_use_real_gnu_radio_surrogate_clean_stop_and_log_integrity(self):
        self.source.write_text(
            SURROGATE.replace(
                "self.connect(self.source, self.throttle, self.sink)",
                "self.head = blocks.head(gr.sizeof_float, 4800); self.connect(self.source, self.throttle, self.head, self.sink)",
            )
        )
        self.context["compiled"]["python_sha256"] = _sha256(self.source)
        self.context["binding"]["python_sha256"] = _sha256(self.source)
        preflight, approval = self.approved()
        report = self.service.run(preflight["preflight_id"], approval["approval_id"])
        self.assertEqual("executed", report["outcome"], report)
        self.assertTrue(report["lifecycle"]["stop_called"])
        self.assertTrue(report["lifecycle"]["wait_completed"])
        self.assertEqual(report, HardwareExecution.read(self.state, "runtime"))
        self.assertEqual(1, len(list((self.state / "hardware-preflights").iterdir())))
        with self.assertRaisesRegex(ValueError, "consumed"):
            self.service.run(preflight["preflight_id"], approval["approval_id"])
        Path(report["runtime"]["stdout_log"]).write_text("tampered")
        with self.assertRaisesRegex(ValueError, "modified"):
            HardwareExecution.read(self.state, "runtime")

    def test_preflight_that_expires_during_validation_cannot_create_approval(self):
        preflight = self.service.preflight()
        clock = [preflight["expires_at"] - 1]

        def slow_context():
            clock[0] = preflight["expires_at"] + 1
            return copy.deepcopy(self.context)

        self.service.context.side_effect = slow_context
        with (
            patch("gnu_radio_hardware.service.time.time", side_effect=lambda: clock[0]),
            self.assertRaisesRegex(ValueError, "expired during validation"),
        ):
            self.service.approve(preflight["preflight_id"], confirmed=True)
        self.assertFalse((self.state / "hardware-approval.json").exists())

    def test_live_capability_drift_prevents_any_stream_launch(self):
        preflight, approval = self.approved()
        changed = observations(self.context, None)
        changed[0]["checks"]["permissions_valid"]["status"] = "failed"
        self.service.probes.side_effect = lambda c, d: changed
        with patch("gnu_radio_hardware.service.host_process") as launch:
            report = self.service.run(
                preflight["preflight_id"], approval["approval_id"]
            )
        self.assertEqual("blocked", report["outcome"])
        launch.assert_not_called()
        self.assertIn("changed after approval", report["error"])

    def test_device_lock_contention_blocks_second_task(self):
        preflight, approval = self.approved()
        with self.service.device_locks(self.context["devices"]):
            with self.assertRaisesRegex(ValueError, "busy"):
                self.service.run(preflight["preflight_id"], approval["approval_id"])
        from gnu_radio_execution.records import RunRecord
        self.assertFalse(RunRecord(self.state).exists)

    def test_device_lock_uses_driver_and_serial_without_path_traversal(self):
        devices = [device_request()]
        devices[0]["serial"] = "../000123"
        with self.service.device_locks(devices):
            with (
                self.assertRaisesRegex(ValueError, "busy"),
                self.service.device_locks(copy.deepcopy(devices)),
            ):
                self.fail("same driver and serial must contend")
            other = copy.deepcopy(devices)
            other[0]["driver"] = "rtlsdr"
            with self.service.device_locks(other):
                pass
        locks = list((self.root / ".hardware-locks").iterdir())
        self.assertEqual(2, len(locks))
        self.assertTrue(all("%2F000123" in p.name for p in locks))

    def test_operator_stop_cleans_up_continuous_graph(self):
        preflight, approval = self.approved()
        from gnu_radio_execution.records import RunRecord

        record = RunRecord(self.state)
        with ThreadPoolExecutor(max_workers=1) as pool:
            run = pool.submit(
                self.service.run, preflight["preflight_id"], approval["approval_id"]
            )
            try:
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    if run.done():
                        self.fail(f"Runner finished before stop: {run.result()}")
                    if record.exists and record.read()["status"] == "running":
                        break
                    time.sleep(0.02)
                else:
                    self.fail("Runner did not report a started graph")
            finally:
                self.service.stop()
            report = run.result(timeout=10)
        self.assertEqual("stopped", report["outcome"], report)
        self.assertTrue(report["lifecycle"]["stop_called"])
        self.assertTrue(report["lifecycle"]["wait_completed"])

    def test_tampered_preflight_report_and_new_preflight_revoke_previous_approval(self):
        preflight, approval = self.approved()
        changed = json.loads((self.state / "hardware-preflight.json").read_text())
        changed["passed"] = False
        write_pointer(self.state / "hardware-preflight.json", changed)
        with self.assertRaisesRegex(ValueError, "modified"):
            self.service.check_approval(
                preflight["preflight_id"], approval["approval_id"]
            )
        self.service.preflight()
        with self.assertRaises(ValueError):
            self.service.check_approval(
                preflight["preflight_id"], approval["approval_id"]
            )


class HardwareDeliveryIntegrationTests(unittest.TestCase):
    def test_real_reviewed_hardware_ir_compiles_complete_experiment_but_missing_device_preflight_blocks(
        self,
    ):
        # The scan below is a fixture, not evidence that TEST-ONLY exists locally.
        from gnu_radio_dsp_experiment import DspExperimentWorkflow
        from gnu_radio_execution import FinalFlowgraphExecutor
        from gnu_radio_flowgraph_ir import FlowgraphIrRecorder
        from gnu_radio_review import (
            DspReviewRecorder,
            ReviewContextBuilder,
            ReviewerClearanceRecorder,
        )
        from tests.test_dsp_experiment import (
            _document,
            _ready_original,
            _review,
            _review_after_read,
        )
        from tests.test_environment_snapshots import snapshot
        from tests.test_flowgraph_ir import flowgraph_document
        from tests.test_review import review_document
        from tests.test_simulation import _fixture

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runner, _ = _fixture(root)
            state = runner.state_dir
            index = json.loads(runner.block_index.read_text())
            installed = json.loads(INSTALLED.read_text())
            index["blocks"].append(
                next(b for b in installed["blocks"] if b["id"] == "uhd_usrp_source")
            )
            for block in index["blocks"]:
                installed_block = next(
                    b for b in installed["blocks"] if b["id"] == block["id"]
                )
                block["source"] = installed_block["source"]
                block["modules"] = installed_block.get("modules", [])
            environment = json.loads(runner.environment.read_text())
            environment["devices"] = [
                {
                    "device_id": "device-test",
                    "kind": "sdr",
                    "driver": "uhd",
                    "serial": "TEST-ONLY",
                    "capabilities": ["rx"],
                    "direction_status": "verified",
                }
            ]
            environment = snapshot(environment["devices"])
            document = flowgraph_document()
            document["provenance"]["environment_snapshot_id"] = environment["snapshot_id"]
            document["nodes"][0].update(
                block_id="uhd_usrp_source",
                parameters={
                    "dev_addr": {
                        "kind": "literal",
                        "value_type": "string",
                        "value": "serial=TEST-ONLY",
                    },
                    "samp_rate": {
                        "kind": "literal",
                        "value_type": "integer",
                        "value": 48000,
                    },
                    "center_freq0": {
                        "kind": "literal",
                        "value_type": "number",
                        "value": 100e6,
                    },
                },
            )
            for parameter in index["blocks"][-1]["parameters"]:
                if (
                    parameter.get("has_default")
                    or parameter["id"] in document["nodes"][0]["parameters"]
                ):
                    continue
                raw = parameter["options"][0] if parameter.get("options") else ""
                binding = (
                    {"kind": "literal", "value_type": "string", "value": raw}
                    if parameter["dtype"] == "string" and not parameter.get("options")
                    else {"kind": "catalog_symbol", "value": raw}
                )
                document["nodes"][0]["parameters"][parameter["id"]] = binding
            document["assets"][1]["path"] = str(root / "hardware.wav")
            document["hardware_binding"] = {
                "required": True,
                "devices": [{"device_id": "device-test"}],
            }
            ir = FlowgraphIrRecorder().record(document, index, environment)
            from gnu_radio_flowgraph_ir.current import advance_active_ir, read_active_ir
            active = advance_active_ir(state, ir["artifact"]["ir_id"], changed=True,
                                       previous=read_active_ir(state))
            task_spec = json.loads((state / "task-spec.json").read_text())
            context = ReviewContextBuilder().build(
                ir, index, environment, task_spec, active
            )
            draft = review_document(ir["artifact"]["ir_id"])
            draft["verdict"] = "plausible"
            draft["provenance"] = ir["provenance"]
            for field in ("task_spec_id", "active_ir_epoch", "review_state_id"):
                draft[field] = context[field]
            review = DspReviewRecorder().record(
                draft, ir, index, environment, task_spec, active
            )
            clearance = ReviewerClearanceRecorder().record(
                ir, review, index, environment, task_spec, active
            )
            for path, value in [
                (runner.block_index, index),
                (runner.environment, environment),
                (state / "flowgraph-ir.json", ir),
                (state / "active-ir.json", active),
                (state / "flowgraphs" / f"{ir['artifact']['ir_id']}.json", ir),
                (state / "reviews" / f"{review['artifact']['review_id']}.json", review),
                (state / "reviewer-clearance.json", clearance),
            ]:
                write_pointer(path, value)
            publish_snapshot(runner.environment, snapshot())
            workflow = DspExperimentWorkflow(
                state, runner.task_id, runner.block_index, runner.environment
            )
            from .review_evidence import read_all
            reader = workflow.evidence_reader("original")
            proof, _ = read_all(reader)
            reader.bind(review["artifact"]["review_id"], reader.approve(proof["reviewer_session"], proof["evidence_receipt"]))
            _ready_original(workflow)
            plan = _document(workflow)
            plan["verification_scope"] = {
                "claims": ["Baseband magnitude processing under the declared input contract"],
                "assumptions": ["48 kHz complex baseband"],
                "limitations": ["No RF reception verified"],
                "unverified_controls": [{"node_id": document["nodes"][0]["id"],
                    "parameter_id": "center_freq0", "reason": "Only hardware RF tuning; no DSP dependency"}],
            }
            receipt = submit_current(workflow, plan)
            exp_review = _review_after_read(
                workflow, _review(plan, receipt["experiment_id"])
            )
            workflow.generate()
            dsp_compile = workflow.compile()
            simulation = workflow.run()
            self.assertEqual("passed", simulation["outcome"])
            delivery = workflow.finalize()
            workflow.report(
                {
                    "schema_version": "dsp-analysis/v1",
                    "flowgraph_ir_id": ir["artifact"]["ir_id"],
                    "experiment_id": receipt["experiment_id"],
                    "experiment_review_id": exp_review["review_id"],
                    "dsp_compile_report_id": dsp_compile["report_id"],
                    "simulation_report_id": simulation["report_id"],
                    "prediction_results": simulation["prediction_checks"],
                    "original_compile_report_id": delivery["compile_report_id"],
                    "route": "release",
                    "stage": "delivery",
                    "summary": "Test-only reviewed hardware delivery; RF not executed",
                    "evidence": ["Frozen fixture passed"],
                    "self_check": ["Exact core verified"],
                    "remaining_uncertainty": ["No actual SDR in test"],
                }
            )
            # A new hardware tuning value still needs original review and a
            # current compilation, while its offline DSP evidence can apply.
            import io
            from contextlib import redirect_stderr, redirect_stdout

            from gnu_radio_dsp_experiment.runtime import ExperimentRunner
            from gnu_radio_flowgraph_ir.cli import main as ir_main
            from gnu_radio_review.cli import main as review_main

            from .review_evidence import cli_evidence_args
            document["nodes"][0]["parameters"]["center_freq0"]["value"] = 101e6
            common = ["--state-dir", str(state), "--index", str(runner.block_index),
                      "--environment", str(runner.environment)]
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = ir_main([*common, "--expected-epoch", str(active["epoch"]), "--document", json.dumps(document)])
            self.assertEqual(0, code, err.getvalue())
            ir = json.loads(out.getvalue())
            active = read_active_ir(state)
            draft = review_document(ir["artifact"]["ir_id"])
            draft.update(verdict="plausible", contradictions=[], questions=[], provenance=ir["provenance"],
                experiment_action={"decision": "reuse", "experiment_id": receipt["experiment_id"],
                    "reason": "Current RF tuning is valid; approved baseband claims and dependencies are unchanged"})
            evidence = cli_evidence_args(state, runner.block_index, runner.environment)
            with redirect_stdout(io.StringIO()), redirect_stderr(err), patch.object(
                ExperimentRunner, "host_command", side_effect=AssertionError("must not rerun simulation")):
                code = review_main(["submit", *common, "--document", json.dumps(draft), *evidence])
            self.assertEqual(0, code, err.getvalue())
            self.assertEqual(simulation["report_id"], workflow.run_get()["report_id"])
            self.assertEqual("release", workflow.analysis_get()["document"]["route"])
            self.assertIn("verification_reuse", workflow.experiment())
            delivery = json.loads((workflow.experiment_directory(workflow.experiment()) / "delivery.json").read_text())
            identities = {
                "expected_ir_id": ir["artifact"]["ir_id"],
                "expected_experiment_id": workflow.experiment()["artifact"]["experiment_id"],
                "expected_review_id": exp_review["review_id"],
            }
            offline = FinalFlowgraphExecutor(
                state,
                runner.task_id,
                runner.block_index,
                runner.environment,
                expected_epoch=active["epoch"], **identities,
            )
            with self.assertRaisesRegex(ValueError, "Hardware Preflight"):
                offline.prepare()
            hardware = HardwareExecution(
                state,
                runner.task_id,
                runner.block_index,
                runner.environment,
                expected_epoch=active["epoch"], **identities,
            )
            config = hardware.context()
            self.assertFalse(config["errors"], config["errors"])
            preflight = hardware.preflight()
            self.assertFalse(preflight["passed"], preflight)
            self.assertEqual(
                "passed",
                next(c for c in preflight["checks"] if c["name"] == "driver_installed")[
                    "status"
                ],
            )
            self.assertEqual(
                "failed",
                next(
                    c for c in preflight["checks"] if c["name"] == "device_accessible"
                )["status"],
            )
            with self.assertRaisesRegex(ValueError, "passing"):
                hardware.approve(preflight["preflight_id"], confirmed=True)
            # Delivery gates still check source bytes and IR generations.
            Path(delivery["python_path"]).write_text("modified")
            with self.assertRaisesRegex(ValueError, "modified"):
                hardware.context()


class HardwareAliasTests(unittest.TestCase):
    def test_dtype_aliases_follow_installed_grc_without_ignoring_item_width(self):
        from gnu_radio_flowgraph_ir.validator import FlowgraphReferenceValidator

        self.assertTrue(
            FlowgraphReferenceValidator._compatible_dtype("fc32", "complex")
        )
        self.assertTrue(FlowgraphReferenceValidator._compatible_dtype("f32", "float"))
        self.assertFalse(FlowgraphReferenceValidator._compatible_dtype("sc16", "short"))
        self.assertFalse(FlowgraphReferenceValidator._compatible_dtype("fc32", "float"))

    def test_uhd_catalog_symbols_and_legitimate_empty_options_are_not_python_evaluation(
        self,
    ):
        index = json.loads(INSTALLED.read_text())
        r = device_request()
        ir = {
            "nodes": [
                {
                    "id": "radio",
                    "block_id": "uhd_usrp_source",
                    "parameters": {
                        "type": {"kind": "catalog_symbol", "value": "fc32"},
                        "otw": {"kind": "catalog_symbol", "value": ""},
                        "stream_args": {"kind": "catalog_symbol", "value": ""},
                        "num_mboards": {"kind": "catalog_symbol", "value": "1"},
                        "dev_addr": literal("serial=TEST-ONLY"),
                        "samp_rate": literal(48000),
                        "center_freq0": literal(100e6),
                    },
                }
            ],
            "variables": [],
            "hardware_binding": {
                "required": True,
                "devices": [{"device_id": "device-test"}],
            },
        }
        env = {
            "devices": [
                {
                    "device_id": "device-test",
                    "kind": "sdr",
                    "driver": "uhd",
                    "serial": "TEST-ONLY",
                    "direction_status": "verified",
                    "capabilities": ["rx", "tx"],
                }
            ]
        }
        found, errors = requests(ir, index, env)
        self.assertFalse(errors)
        self.assertEqual(r, found[0])
        ir["nodes"][0]["parameters"]["type"]["value"] = (
            '__import__("os").system("false")'
        )
        self.assertTrue(requests(ir, index, env)[1])

    def test_uhd_probe_reads_ranges_identity_and_physical_channel_mapping_without_setters(
        self,
    ):
        import gnuradio
        from gnuradio import gr, uhd

        owner = self
        calls = []

        class Device:
            def __init__(self, address, stream_args):
                owner.assertEqual("serial=TEST-ONLY", address)
                calls.append(stream_args)

            def get_usrp_info(self, index):
                return {"mboard_serial": "TEST-ONLY"}

            def get_freq_range(self, index):
                return uhd.meta_range_t(88e6, 108e6, 1)

            def get_samp_rates(self):
                return uhd.meta_range_t(48000, 96000, 48000)

            def __getattr__(self, name):
                raise AssertionError("unexpected mutating method " + name)

        fake = types.SimpleNamespace(
            usrp_source=Device, usrp_sink=Device, stream_args=lambda **kwargs: kwargs
        )
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "graph.py"
            source.write_text('raise AssertionError("not imported by preflight")')
            r = device_request()
            r["channels"] = [1]
            request = {
                "device": r,
                "modules": [],
                "python_path": str(source),
                "gui": False,
                "inputs": [],
                "outputs": [],
                "gnuradio_version": gr.version(),
            }
            with patch.object(gnuradio, "uhd", fake):
                checks = probe(request)
                self.assertTrue(
                    all(c["status"] == "passed" for c in checks.values()), checks
                )
                self.assertEqual([1], calls[0]["channels"])
                r["frequencies_hz"] = [120e6]
                self.assertEqual(
                    "failed", probe(request)["frequency_supported"]["status"]
                )
                r["sample_rate_hz"] = 50000
                self.assertEqual(
                    "failed", probe(request)["sample_rate_supported"]["status"]
                )


class GrSoapyFallbackTests(unittest.TestCase):
    def test_native_fallback_requires_exact_identity_and_never_starts_or_sets_hardware(
        self,
    ):
        import importlib
        from subprocess import CompletedProcess

        import gnuradio
        from gnuradio import gr

        real_import = importlib.import_module
        real_import("gnuradio.soapy")
        calls = []

        class Device:
            def __init__(self, *args):
                calls.append(args)

            def get_frequency_range(self, channel):
                return [Range(88e6, 108e6)]

            def get_sample_rate_range(self, channel):
                return [Range(48000, 96000, 48000)]

            def __getattr__(self, name):
                raise AssertionError("unexpected driver method " + name)

        fake = types.SimpleNamespace(source=Device, sink=Device)

        def without_control(name):
            if name == "SoapySDR":
                raise ImportError("control Python binding not installed")
            return real_import(name)

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "syntax-only.py"
            source.write_text('raise AssertionError("must not execute")')
            d = device_request()
            d.update(
                backend="soapy",
                driver="rtlsdr",
                selectors={"driver": "rtlsdr", "serial": "TEST-ONLY"},
            )
            request = {
                "device": d,
                "modules": [],
                "python_path": str(source),
                "gui": False,
                "inputs": [],
                "outputs": [],
                "gnuradio_version": gr.version(),
            }
            enumeration = CompletedProcess(
                ["SoapySDRUtil"],
                0,
                "Found device 0\n  driver = rtlsdr\n  serial = TEST-ONLY\n",
                "",
            )
            with (
                patch.object(gnuradio, "soapy", fake),
                patch(
                    "gnu_radio_hardware.probe_worker.importlib.import_module",
                    side_effect=without_control,
                ),
                patch(
                    "gnu_radio_hardware.probe_worker.shutil.which",
                    return_value="/usr/bin/SoapySDRUtil",
                ),
                patch(
                    "gnu_radio_hardware.probe_worker.subprocess.run",
                    return_value=enumeration,
                ),
            ):
                checks = probe(request)
                self.assertTrue(
                    all(c["status"] == "passed" for c in checks.values()), checks
                )
                self.assertEqual(
                    ("driver=rtlsdr,serial=TEST-ONLY", "fc32", 1, "", "", [""], [""]),
                    calls[0],
                )
                enumeration.stdout = (
                    "Found device 0\n  driver = rtlsdr\n  serial = WRONG\n"
                )
                self.assertEqual(
                    "failed", probe(request)["device_accessible"]["status"]
                )
                self.assertEqual(1, len(calls))

    def test_runtime_readback_works_when_python_binding_has_no_hardware_info_getter(
        self,
    ):
        r = device_request()
        r.update(backend="soapy", driver="rtlsdr")
        radio = types.SimpleNamespace(
            get_sample_rate=lambda c: 48000, get_frequency=lambda c: 100e6
        )
        result = effective_configuration(types.SimpleNamespace(radio=radio), [r])
        self.assertEqual(100e6, result[0]["frequency_hz"])
        self.assertIn("preflight", result[0]["identity_basis"])
