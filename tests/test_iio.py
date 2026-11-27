"""IIO discovery/connection contracts. Fake contexts forbid writes and buffers."""

import copy
import io
import json
import shutil
import subprocess
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from gnu_radio_environment.scanner import CommandResult, EnvironmentScanner
from gnu_radio_hardware.configuration import requests
from gnu_radio_hardware.iio import (
    available,
    describe,
    probe_device,
    readback,
    validate_uri,
)
from gnu_radio_hardware.locks import DeviceBusy, device_locks
from gnu_radio_hardware.probe_worker import CHECKS, probe
from gnu_radio_hardware.readback import effective_configuration
from gnu_radio_review.hardware import _compare_bindings, hardware_review_issues

from .test_environment_scanner import FakeRunner

URI = "ip:192.0.2.1"


class ReadOnlyAttribute:
    def __init__(self, value):
        self.text = str(value)

    @property
    def value(self):
        return self.text

    @value.setter
    def value(self, _):
        raise AssertionError("IIO probe attempted a hardware write")


def channel(name, *, output=False, scan=False, **attributes):
    return types.SimpleNamespace(
        id=name,
        output=output,
        scan_element=scan,
        attrs={key: ReadOnlyAttribute(value) for key, value in attributes.items()},
    )


class Device:
    def __init__(self, channels, **attributes):
        self.channels = channels
        self.attrs = {
            key: ReadOnlyAttribute(value) for key, value in attributes.items()
        }

    def find_channel(self, name, output=False):
        return next(
            (c for c in self.channels if c.id == name and c.output == output), None
        )


class Context:
    def __init__(self, uri=URI, *, serial="IIO-TEST", pairs=2):
        assert uri == URI
        self.attrs = {"hw_model": "Test AD9361"}
        if serial:
            self.attrs["hw_serial"] = serial
        self.devices = {
            "ad9361-phy": Device(
                [
                    channel(
                        "altvoltage0",
                        output=True,
                        frequency=430_000_000,
                        frequency_available="[70000000 1 6000000000]",
                    ),
                    channel(
                        "altvoltage1",
                        output=True,
                        frequency=431_000_000,
                        frequency_available="[47000000 1 6000000000]",
                    ),
                    channel(
                        "voltage0",
                        sampling_frequency=3_000_000,
                        sampling_frequency_available="[2083333 1 61440000]",
                        filter_fir_en="0",
                    ),
                    channel(
                        "voltage0",
                        output=True,
                        sampling_frequency=3_000_000,
                        sampling_frequency_available="[2083333 1 61440000]",
                        filter_fir_en="0",
                    ),
                ],
                filter_fir_config="FIR Rx: 0,1 Tx: 0,1",
            ),
            "cf-ad9361-lpc": Device(
                [
                    channel(f"voltage{i}", scan=True, sampling_frequency=3_000_000)
                    for i in range(2 * pairs)
                ]
            ),
            "cf-ad9361-dds-core-lpc": Device(
                [
                    channel(
                        f"voltage{i}",
                        output=True,
                        scan=True,
                        sampling_frequency=3_000_000,
                    )
                    for i in range(2 * pairs)
                ]
            ),
        }

    def set_timeout(self, timeout):
        self.timeout = timeout

    def find_device(self, name):
        return self.devices.get(name)


def radio_request():
    return {
        "node_id": "radio",
        "block_id": "iio_fmcomms2_source",
        "backend": "iio",
        "driver": "iio",
        "device_id": "iio-test",
        "uri": URI,
        "serial": "IIO-TEST",
        "model": "Test AD9361",
        "direction": "rx",
        "channels": [0, 1],
        "sample_rate_hz": 3_000_000,
        "frequencies_hz": [430_000_000, 430_000_000],
        "cpu_format": "fc32",
    }


def configuration():
    def parameter(name, default, dtype):
        return {"id": name, "default": default, "dtype": dtype, "has_default": True}

    blocks = []
    for name in (
        "iio_fmcomms2_source",
        "iio_fmcomms2_sink",
        "iio_pluto_source",
        "iio_pluto_sink",
    ):
        blocks.append(
            {
                "id": name,
                "semantics": {"hardware_related": True},
                "parameters": [
                    parameter("uri", "local:", "string"),
                    parameter("samplerate", "3000000", "int"),
                    parameter("frequency", "430000000", "int"),
                    parameter("type", "fc32", "enum"),
                    *[
                        parameter(f"{direction}{index}_en", "True", "bool")
                        for direction in ("rx", "tx")
                        for index in (1, 2)
                    ],
                ],
            }
        )
    device = {"device_id": "iio-test", **describe(Context(), URI)}
    ir = {
        "hardware_binding": {"required": True, "devices": [{"device_id": "iio-test"}]},
        "variables": [],
        "nodes": [
            {
                "id": "radio",
                "block_id": "iio_fmcomms2_source",
                "parameters": {"uri": {"kind": "literal", "value": URI}},
            }
        ],
    }
    return ir, {"blocks": blocks}, {"devices": [device]}


