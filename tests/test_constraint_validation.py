from __future__ import annotations

import unittest

from gnu_radio_agent_stage0.constraint_validation import ConstraintValidator

from .support import catalog, mutable_record, replace_record


class ConstraintValidationTests(unittest.TestCase):
    def test_unknown_variable_is_rejected(self) -> None:
        base = catalog()
        record_id = "filter.audio.low_pass"
        document = mutable_record(base, record_id)
        document["spec"]["constraints"] = [{"left": "missing_rate", "op": "gt", "right": 0}]
        diagnostics = ConstraintValidator().validate(replace_record(base, record_id, document))
        self.assertEqual(["constraint.unknown_variable"], [item.code for item in diagnostics])


if __name__ == "__main__":
    unittest.main()
