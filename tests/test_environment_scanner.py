from __future__ import annotations

import unittest
from datetime import datetime, timezone

from gnu_radio_environment import CommandResult, EnvironmentScanner


class FakeRunner:
    def __init__(self, results):
        self.results = results

    def run(self, command, timeout_seconds):
        name = command[0].rsplit("/", 1)[-1]
        return self.results.get((name, *command[1:]), self.results.get(name, CommandResult(None, "", "", "test_probe_unavailable")))


class EnvironmentScannerTests(unittest.TestCase):
    def test_scan_returns_raw_serials_and_combines_audio_directions(self):
        runner = FakeRunner({
            "gnuradio-config-info": CommandResult(0, "3.10.9.2\n", ""),
            "uhd_find_devices": CommandResult(
                0,
                "-- UHD Device 0\n    type: b200\n    product: B210\n    serial: SECRET123\n",
                "",
            ),
            "uhd_usrp_probe": CommandResult(
                0, "| RX Channel: 0\n| RX Channel: 1\n| TX Channel: 0\n| TX Channel: 1\n", "",
            ),
            ("SoapySDRUtil", "--find"): CommandResult(
                0, "Found device 0\n  driver = rtlsdr\n  serial = 000123\n", ""
            ),
            ("SoapySDRUtil", "--probe=driver=rtlsdr,serial=000123"): CommandResult(
                0, "-- Peripheral summary\nChannels: 1 Rx, 0 Tx\n", ""
            ),
            "arecord": CommandResult(
                0,
                "card 0: PCH [HD Audio], device 0: ALC Analog [ALC Analog]\n",
                "",
            ),
            "aplay": CommandResult(
                0,
                "card 0: PCH [HD Audio], device 0: ALC Analog [ALC Analog]\n",
                "",
            ),
        })
        scanner = EnvironmentScanner(
            runner=runner,
            command_finder=lambda command: f"/usr/bin/{command}",
            clock=lambda: datetime(2026, 9, 20, tzinfo=timezone.utc),
        )

        snapshot = scanner.scan()

        self.assertEqual("gnu-radio-environment/v1", snapshot["schema_version"])
        self.assertEqual("3.10.9.2", snapshot["gnuradio_version"])
        self.assertNotIn("serial_fingerprint", str(snapshot))
        uhd = next(device for device in snapshot["devices"] if device["driver"] == "uhd")
        self.assertEqual("SECRET123", uhd["serial"])
        self.assertEqual("uhd", uhd["discovery_backend"])
        self.assertEqual(["rx", "tx"], uhd["capabilities"])
        self.assertEqual({"rx": 2, "tx": 2}, uhd["stream_channels"])
        rtl = next(device for device in snapshot["devices"] if device["driver"] == "rtlsdr")
        self.assertEqual("000123", rtl["serial"])
        self.assertEqual("soapy", rtl["discovery_backend"])
        self.assertEqual(["rx"], rtl["capabilities"])
        self.assertEqual("verified", rtl["direction_status"])
        audio = next(device for device in snapshot["devices"] if device["driver"] == "alsa")
        self.assertEqual(["input", "output"], audio["capabilities"])

    def test_failed_direction_probe_does_not_claim_transmit_support(self):
        scanner = EnvironmentScanner(
            runner=FakeRunner({
                "gnuradio-config-info": CommandResult(0, "3.10.9.2\n", ""),
                "uhd_find_devices": CommandResult(0, "", ""),
                ("SoapySDRUtil", "--find"): CommandResult(
                    0, "Found device 0\n driver = rtlsdr\n serial = 000123\n", ""
                ),
                ("SoapySDRUtil", "--probe=driver=rtlsdr,serial=000123"):
                    CommandResult(1, "", "device busy"),
                "arecord": CommandResult(0, "", ""),
                "aplay": CommandResult(0, "", ""),
            }),
            command_finder=lambda command: f"/usr/bin/{command}",
        )
        snapshot = scanner.scan()
        rtl = snapshot["devices"][0]
        self.assertEqual([], rtl["capabilities"])
        self.assertEqual("unknown", rtl["direction_status"])
        probe = next(p for p in snapshot["probes"] if p["name"] == "soapy_direction")
        self.assertFalse(probe["success"])

    def test_duplicate_serial_is_not_probed_as_first_device(self):
        scanner = EnvironmentScanner(
            runner=FakeRunner({
                "gnuradio-config-info": CommandResult(0, "3.10.9.2\n", ""),
                "uhd_find_devices": CommandResult(0, "", ""),
                ("SoapySDRUtil", "--find"): CommandResult(
                    0, "Found device 0\n driver = rtlsdr\n serial = same\n"
                       "Found device 1\n driver = rtlsdr\n serial = same\n", ""
                ),
                "arecord": CommandResult(0, "", ""),
                "aplay": CommandResult(0, "", ""),
            }),
            command_finder=lambda command: f"/usr/bin/{command}",
        )
        snapshot = scanner.scan()
        self.assertEqual(2, len(snapshot["devices"]))
        self.assertTrue(all(d["direction_status"] == "unknown" for d in snapshot["devices"]))
        self.assertEqual(2, len([p for p in snapshot["probes"] if p["error"] == "unique_serial_required"]))

    def test_soapy_uhd_plugin_uses_soapy_direction_probe(self):
        scanner = EnvironmentScanner(
            runner=FakeRunner({
                "gnuradio-config-info": CommandResult(0, "3.10.9.2\n", ""),
                "uhd_find_devices": CommandResult(0, "", ""),
                ("SoapySDRUtil", "--find"): CommandResult(
                    0, "Found device 0\n driver = uhd\n serial = TEST-ONLY\n", ""
                ),
                ("SoapySDRUtil", "--probe=driver=uhd,serial=TEST-ONLY"):
                    CommandResult(0, "Channels: 1 Rx, 1 Tx\n", ""),
                "arecord": CommandResult(0, "", ""),
                "aplay": CommandResult(0, "", ""),
            }),
            command_finder=lambda command: f"/usr/bin/{command}",
        )
        device = scanner.scan()["devices"][0]
        self.assertEqual("soapy", device["discovery_backend"])
        self.assertEqual(["rx", "tx"], device["capabilities"])

    def test_duplicate_sdr_serials_remain_distinct_for_ambiguity_checks(self):
        output = (
            "Found device 0\n  driver = rtlsdr\n  serial = 000123\n"
            "Found device 1\n  driver = rtlsdr\n  serial = 000123\n"
        )
        devices = EnvironmentScanner._merge_devices(EnvironmentScanner._parse_soapy(output))
        self.assertEqual(2, len(devices))
        self.assertEqual(2, len({d["device_id"] for d in devices}))
        self.assertEqual(["000123", "000123"], [d["serial"] for d in devices])

    def test_missing_probe_is_explicit_and_adds_no_device(self):
        available = {"gnuradio-config-info"}
        scanner = EnvironmentScanner(
            runner=FakeRunner({"gnuradio-config-info": CommandResult(0, "3.10.9.2\n", "")}),
            command_finder=lambda command: f"/usr/bin/{command}" if command in available else None,
        )

        snapshot = scanner.scan()

        self.assertEqual([], snapshot["devices"])
        missing = next(probe for probe in snapshot["probes"] if probe["name"] == "uhd")
        self.assertFalse(missing["available"])
        self.assertEqual("command_not_found", missing["error"])


if __name__ == "__main__":
    unittest.main()