class IioTests(unittest.TestCase):
    def setUp(self):
        self.context = Context()
        self.opened = []

        def connect(uri):
            self.opened.append(uri)
            self.assertEqual(URI, uri)
            return self.context

        def forbidden(*args, **kwargs):
            raise AssertionError(
                "preflight must not create a buffer or GNU Radio IIO device"
            )

        module = types.SimpleNamespace(Context=connect, Buffer=forbidden)
        gr_iio = types.SimpleNamespace(
            fmcomms2_source_fc32=forbidden, fmcomms2_sink_fc32=forbidden
        )
        self.patch = patch.dict("sys.modules", {"iio": module, "gnuradio.iio": gr_iio})
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def checks(self, request=None):
        checks = {}

        def mark(name, ok, evidence):
            checks[name] = {"ok": ok, "evidence": evidence}

        probe_device(request or radio_request(), mark)
        return checks

    def test_explicit_uris_and_ranges_reject_defaults_files_and_steps(self):
        for uri in (URI, "usb:1.2.3", "local:"):
            self.assertEqual(uri, validate_uri(uri))
        for uri in (
            "",
            "ip:",
            "usb:",
            "xml:/tmp/fake.xml",
            "192.0.2.1",
            "ip:host\n",
            "ip:host\x00",
        ):
            with self.subTest(uri=uri), self.assertRaises(ValueError):
                validate_uri(uri)
        self.assertTrue(available("[100 10 200]", 120))
        self.assertFalse(available("[100 10 200]", 125))
        self.assertFalse(available("100 200 500", 300))
        self.assertTrue(available("100 200 500", 500))
        for value in ("[200 1 100]", "[100 -1 200]", "nan", "[1 2]"):
            with self.assertRaises(ValueError):
                available(value, 100)

    def test_iq_pairs_define_physical_channels_not_raw_i_q_count(self):
        device = describe(self.context, URI)
        self.assertEqual({"rx": 2, "tx": 2}, device["stream_channels"])
        self.assertEqual(
            "[70000000 1 6000000000]",
            device["rf_capabilities"]["rx"]["frequency_available"],
        )
        self.assertEqual(
            "[47000000 1 6000000000]",
            device["rf_capabilities"]["tx"]["frequency_available"],
        )
        self.assertEqual(
            "[2083333 1 61440000]",
            device["rf_capabilities"]["rx"]["sampling_frequency_available"],
        )
        self.assertEqual(
            "[2083333 1 61440000]",
            device["rf_capabilities"]["tx"]["sampling_frequency_available"],
        )
        self.assertEqual(
            {
                "enabled": False,
                "decimation": 1,
                "configured_decimation": 1,
                "taps": 0,
                "configured_taps": 0,
                "group_delay_baseband_samples": 0.0,
                "group_delay_fir_clock_samples": 0.0,
                "group_delay_basis": "fir_disabled",
                "raw_config": "FIR Rx: 0,1 Tx: 0,1",
            },
            device["rf_capabilities"]["rx"]["fir"],
        )
        self.assertEqual(
            {
                "enabled": False,
                "interpolation": 1,
                "configured_interpolation": 1,
                "taps": 0,
                "configured_taps": 0,
                "group_delay_baseband_samples": 0.0,
                "group_delay_fir_clock_samples": 0.0,
                "group_delay_basis": "fir_disabled",
                "raw_config": "FIR Rx: 0,1 Tx: 0,1",
            },
            device["rf_capabilities"]["tx"]["fir"],
        )

    def test_describe_records_active_fir_ratio_taps_group_delay_and_off_guard(self):
        phy = self.context.find_device("ad9361-phy")
        phy.attrs["filter_fir_config"] = ReadOnlyAttribute("FIR Rx: 128,4 Tx: 128,2")
        phy.find_channel("voltage0", False).attrs["filter_fir_en"] = ReadOnlyAttribute(
            "1"
        )
        phy.find_channel("voltage0", True).attrs["filter_fir_en"] = ReadOnlyAttribute(
            "1"
        )
        phy.find_channel("voltage0", False).attrs[
            "sampling_frequency_available"
        ] = ReadOnlyAttribute("[520833 1 30720000]")
        phy.find_channel("voltage0", True).attrs[
            "sampling_frequency_available"
        ] = ReadOnlyAttribute("[1041666 1 30720000]")

        device = describe(self.context, URI)
        rx_fir = device["rf_capabilities"]["rx"]["fir"]
        tx_fir = device["rf_capabilities"]["tx"]["fir"]
        self.assertEqual(
            {
                "enabled": True,
                "decimation": 4,
                "configured_decimation": 4,
                "taps": 128,
                "configured_taps": 128,
                "group_delay_fir_clock_samples": 63.5,
                "group_delay_baseband_samples": 15.875,
                "group_delay_basis": "linear_phase_symmetric_fir_estimate",
                "raw_config": "FIR Rx: 128,4 Tx: 128,2",
            },
            rx_fir,
        )
        self.assertEqual(
            {
                "enabled": True,
                "interpolation": 2,
                "configured_interpolation": 2,
                "taps": 128,
                "configured_taps": 128,
                "group_delay_fir_clock_samples": 63.5,
                "group_delay_baseband_samples": 31.75,
                "group_delay_basis": "linear_phase_symmetric_fir_estimate",
                "raw_config": "FIR Rx: 128,4 Tx: 128,2",
            },
            tx_fir,
        )

        # Even though current FIR advertises down to 520833 Hz, filter_source='Off'
        # disables the 4x FIR so 1 MSPS is rejected upfront against the ~2.084 MSPS floor.
        from gnu_radio_hardware.iio import check_advertised_capabilities

        self.assertEqual(
            {
                "off_driver": "[2083333 1 30720000]",
                "off_grc": "[2084000 1 30720000]",
                "auto": "[520833 1 30720000]",
                "design": "[520834 1 30720000]",
            },
            device["rf_capabilities"]["rx"]["sample_rate_ranges"],
        )
        self.assertEqual(
            device["rf_capabilities"]["rx"]["sample_rate_ranges"],
            device["rf_capabilities"]["tx"]["sample_rate_ranges"],
        )

        off_issues = check_advertised_capabilities(
            device,
            {
                "node_id": "sdr_source",
                "direction": "rx",
                "frequencies_hz": [915_000_000],
                "sample_rate_hz": 1_000_000,
                "filter_source": "Off",
            },
        )
        self.assertEqual(
            ["IIO_SAMPLE_RATE_UNSUPPORTED"], [item["code"] for item in off_issues]
        )
        self.assertIn("no-FIR floor", off_issues[0]["evidence"])
        self.assertEqual(
            [],
            check_advertised_capabilities(
                device,
                {
                    "node_id": "sdr_source",
                    "direction": "rx",
                    "frequencies_hz": [915_000_000],
                    "sample_rate_hz": 2_560_000,
                    "filter_source": "Off",
                },
            ),
        )

        # Disabling FIR preserves configured taps/ratio while reporting zero active delay.
        phy.find_channel("voltage0", False).attrs.pop("filter_fir_en")
        phy.attrs["in_out_voltage_filter_fir_en"] = ReadOnlyAttribute("0")
        disabled = describe(self.context, URI)["rf_capabilities"]["rx"]["fir"]
        self.assertFalse(disabled["enabled"])
        self.assertEqual(1, disabled["decimation"])
        self.assertEqual(4, disabled["configured_decimation"])
        self.assertEqual(0, disabled["taps"])
        self.assertEqual(128, disabled["configured_taps"])
        self.assertEqual(0.0, disabled["group_delay_baseband_samples"])
        self.assertEqual(0.0, disabled["group_delay_fir_clock_samples"])
        self.assertEqual("fir_disabled", disabled["group_delay_basis"])
        self.context.devices["cf-ad9361-lpc"].channels.pop()
        self.assertEqual(
            {"rx": [0], "tx": [0, 1]}, describe(self.context, URI)["channel_ids"]
        )
        self.assertTrue(
            all(
                item["ok"]
                for item in self.checks({**radio_request(), "channels": [0]}).values()
            )
        )

    def test_preflight_is_read_only_and_actual_connection_is_required(self):
        checks = self.checks()
        self.assertTrue(all(item["ok"] for item in checks.values()))
        self.assertEqual([URI], self.opened)
        self.assertEqual(2000, self.context.timeout)
        self.context.attrs["hw_serial"] = "REPLACED"
        with self.assertRaisesRegex(ValueError, "serial differs"):
            self.checks()

    def test_mode_aware_fir_envelopes_validate_auto_off_design_and_file_without_writes(
        self,
    ):
        # Default Auto mode deterministically supports 1 MSPS via 4x built-in FIR even when
        # current hardware FIR is disabled ([2083333 1 61440000]), without writing registers.
        request = {**radio_request(), "sample_rate_hz": 1_000_000}
        auto_check = self.checks(request)["sample_rate_supported"]
        self.assertTrue(auto_check["ok"])
        self.assertEqual(4, auto_check["evidence"]["expected_fir"]["decimation"])
        self.assertEqual(128, auto_check["evidence"]["expected_fir"]["taps"])

        # Auto rejects rates below the 4x FIR floor or above the board's interface ceiling (e.g. E316 30.72 MSPS).
        self.assertFalse(
            self.checks({**request, "sample_rate_hz": 400_000})["sample_rate_supported"]["ok"]
        )
        self.context.find_device("ad9361-phy").find_channel("voltage0").attrs[
            "sampling_frequency_available"
        ] = ReadOnlyAttribute("[2083333 1 30720000]")
        self.assertTrue(
            self.checks({**request, "sample_rate_hz": 30_720_000})["sample_rate_supported"]["ok"]
        )
        self.assertFalse(
            self.checks({**request, "sample_rate_hz": 40_000_000})["sample_rate_supported"]["ok"]
        )

        # Off mode rejects 1 MSPS against the no-FIR floor.
        self.assertFalse(
            self.checks({**request, "filter_source": "Off"})["sample_rate_supported"][
                "ok"
            ]
        )

        # Design mode enforces 0 < fpass < fstop < samplerate / 2 and clock-chain feasibility.
        self.assertTrue(
            self.checks(
                {
                    **request,
                    "filter_source": "Design",
                    "fpass_hz": 300_000,
                    "fstop_hz": 400_000,
                }
            )["sample_rate_supported"]["ok"]
        )
        self.assertFalse(
            self.checks(
                {
                    **request,
                    "filter_source": "Design",
                    "fpass_hz": 300_000,
                    "fstop_hz": 600_000,
                }
            )["sample_rate_supported"]["ok"]
        )

        # Unverified external filter file marks preflight unknown; readable .ftr ratio is checked.
        self.assertIsNone(
            self.checks(
                {**request, "filter_source": "File", "filter_path": "missing.ftr"}
            )["sample_rate_supported"]["ok"]
        )
        with tempfile.TemporaryDirectory() as directory:
            ftr = Path(directory) / "rx4x.ftr"
            ftr.write_text("RX 3 GAIN -6 DEC 4\nTX 3 GAIN 0 INT 4\n0,0\n")
            self.assertTrue(
                self.checks(
                    {**request, "filter_source": "File", "filter_path": str(ftr)}
                )["sample_rate_supported"]["ok"]
            )

        self.context.find_device("ad9361-phy").find_channel("voltage0").attrs.pop(
            "sampling_frequency_available"
        )
        checks = self.checks()
        self.assertIsNone(checks["sample_rate_supported"]["ok"])
        self.assertTrue(checks["device_accessible"]["ok"])

    def test_missing_serial_is_reported_as_uri_identity_without_fabrication(self):
        self.context.attrs.pop("hw_serial")
        request = {**radio_request(), "serial": None}
        observed = self.checks(request)["device_accessible"]["evidence"]
        self.assertNotIn("serial", observed)
        self.assertIn("serial unavailable", observed["identity_basis"])

    def test_requested_channel_and_direction_are_checked(self):
        request = radio_request()
        request["channels"] = [2]
        self.assertFalse(self.checks(request)["channel_supported"]["ok"])
        request.update(direction="tx", channels=[0], frequencies_hz=[431_000_000])
        self.assertTrue(self.checks(request)["frequency_supported"]["ok"])

    def test_readback_checks_both_iq_components_before_streaming(self):
        observations = effective_configuration(object(), [radio_request()])
        self.assertEqual([0, 1], [item["channel"] for item in observations])
        self.assertEqual(3_000_000, observations[0]["sample_rate_hz"])
        q = self.context.find_device("cf-ad9361-lpc").find_channel("voltage1")
        q.attrs["sampling_frequency"].text = "4000000"
        with self.assertRaisesRegex(ValueError, "I/Q sampling rates disagree"):
            readback(radio_request())
        q.attrs["sampling_frequency"].text = "3000000"
        self.context.find_device("ad9361-phy").find_channel("altvoltage0", True).attrs[
            "frequency"
        ].text = "431000000"
        with self.assertRaisesRegex(
            ValueError,
            r"coerced.*node=radio.*direction=rx.*mismatched=frequency.*requested=430000000 Hz actual=431000000 Hz delta=\+1000000 Hz",
        ):
            readback(radio_request())

    def test_readback_accepts_ad9361_pll_quantization_and_reports_deltas(self):
        request = {
            **radio_request(),
            "channels": [0],
            "frequencies_hz": [915_000_000],
            "sample_rate_hz": 2_560_000,
        }
        self.context.find_device("ad9361-phy").find_channel("altvoltage0", True).attrs[
            "frequency"
        ].text = "914999998"
        for name in ("voltage0", "voltage1"):
            self.context.find_device("cf-ad9361-lpc").find_channel(name).attrs[
                "sampling_frequency"
            ].text = "2559999"
        observations = readback(request)
        self.assertEqual(1, len(observations))
        self.assertEqual(914_999_998.0, observations[0]["frequency_hz"])
        self.assertEqual(915_000_000.0, observations[0]["requested_frequency_hz"])
        self.assertEqual(-2.0, observations[0]["frequency_delta_hz"])
        self.assertEqual(2_559_999.0, observations[0]["sample_rate_hz"])
        self.assertEqual(2_560_000.0, observations[0]["requested_sample_rate_hz"])
        self.assertEqual(-1.0, observations[0]["sample_rate_delta_hz"])

    def test_readback_rejects_large_sample_rate_coercion_with_exact_values(self):
        request = {
            **radio_request(),
            "channels": [0],
            "frequencies_hz": [915_000_000],
            "sample_rate_hz": 2_560_000,
        }
        self.context.find_device("ad9361-phy").find_channel("altvoltage0", True).attrs[
            "frequency"
        ].text = "915000000"
        for name in ("voltage0", "voltage1"):
            self.context.find_device("cf-ad9361-lpc").find_channel(name).attrs[
                "sampling_frequency"
            ].text = "2500000"
        with self.assertRaisesRegex(
            ValueError,
            r"coerced.*mismatched=sample_rate.*sample_rate: requested=2560000 Hz actual=2500000 Hz delta=-60000 Hz",
        ):
            readback(request)

    def test_all_seven_runner_checks_and_permission_failures(self):
        from gnuradio import gr

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "graph.py"
            path.write_text("raise AssertionError('must not import generated graph')")
            request = {
                "device": radio_request(),
                "modules": ["iio"],
                "python_path": str(path),
                "gui": False,
                "inputs": [],
                "outputs": [],
                "gnuradio_version": gr.version(),
            }
            checks = probe(request)
            self.assertEqual(set(CHECKS), set(checks))
            self.assertTrue(
                all(item["status"] == "passed" for item in checks.values()), checks
            )
            with patch(
                "gnu_radio_hardware.iio.open_context",
                side_effect=PermissionError("USB denied"),
            ):
                failed = probe(request)
            self.assertEqual("failed", failed["device_accessible"]["status"])
            self.assertEqual("failed", failed["permissions_valid"]["status"])


