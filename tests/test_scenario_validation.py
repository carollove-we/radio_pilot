from __future__ import annotations

import unittest

from gnu_radio_agent_stage0.scenario_validation import ScenarioValidator

from .support import catalog, mutable_record, replace_record


class ScenarioValidationTests(unittest.TestCase):
    def test_committed_scenarios_are_composable(self) -> None:
        self.assertEqual([], ScenarioValidator().validate(catalog()))

    def test_required_parameter_needs_definition(self) -> None:
        base = catalog()
        record_id = "scenario.file.am_iq_to_wav"
        document = mutable_record(base, record_id)
        del document["spec"]["parameters"]["sample_rate"]
        diagnostics = ScenarioValidator().validate(replace_record(base, record_id, document))
        self.assertIn("scenario.parameter_missing_definition", [item.code for item in diagnostics])


if __name__ == "__main__":
    unittest.main()
