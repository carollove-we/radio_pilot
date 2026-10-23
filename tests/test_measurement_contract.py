import tempfile
import unittest
from pathlib import Path

from gnu_radio_dsp_experiment.design import validate_predictions
from gnu_radio_simulation.observations import raw_metrics as _raw_metrics


class MeasurementContractTests(unittest.TestCase):
    def test_raw_capture_cannot_claim_an_observed_sample_rate(self):
        document = {
            "simulation_plan": {
                "assets": [{"id": "out", "path": "/tmp/output.cf32"}],
                "predictions": [{"asset_id": "out", "metric": "sample_rate_hz"}],
            }
        }
        with self.assertRaisesRegex(ValueError, "not measurable"):
            validate_predictions(document)

    def test_complex_rms_uses_magnitude_energy_and_mean_uses_real_part(self):
        import numpy as np

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "iq.cf32"
            np.array([1 + 2j, -1 - 2j], dtype="<c8").tofile(path)
            metrics = _raw_metrics(path)
        self.assertAlmostEqual(5**0.5, metrics["rms_amplitude"])
        self.assertEqual(0, metrics["mean_amplitude"])
        self.assertNotIn("sample_rate_hz", metrics)
