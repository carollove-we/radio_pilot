from __future__ import annotations

import unittest
from datetime import datetime, timezone

from gnu_radio_environment import CommandResult, EnvironmentScanner


class FakeRunner:
    def __init__(self, results):
        self.results = results

    def run(self, command, timeout_seconds):
        return self.results[command[0].rsplit("/", 1)[-1]]


class EnvironmentScannerTests(unittest.TestCase):
    def test_scan_fingerprints_serials_and_combines_audio_directions(self):
        runner = FakeRunner({
            "gnuradio-config-info": CommandResult(0, "3.10.9.2\n", ""),
            "uhd_find_devices": CommandResult(
                0,
                "-- UHD Device 0\n    type: b200\n    product: B210\n    serial: SECRET123\n",
                "",
            ),
            "SoapySDRUtil": CommandResult(0, "No devices found!\n", ""),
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
        self.assertNotIn("SECRET123", str(snapshot))
        sdr = next(device for device in snapshot["devices"] if device["kind"] == "sdr")
        self.assertEqual("uhd", sdr["driver"])
        self.assertEqual(12, len(sdr["serial_fingerprint"]))
        audio = next(device for device in snapshot["devices"] if device["driver"] == "alsa")
        self.assertEqual(["input", "output"], audio["capabilities"])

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
