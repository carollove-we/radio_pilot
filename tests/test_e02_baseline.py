"""External-noise contracts for the independent E02 evaluator; no SDR access."""

import copy
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tasks/L3/E02/evaluator/e02_evaluate.py"
HAS_DSP = all(importlib.util.find_spec(name) for name in ("numpy", "scipy"))


@unittest.skipUnless(HAS_DSP, "requires the project DSP runtime")
@unittest.skipUnless(SCRIPT.is_file(), "requires the local E02 evaluator under tasks/")
class ExternalBaselineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("e02_baseline_evaluator", SCRIPT)
        cls.evaluator = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.evaluator)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.baseline_path = self.directory / "baseline.json"
        self.monitor_meta = self.directory / "monitor.json"
        self.config = {
            "driver": "rtlsdr",
            "serial": "test-rtl",
            "channel": 0,
            "actual_frequency_hz": 430_000_000.0,
            "actual_sample_rate_hz": 1_000_000.0,
            "actual_tuner_gain_db": 19.7,
            "agc_enabled": False,
            "frequency_correction_ppm": 0.0,
            "settings_applied": {"digital_agc": False, "iq_swap": False},
        }
        self.baseline = {
            "schema": "gnu-radio-l3-e02-rtlsdr-baseline/v1",
            "readback": copy.deepcopy(self.config),
            "recorded_samples": 3_000_000,
            "band_50_150khz": {"integrated_noise_dbfs": -50.0},
            "e02_readiness": {"projected_inband_snr_at_minus15dbfs_db": -100},
        }
        self.monitor = {
            "schema": "gnu-radio-l3-e02-monitor-capture/v1",
            "readback": copy.deepcopy(self.config),
        }

    def load(self):
        self.baseline_path.write_text(json.dumps(self.baseline))
        self.monitor_meta.write_text(json.dumps(self.monitor))
        return self.evaluator.load_noise_baseline(
            self.baseline_path, self.monitor_meta, 1_000_000.0
        )

    def test_uses_measured_band_power_not_projected_readiness(self):
        result = self.load()
        self.assertAlmostEqual(1e-5, result["noise_power"])
        self.assertEqual(1463, result["welch_frames"])
        self.assertEqual([50_000.0, 150_000.0], result["band_hz"])
        self.assertEqual(
            self.evaluator.sha256_file(self.baseline_path), result["sha256"]
        )

    def test_rejects_receiver_configuration_mismatches(self):
        for key, changed in (
            ("driver", "other"),
            ("serial", "other-radio"),
            ("channel", 1),
            ("actual_frequency_hz", 431_000_000.0),
            ("actual_sample_rate_hz", 2_000_000.0),
            ("actual_tuner_gain_db", 8.7),
            ("frequency_correction_ppm", 1.0),
            ("settings_applied", {"digital_agc": True, "iq_swap": False}),
        ):
            with self.subTest(key=key):
                self.monitor["readback"] = {**self.config, key: changed}
                with self.assertRaisesRegex(ValueError, key):
                    self.load()

    def test_rejects_matching_agc_and_missing_readback(self):
        self.baseline["readback"]["agc_enabled"] = True
        self.monitor["readback"]["agc_enabled"] = True
        with self.assertRaisesRegex(ValueError, "AGC disabled"):
            self.load()
        self.baseline.pop("readback")
        with self.assertRaisesRegex(ValueError, "receiver readback"):
            self.load()

    def test_rejects_missing_identity_and_matching_digital_agc(self):
        for config in (self.baseline["readback"], self.monitor["readback"]):
            config["serial"] = ""
        with self.assertRaisesRegex(ValueError, "explicit driver, serial"):
            self.load()
        for config in (self.baseline["readback"], self.monitor["readback"]):
            config["serial"] = self.config["serial"]
            config["settings_applied"]["digital_agc"] = True
        with self.assertRaisesRegex(ValueError, "disable digital AGC"):
            self.load()

    def test_rejects_invalid_noise_power_and_sample_counts(self):
        for value in (None, True, "-50", float("nan"), float("inf"), 10000, -10000):
            with self.subTest(noise=value):
                self.baseline["band_50_150khz"]["integrated_noise_dbfs"] = value
                with self.assertRaises(ValueError):
                    self.load()
        self.baseline["band_50_150khz"]["integrated_noise_dbfs"] = -50
        for count in (None, True, 0, 4095, 4096.5):
            with self.subTest(samples=count):
                self.baseline["recorded_samples"] = count
                with self.assertRaisesRegex(ValueError, "4096"):
                    self.load()

    def test_requires_explicit_valid_baseline_and_metadata(self):
        self.baseline["schema"] = "unknown"
        with self.assertRaisesRegex(ValueError, "--baseline"):
            self.load()
        self.baseline["schema"] = "gnu-radio-l3-e02-rtlsdr-baseline/v1"
        self.monitor["schema"] = "unknown"
        with self.assertRaisesRegex(ValueError, "--monitor-meta"):
            self.load()

    def test_rejects_stale_monitor_metadata_before_scoring(self):
        self.load()
        monitor = self.directory / "monitor.cf32"
        monitor.write_bytes(b"\0" * 800)
        self.monitor["capture"] = {"sha256": "old-capture", "recorded_bytes": 800}
        self.monitor_meta.write_text(json.dumps(self.monitor))
        truth = self.directory / "truth.json"
        truth.write_text(json.dumps({"frozen_evaluation_criteria": {}}))
        with self.assertRaisesRegex(ValueError, "metadata hash/size"):
            self.evaluator.evaluate_e02(
                tx_path=self.directory / "unused.cf32",
                truth_path=truth,
                monitor_path=monitor,
                baseline_path=self.baseline_path,
            )

    def test_monitor_rate_argument_must_match_readback(self):
        self.load()
        with self.assertRaisesRegex(ValueError, "--monitor-fs"):
            self.evaluator.load_noise_baseline(
                self.baseline_path, self.monitor_meta, 2_000_000.0
            )

    def test_noise_bound_accounts_for_independent_baseline_duration(self):
        bound = self.evaluator.post_eof_noise_bound
        short = bound(1e-5, 1e-5, 1, 410, 400, 410)
        long = bound(1e-5, 1e-5, 1000, 410, 400, 410)
        self.assertGreater(short, long)
        self.assertGreater(long, 0)

    def test_cli_requires_baseline_without_starting_measurements(self):
        process = subprocess.run(
            [sys.executable, str(SCRIPT), "score", "--monitor", "unused.cf32"],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        self.assertEqual(2, process.returncode)
        self.assertIn("--baseline", process.stderr)
