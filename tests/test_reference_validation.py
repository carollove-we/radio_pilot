from __future__ import annotations

import unittest

from gnu_radio_agent_stage0.reference_validation import ReferenceValidator

from .support import catalog, mutable_record, replace_record


class ReferenceValidationTests(unittest.TestCase):
    def test_unknown_fragment_capability_is_rejected(self) -> None:
        base = catalog()
        record_id = "fragment.audio.conditioning"
        document = mutable_record(base, record_id)
        document["spec"]["nodes"][0]["capability"] = "filter.missing"
        diagnostics = ReferenceValidator().validate(replace_record(base, record_id, document))
        self.assertEqual(["reference.missing"], [item.code for item in diagnostics])


if __name__ == "__main__":
    unittest.main()