class IioConfigurationTests(unittest.TestCase):
    def test_shared_context_rejects_conflicting_rates_duplicate_streams_and_aliases(
        self,
    ):
        ir, index, environment = configuration()
        rx = ir["nodes"][0]
        ir["nodes"].append(
            {**copy.deepcopy(rx), "id": "tx", "block_id": "iio_fmcomms2_sink"}
        )
        self.assertEqual([], requests(ir, index, environment)[1])
        ir["nodes"][1]["parameters"]["samplerate"] = {
            "kind": "literal",
            "value": 4_000_000,
        }
        self.assertTrue(requests(ir, index, environment)[1])
        ir["nodes"][1] = {**copy.deepcopy(rx), "id": "duplicate"}
        self.assertTrue(requests(ir, index, environment)[1])
        alias = {
            **environment["devices"][0],
            "device_id": "alias",
            "address": "usb:1.2.3",
        }
        environment["devices"].append(alias)
        ir["hardware_binding"]["devices"].append({"device_id": "alias"})
        ir["nodes"][1].update(block_id="iio_fmcomms2_sink")
        ir["nodes"][1]["parameters"]["uri"]["value"] = alias["address"]
        self.assertIn("one IIO URI", requests(ir, index, environment)[1][0]["message"])

    def test_supported_blocks_resolve_uri_and_channel_mapping(self):
        ir, index, environment = configuration()
        for block in index["blocks"]:
            ir["nodes"][0]["block_id"] = block["id"]
            found, errors = requests(ir, index, environment)
            self.assertEqual([], errors)
            self.assertEqual(URI, found[0]["uri"])
            self.assertEqual(
                [0] if "pluto" in block["id"] else [0, 1], found[0]["channels"]
            )
            self.assertEqual([], hardware_review_issues(ir, index, environment))
        ir["nodes"][0]["block_id"] = "iio_fmcomms2_source"
        ir["nodes"][0]["parameters"]["rx1_en"] = {"kind": "literal", "value": False}
        self.assertEqual([1], requests(ir, index, environment)[0][0]["channels"])

    def test_binding_rejects_unscanned_ambiguous_and_default_uris(self):
        ir, index, environment = configuration()
        for uri in ("", "ip:", "ip:192.0.2.2", "xml:/tmp/device.xml"):
            ir["nodes"][0]["parameters"]["uri"]["value"] = uri
            self.assertTrue(requests(ir, index, environment)[1])
        ir["nodes"][0]["parameters"]["uri"]["value"] = URI
        environment["devices"].append(
            {**environment["devices"][0], "device_id": "duplicate"}
        )
        self.assertTrue(requests(ir, index, environment)[1])

    def test_iio_aliases_cannot_bypass_device_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "task-a"
            state.mkdir()
            with (
                device_locks(state, [{"backend": "iio", "serial": "one", "uri": URI}]),
                self.assertRaises(DeviceBusy),
                device_locks(
                    state, [{"backend": "iio", "serial": "two", "uri": "usb:1.2.3"}]
                ),
            ):
                self.fail("IIO aliases bypassed the common lock")

    def test_environment_comparison_keeps_direct_uri_and_detects_replacement(self):
        _, _, frozen = configuration()
        observed = {
            **copy.deepcopy(frozen),
            "probes": [{"name": "iio", "success": True}],
        }
        bindings = [{"device_id": "iio-test"}]
        self.assertEqual(
            "unchanged", _compare_bindings(bindings, frozen, observed)[0]["status"]
        )
        observed["devices"][0]["serial"] = "REPLACED"
        self.assertEqual(
            "changed", _compare_bindings(bindings, frozen, observed)[0]["status"]
        )
        observed["devices"] = []
        observed["probes"].append(
            {
                "name": "iio_context",
                "uri": URI,
                "success": False,
                "error": "device_busy",
            }
        )
        comparison = _compare_bindings(bindings, frozen, observed)[0]
        self.assertEqual("unverified", comparison["status"])
        self.assertEqual("device_busy", comparison["reason"])

    def test_upfront_iio_capability_check_allows_auto_fir_and_blocks_hard_violations(self):
        from gnu_radio_review.hardware import hardware_review_advisories

        ir, index, environment = configuration()
        # Supported rate and frequency pass upfront review checks.
        self.assertEqual([], hardware_review_issues(ir, index, environment))

        # 1 MSPS with default Auto FIR is within derived Auto range [520833 1 61440000]
        # and passes upfront with an explicit 4x 128-tap FIR advisory.
        ir["nodes"][0]["parameters"]["samplerate"] = {
            "kind": "literal",
            "value": 1_000_000,
        }
        self.assertEqual([], hardware_review_issues(ir, index, environment))
        advisories = hardware_review_advisories(ir, index, environment)
        self.assertEqual(["IIO_AUTO_FIR_PROFILE"], [item["code"] for item in advisories])
        self.assertEqual(15.875, advisories[0]["expected_fir"]["group_delay_baseband_samples"])

        # Below the 4x FIR floor (e.g. 400 kSPS) is rejected even in Auto mode.
        ir["nodes"][0]["parameters"]["samplerate"] = {
            "kind": "literal",
            "value": 400_000,
        }
        issues = hardware_review_issues(ir, index, environment)
        self.assertEqual(
            ["IIO_SAMPLE_RATE_UNSUPPORTED"],
            [item["code"] for item in issues],
        )

        # Explicit filter_source='Off' rejects 1 MSPS and 2.0835 MSPS (< GRC 2.084 MSPS assert).
        index["blocks"][0]["parameters"].append(
            {
                "id": "filter_source",
                "default": "'Auto'",
                "dtype": "enum",
                "has_default": True,
                "options": ["'Off'", "'Auto'", "'File'", "'Design'"],
            }
        )
        ir["nodes"][0]["parameters"]["filter_source"] = {
            "kind": "catalog_symbol",
            "value": "'Off'",
        }
        for bad_off_rate in (1_000_000, 2_083_500):
            ir["nodes"][0]["parameters"]["samplerate"] = {
                "kind": "literal",
                "value": bad_off_rate,
            }
            issues = hardware_review_issues(ir, index, environment)
            self.assertEqual(
                ["IIO_SAMPLE_RATE_UNSUPPORTED"], [item["code"] for item in issues]
            )

        # Out-of-range frequency is also caught upfront.
        ir["nodes"][0]["parameters"]["samplerate"] = {
            "kind": "literal",
            "value": 2_560_000,
        }
        ir["nodes"][0]["parameters"]["frequency"] = {
            "kind": "literal",
            "value": 50_000_000,
        }
        issues = hardware_review_issues(ir, index, environment)
        self.assertEqual(
            ["IIO_FREQUENCY_UNSUPPORTED"], [item["code"] for item in issues]
        )

        # Legacy frozen snapshots without rf_capabilities remain backward-compatible.
        legacy_env = copy.deepcopy(environment)
        legacy_env["devices"][0].pop("rf_capabilities", None)
        self.assertEqual([], hardware_review_issues(ir, index, legacy_env))

    def test_emit_receipt_accepts_auto_fir_and_rejects_invalid_rates_without_recording(self):
        from gnu_radio_flowgraph_ir.cli import main as emit_main

        from .test_flowgraph_ir import flowgraph_document

        root = Path(__file__).resolve().parents[1]
        catalog = root / ".cache/gnu-radio-blocks/index.json"
        if not catalog.exists():
            self.skipTest("installed GNU Radio catalog required")
        index = json.loads(catalog.read_text())
        _, _, environment = configuration()
        # Emulate E316 2R2T CMOS ceiling [2083333 1 30720000] with FIR currently disabled.
        for direction in ("rx", "tx"):
            environment["devices"][0]["rf_capabilities"][direction][
                "sampling_frequency_available"
            ] = "[2083333 1 30720000]"
            environment["devices"][0]["rf_capabilities"][direction].pop(
                "sample_rate_ranges", None
            )
        environment.update(
            schema_version="gnu-radio-environment/v1",
            snapshot_id="iio-test",
            gnuradio_version="3.10.9.2",
        )
        document = flowgraph_document()
        document["provenance"].update(
            block_snapshot_id=index["snapshot_id"],
            environment_snapshot_id="iio-test",
        )
        document.update(
            assets=[],
            variables=[],
            hardware_binding={
                "required": True,
                "devices": [{"device_id": "iio-test"}],
            },
            nodes=[
                {
                    "id": "radio",
                    "block_id": "iio_fmcomms2_source",
                    "description": "E316 IIO source",
                    "parameters": {
                        "type": {"kind": "catalog_symbol", "value": "fc32"},
                        "uri": {
                            "kind": "literal",
                            "value_type": "string",
                            "value": URI,
                        },
                        "samplerate": {
                            "kind": "literal",
                            "value_type": "integer",
                            "value": 40_000_000,
                        },
                        "frequency": {
                            "kind": "literal",
                            "value_type": "integer",
                            "value": 915_000_000,
                        },
                        "rx2_en": {"kind": "catalog_symbol", "value": "False"},
                    },
                },
                {
                    "id": "null",
                    "block_id": "blocks_null_sink",
                    "description": "Sink",
                    "parameters": {
                        "type": {"kind": "catalog_symbol", "value": "complex"}
                    },
                },
            ],
            connections=[
                {
                    "from": {"node": "radio", "port": "0"},
                    "to": {"node": "null", "port": "0"},
                }
            ],
        )
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            state = tmp / "task-1234567890abcdef"
            env_path = tmp / "snapshot.json"
            env_path.write_text(json.dumps(environment))

            # 1) 40 MSPS (> E316 30.72 MSPS ceiling) is rejected before writing flowgraph-ir.json
            #    and routes to revise_planner (not blocked).
            stdout, stderr = io.StringIO(), io.StringIO()
            with redirect_stdout(stdout), patch("sys.stderr", stderr):
                code = emit_main(
                    [
                        "--document",
                        json.dumps(document),
                        "--state-dir",
                        str(state),
                        "--index",
                        str(catalog),
                        "--environment",
                        str(env_path),
                        "--receipt",
                    ]
                )
            self.assertEqual(2, code)
            self.assertFalse((state / "flowgraph-ir.json").exists())
            self.assertFalse((state / "active-ir.json").exists())
            err_payload = json.loads(stderr.getvalue())
            self.assertEqual("HARDWARE_CONFIGURATION_INVALID", err_payload["code"])
            self.assertEqual("revise_planner", err_payload["route"])
            self.assertEqual(
                ["IIO_SAMPLE_RATE_UNSUPPORTED"],
                [item["code"] for item in err_payload["hardware_review_issues"]],
            )

            # 2) 1 MSPS with default Auto FIR succeeds on E316 and attaches FIR advisory.
            document["nodes"][0]["parameters"]["samplerate"]["value"] = 1_000_000
            stdout, stderr = io.StringIO(), io.StringIO()
            with redirect_stdout(stdout), patch("sys.stderr", stderr):
                code = emit_main(
                    [
                        "--document",
                        json.dumps(document),
                        "--state-dir",
                        str(state),
                        "--index",
                        str(catalog),
                        "--environment",
                        str(env_path),
                        "--receipt",
                    ]
                )
            self.assertEqual(0, code, stderr.getvalue())
            self.assertTrue((state / "flowgraph-ir.json").exists())
            receipt = json.loads(stdout.getvalue())
            self.assertNotIn("hardware_review_issues", receipt)
            self.assertEqual(
                ["IIO_AUTO_FIR_PROFILE"],
                [item["code"] for item in receipt["hardware_advisories"]],
            )

    def test_compare_bindings_ignores_transient_fir_toggle_but_detects_invariant_drift(
        self,
    ):
        _, _, frozen = configuration()
        observed = {
            **copy.deepcopy(frozen),
            "probes": [{"name": "iio", "success": True}],
        }
        bindings = [{"device_id": "iio-test"}]
        matched = _compare_bindings(bindings, frozen, observed)[0]
        self.assertEqual("unchanged", matched["status"])
        self.assertIn("rf_capabilities", matched)

        # Toggling 4x FIR on the same hardware shifts raw sampling_frequency_available
        # down to 520833 Hz, but invariant sample_rate_ranges stay identical -> unchanged.
        toggled = copy.deepcopy(observed)
        toggled_rx = toggled["devices"][0]["rf_capabilities"]["rx"]
        toggled_rx["sampling_frequency_available"] = "[520833 1 61440000]"
        toggled_rx["fir"].update(enabled=True, decimation=4, taps=128)
        toggled_rx.pop("sample_rate_ranges", None)
        self.assertEqual(
            "unchanged", _compare_bindings(bindings, frozen, toggled)[0]["status"]
        )

        # Changing the actual hardware ceiling (e.g. 61.44 MSPS -> 30.72 MSPS) reports rf_capabilities_changed.
        observed["devices"][0]["rf_capabilities"]["rx"][
            "sampling_frequency_available"
        ] = "[2083333 1 30720000]"
        observed["devices"][0]["rf_capabilities"]["rx"].pop("sample_rate_ranges", None)
        drifted = _compare_bindings(bindings, frozen, observed)[0]
        self.assertEqual("changed", drifted["status"])
        self.assertEqual("rf_capabilities_changed", drifted["reason"])
        self.assertEqual(
            "[2083333 1 30720000]",
            drifted["rf_capabilities"]["rx"]["sampling_frequency_available"],
        )

        # Legacy frozen snapshot without rf_capabilities stays unchanged while exposing live ranges.
        legacy_frozen = copy.deepcopy(frozen)
        legacy_frozen["devices"][0].pop("rf_capabilities", None)
        legacy_cmp = _compare_bindings(bindings, legacy_frozen, observed)[0]
        self.assertEqual("unchanged", legacy_cmp["status"])
        self.assertIn("rf_capabilities", legacy_cmp)


