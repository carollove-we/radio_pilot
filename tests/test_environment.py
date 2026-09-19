from __future__ import annotations

import argparse
import unittest
from datetime import datetime, timezone

from gnu_radio_agent_stage0.cli import _environment_from_args
from gnu_radio_agent_stage0.contract_validation import ContractValidator
from gnu_radio_agent_stage0.environment import CommandResult, EnvironmentScanner
from gnu_radio_agent_stage0.agent import Stage0InspectionError

from .support import ROOT


class FakeRunner:
    def __init__(self, results: dict[str, CommandResult]):
        self.results = results
        self.commands: list[list[str]] = []

    def run(self, command: list[str], timeout_seconds: float) -> CommandResult:
        self.commands.append(command)
        return self.results[command[0].split("/")[-1]]


class EnvironmentScannerTests(unittest.TestCase):
    def test_scan_detects_modules_and_parses_uhd_and_soapy(self) -> None:
        runner = FakeRunner({
            "gnuradio-config-info": CommandResult(0, "3.10.9.2\n", ""),
            "uhd_find_devices": CommandResult(0, "-- UHD Device 0\nDevice Address:\n    serial: ABC\n    product: B210\n    type: b200\n", ""),
            "SoapySDRUtil": CommandResult(0, "Found device 0\n  driver = rtlsdr\n  label = RTL-SDR\n  serial = XYZ\n", ""),
        })
        scanner = EnvironmentScanner(
            runner=runner,
            command_finder=lambda name: f"/mock/{name}",
            library_finder=lambda name: f"lib{name}.so",
            clock=lambda: datetime(2026, 9, 19, tzinfo=timezone.utc),
        )
        snapshot = scanner.scan()
        self.assertEqual("scanned", snapshot["source"])
        self.assertEqual("3.10.9.2", snapshot["gnuradio_version"])
        self.assertIn({"driver": "uhd", "model": "B210", "serial": "ABC"}, snapshot["devices"])
        self.assertIn({"driver": "rtlsdr", "model": "RTL-SDR", "serial": "XYZ"}, snapshot["devices"])
        self.assertEqual([], ContractValidator(ROOT / "schemas").validate("environment-snapshot.schema.json", snapshot))

    def test_failed_and_missing_probes_fail_closed(self) -> None:
        runner = FakeRunner({
            "gnuradio-config-info": CommandResult(0, "3.10.9.2\n", ""),
            "SoapySDRUtil": CommandResult(-11, "", "[ERROR] crash"),
        })
        scanner = EnvironmentScanner(
            runner=runner,
            command_finder=lambda name: None if name == "uhd_find_devices" else f"/mock/{name}",
            library_finder=lambda name: None,
            clock=lambda: datetime(2026, 9, 19, tzinfo=timezone.utc),
        )
        snapshot = scanner.scan()
        self.assertEqual([], snapshot["devices"])
        probes = {probe["name"]: probe for probe in snapshot["probes"]}
        self.assertEqual("command_not_found", probes["uhd"]["error"])
        self.assertEqual("exit_-11", probes["soapy"]["error"])
        self.assertFalse(probes["soapy"]["success"])

    def test_production_environment_flag_rejects_fixture(self) -> None:
        arguments = argparse.Namespace(environment=str(ROOT / "examples/environment-full.yaml"), fixture_environment=None)
        with self.assertRaises(Stage0InspectionError):
            _environment_from_args(arguments)

    def test_fixture_requires_explicit_flag(self) -> None:
        arguments = argparse.Namespace(environment=None, fixture_environment=str(ROOT / "examples/environment-full.yaml"))
        self.assertEqual("fixture", _environment_from_args(arguments)["source"])


if __name__ == "__main__":
    unittest.main()
