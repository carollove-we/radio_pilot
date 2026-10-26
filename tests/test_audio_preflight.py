import ctypes as ct
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from gnu_radio_environment.scanner import EnvironmentScanner
from gnu_radio_hardware.audio import query
from gnu_radio_hardware.capabilities import plan
from gnu_radio_hardware.configuration import requests
from gnu_radio_hardware.probe_worker import CHECKS, probe
from gnu_radio_hardware.readback import effective_configuration
from tests.test_hardware import INSTALLED, literal


class AudioPreflightTests(unittest.TestCase):
    def setUp(self):
        self.index = json.loads(INSTALLED.read_text())
        self.env = {
            "devices": EnvironmentScanner._merge_devices(
                EnvironmentScanner._parse_playback_pcms(
                    "default\n    System output\npulse\n"
                )
            )
        }
        self.default = next(d for d in self.env["devices"] if d["address"] == "default")
        self.ir = {
            "variables": [],
            "nodes": [
                {
                    "id": "speaker",
                    "block_id": "audio_sink",
                    "parameters": {
                        "device_name": literal(""),
                        "samp_rate": literal(48000),
                        "num_inputs": literal(2),
                    },
                }
            ],
            "hardware_binding": {
                "required": True,
                "devices": [{"device_id": self.default["device_id"]}],
            },
        }

    def test_default_pcm_and_stereo_are_bound_without_fabricating_serial(self):
        found, errors = requests(self.ir, self.index, self.env)
        self.assertEqual([], errors)
        self.assertEqual("default", found[0]["pcm"])
        self.assertEqual([0, 1], found[0]["channels"])
        self.assertNotIn("serial", found[0])
        self.assertEqual([], found[0]["frequencies_hz"])
        self.assertFalse(
            plan(self.ir, self.index, self.env)["hardware_access_performed"]
        )
        self.ir["nodes"][0]["parameters"]["device_name"] = literal("hw:99,0")
        self.assertIn(
            "IR-bound", requests(self.ir, self.index, self.env)[1][0]["message"]
        )

    def test_generic_soapy_uses_catalog_driver_and_exact_serial(self):
        device = {
            "device_id": "rtl",
            "kind": "sdr",
            "driver": "rtlsdr",
            "serial": "TEST-ONLY",
            "direction_status": "verified",
            "capabilities": ["rx"],
        }
        self.env["devices"] = [device]
        self.ir["hardware_binding"]["devices"] = [{"device_id": "rtl"}]
        self.ir["nodes"] = [
            {
                "id": "radio",
                "block_id": "soapy_source",
                "parameters": {
                    "devname": {"kind": "catalog_symbol", "value": "rtlsdr"},
                    "dev_args": literal("serial=TEST-ONLY"),
                    "samp_rate": literal(2.048e6),
                    "center_freq0": literal(93.5e6),
                },
            }
        ]
        found, errors = requests(self.ir, self.index, self.env)
        self.assertFalse(errors, errors)
        self.assertEqual(
            {"driver": "rtlsdr", "serial": "TEST-ONLY"}, found[0]["selectors"]
        )
        self.ir["nodes"][0]["parameters"]["devname"]["value"] = "custom"
        self.ir["nodes"][0]["parameters"]["dev"] = literal("driver=rtlsdr,serial=OTHER")
        self.assertIn(
            "conflicting", requests(self.ir, self.index, self.env)[1][0]["message"]
        )

    def api(self, *, rate=0, channels=0, opened=0):
        def pointer(target, value):
            ct.cast(target, ct.POINTER(ct.c_void_p))[0] = ct.c_void_p(value)
            return 0

        return SimpleNamespace(
            snd_pcm_open=MagicMock(
                side_effect=lambda ptr, *_: opened if opened < 0 else pointer(ptr, 1)
            ),
            snd_pcm_close=MagicMock(return_value=0),
            snd_pcm_hw_params_malloc=MagicMock(side_effect=lambda ptr: pointer(ptr, 2)),
            snd_pcm_hw_params_free=MagicMock(),
            snd_pcm_hw_params_any=MagicMock(return_value=0),
            snd_pcm_hw_params_set_channels=MagicMock(return_value=channels),
            snd_pcm_hw_params_test_rate=MagicMock(return_value=rate),
            snd_strerror=MagicMock(return_value=b"access denied"),
        )

    def run_query(self, api):
        request = requests(self.ir, self.index, self.env)[0][0]
        checks = {}
        with (
            patch(
                "gnu_radio_hardware.audio.ctypes.util.find_library", return_value="alsa"
            ),
            patch("gnu_radio_hardware.audio.ct.CDLL", return_value=api),
        ):
            query(
                request, lambda key, ok, evidence: checks.update({key: (ok, evidence)})
            )
        return checks

    def test_pcm_query_checks_joint_rate_channels_and_closes_without_playback(self):
        api = self.api(rate=-22)
        checks = self.run_query(api)
        self.assertTrue(checks["channel_supported"][0])
        self.assertFalse(checks["sample_rate_supported"][0])
        self.assertFalse(checks["frequency_supported"][1]["applicable"])
        api.snd_pcm_open.assert_called_once()
        self.assertEqual((b"default", 0, 1), api.snd_pcm_open.call_args.args[1:])
        api.snd_pcm_hw_params_set_channels.assert_called_once()
        api.snd_pcm_close.assert_called_once()
        api.snd_pcm_hw_params_free.assert_called_once()
        api = self.api(channels=-22)
        self.assertFalse(self.run_query(api)["channel_supported"][0])
        api.snd_pcm_hw_params_test_rate.assert_not_called()
        with self.assertRaises(PermissionError):
            self.run_query(self.api(opened=-13))

    def test_audio_checks_join_all_seven_checks_and_runtime_has_no_rf_getters(self):
        from gnuradio import gr

        request = requests(self.ir, self.index, self.env)[0][0]
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "graph.py"
            source.write_text('raise AssertionError("preflight must not execute")')
            r = {
                "device": request,
                "modules": ["audio"],
                "python_path": str(source),
                "gui": False,
                "inputs": [],
                "outputs": [],
                "gnuradio_version": gr.version(),
            }

            def fake_query(_, mark):
                for key in CHECKS:
                    if key != "runtime_environment_ready":
                        mark(key, True, "test-only PCM capability")

            with patch("gnu_radio_hardware.audio.query", side_effect=fake_query):
                self.assertTrue(all(c["status"] == "passed" for c in probe(r).values()))
        observed = effective_configuration(SimpleNamespace(speaker=object()), [request])
        self.assertEqual("default", observed[0]["pcm"])
        self.assertNotIn("frequency_hz", observed[0])