class IioDiscoveryTests(unittest.TestCase):
    def test_cli_remembers_explicit_contexts_and_uses_runner_lock_directory(self):
        from gnu_radio_environment.cli import main
        from gnu_radio_environment.snapshots import publish_snapshot

        from .test_environment_snapshots import snapshot

        frozen = snapshot([{**describe(Context(), URI), "device_id": "iio-test"}])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "snapshot.json"
            publish_snapshot(output, frozen)
            with (
                patch("gnu_radio_environment.cli.project_root", return_value=root),
                patch("gnu_radio_environment.cli.EnvironmentScanner") as scanner,
                redirect_stdout(io.StringIO()),
            ):
                scanner.return_value.scan.return_value = frozen
                self.assertEqual(0, main(["scan", "--output", str(output)]))
                kwargs = scanner.return_value.scan.call_args.kwargs
                self.assertEqual([URI], kwargs["iio_uris"])
                self.assertEqual(
                    root / ".cache/gnu-radio-agent/runs/.environment-scan",
                    kwargs["state_dir"],
                )

    def test_explicit_connection_works_without_mdns_and_records_raw_identity(self):
        runner = FakeRunner(
            {
                ("python", "-m", "gnu_radio_hardware.iio", "--discover"): CommandResult(
                    0, '{"contexts":{}}', ""
                ),
                ("python", "-m", "gnu_radio_hardware.iio", "--uri", URI): CommandResult(
                    0, json.dumps({"device": describe(Context(), URI)}), ""
                ),
            }
        )
        scanner = EnvironmentScanner(runner=runner, command_finder=lambda _: None)
        result = scanner.scan(iio_uris=[URI])
        self.assertEqual(1, len(result["devices"]))
        device = result["devices"][0]
        self.assertEqual("IIO-TEST", device["serial"])
        self.assertEqual(URI, device["address"])
        self.assertEqual(["rx", "tx"], device["capabilities"])
        self.assertEqual("verified", device["direction_status"])

    def test_auto_discovery_connects_each_uri_once_and_reports_failures(self):
        runner = FakeRunner(
            {
                ("python", "-m", "gnu_radio_hardware.iio", "--discover"): CommandResult(
                    0, json.dumps({"contexts": {URI: "Test radio"}}), ""
                ),
                ("python", "-m", "gnu_radio_hardware.iio", "--uri", URI): CommandResult(
                    2, '{"error":"OSError","message":"connection refused"}', ""
                ),
            }
        )
        scanner = EnvironmentScanner(runner=runner, command_finder=lambda _: None)
        result = scanner.scan(iio_uris=[URI])
        self.assertEqual([], result["devices"])
        connections = [p for p in result["probes"] if p["name"] == "iio_context"]
        self.assertEqual(1, len(connections))
        self.assertEqual("connection refused", connections[0]["detail"])
        self.assertFalse(connections[0]["success"])

    def test_failed_network_discovery_is_not_reported_as_verified_absence(self):
        runner = FakeRunner(
            {
                ("python", "-m", "gnu_radio_hardware.iio", "--discover"): CommandResult(
                    0, '{"contexts":{}}', "ERROR: Unable to create Avahi client"
                ),
            }
        )
        result = EnvironmentScanner(runner=runner, command_finder=lambda _: None).scan()
        discovery = next(p for p in result["probes"] if p["name"] == "iio")
        self.assertFalse(discovery["success"])
        self.assertIn("Avahi", discovery["diagnostics"])

    def test_non_radio_context_is_connected_without_a_false_sdr_failure(self):
        runner = FakeRunner(
            {
                ("python", "-m", "gnu_radio_hardware.iio", "--discover"): CommandResult(
                    0, '{"contexts":{"local:":"Linux IIO"}}', ""
                ),
                (
                    "python",
                    "-m",
                    "gnu_radio_hardware.iio",
                    "--uri",
                    "local:",
                ): CommandResult(
                    0, '{"context_connected":true,"unsupported":"no AD936x radio"}', ""
                ),
            }
        )
        result = EnvironmentScanner(runner=runner, command_finder=lambda _: None).scan()
        self.assertEqual([], result["devices"])
        connection = next(p for p in result["probes"] if p["name"] == "iio_context")
        self.assertTrue(connection["success"])
        self.assertTrue(connection["context_connected"])
        self.assertEqual("no AD936x radio", connection["detail"])

    def test_connection_probe_does_not_open_an_iio_device_owned_by_runner(self):
        scanner = EnvironmentScanner(
            runner=FakeRunner({}), command_finder=lambda _: None
        )
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "task-a"
            state.mkdir()
            with device_locks(state, [{"backend": "iio"}]):
                result = scanner.scan(state_dir=state, iio_uris=[URI])
        self.assertEqual([], result["devices"])
        self.assertIn("device_busy", [p["error"] for p in result["probes"]])


class InstalledIioGrcTests(unittest.TestCase):
    def test_supported_blocks_round_trip_and_compile_without_opening_hardware(self):
        from gnu_radio_flowgraph_ir import FlowgraphIrRecorder
        from gnu_radio_grc.emitter import GrcEmitter

        from .test_flowgraph_ir import flowgraph_document

        root = Path(__file__).resolve().parents[1]
        catalog = root / ".cache/gnu-radio-blocks/index.json"
        if not catalog.exists() or not shutil.which("grcc"):
            self.skipTest("installed GNU Radio catalog/compiler required")
        index = json.loads(catalog.read_text())
        _, _, environment = configuration()
        environment.update(
            schema_version="gnu-radio-environment/v1",
            snapshot_id="iio-test",
            gnuradio_version="3.10.9.2",
        )
        for block in (
            "iio_fmcomms2_source",
            "iio_pluto_source",
            "iio_fmcomms2_sink",
            "iio_pluto_sink",
        ):
            with self.subTest(block=block), tempfile.TemporaryDirectory() as directory:
                document = flowgraph_document()
                document["provenance"].update(
                    block_snapshot_id=index["snapshot_id"],
                    environment_snapshot_id="iio-test",
                )
                document.update(
                    assets=[],
                    variables=[],
                    hardware_binding={
                        "required": True,
                        "devices": [{"device_id": "iio-test"}],
                    },
                )
                is_rx = block.endswith("source")
                node = {
                    "id": "radio",
                    "block_id": block,
                    "parameters": {
                        "type": {"kind": "catalog_symbol", "value": "fc32"},
                        "uri": {
                            "kind": "literal",
                            "value_type": "string",
                            "value": URI,
                        },
                        "samplerate": {
                            "kind": "literal",
                            "value_type": "integer",
                            "value": 3_000_000,
                        },
                        "frequency": {
                            "kind": "literal",
                            "value_type": "integer",
                            "value": 430_000_000,
                        },
                    },
                }
                if "fmcomms2" in block:
                    node["parameters"]["rx2_en" if is_rx else "tx2_en"] = {
                        "kind": "catalog_symbol",
                        "value": "False",
                    }
                if not is_rx:
                    node["parameters"]["len_tag_key"] = {
                        "kind": "literal",
                        "value_type": "string",
                        "value": "",
                    }
                other = {
                    "id": "null",
                    "block_id": "blocks_null_sink" if is_rx else "blocks_null_source",
                    "parameters": {
                        "type": {"kind": "catalog_symbol", "value": "complex"}
                    },
                }
                document["nodes"] = [node, other]
                for item in document["nodes"]:
                    item["description"] = "Compile-only IIO connection test"
                document["connections"] = [
                    {
                        "from": {"node": "radio" if is_rx else "null", "port": "0"},
                        "to": {"node": "null" if is_rx else "radio", "port": "0"},
                    }
                ]
                ir = FlowgraphIrRecorder().record(document, index, environment)
                self.assertEqual([], hardware_review_issues(ir, index, environment))
                destination = Path(directory) / "iio_test.grc"
                GrcEmitter()._render(ir, "task-1234567890abcdef", destination)
                compiled = subprocess.run(
                    ["grcc", "-o", directory, str(destination)],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                self.assertEqual(
                    0, compiled.returncode, compiled.stdout + compiled.stderr
                )
                self.assertIn(
                    "iio.fmcomms2_",
                    (Path(directory) / "task_1234567890abcdef.py").read_text(),
                )


if __name__ == "__main__":
    unittest.main()
