from __future__ import annotations

import unittest

from gnu_radio_agent_stage0.graph_validation import GraphValidator

from .support import catalog, mutable_record, replace_record


class GraphValidationTests(unittest.TestCase):
    def test_cycle_is_rejected(self) -> None:
        base = catalog()
        record_id = "fragment.audio.conditioning"
        document = mutable_record(base, record_id)
        document["spec"]["connections"].append({"from": "resampler.out", "to": "audio_filter.in"})
        diagnostics = GraphValidator().validate(replace_record(base, record_id, document))
        self.assertIn("graph.cycle", [item.code for item in diagnostics])

    def test_incompatible_contract_is_rejected(self) -> None:
        base = catalog()
        record_id = "fragment.audio.conditioning"
        document = mutable_record(base, record_id)
        document["spec"]["nodes"][1]["capability"] = "demod.am.envelope"
        diagnostics = GraphValidator().validate(replace_record(base, record_id, document))
        self.assertIn("graph.contract_mismatch", [item.code for item in diagnostics])

    def test_external_contract_must_match_internal_port(self) -> None:
        base = catalog()
        record_id = "fragment.audio.conditioning"
        document = mutable_record(base, record_id)
        document["spec"]["external_inputs"][0]["dtype"] = "complex64"
        diagnostics = GraphValidator().validate(replace_record(base, record_id, document))
        self.assertIn("graph.external_contract_mismatch", [item.code for item in diagnostics])


if __name__ == "__main__":
    unittest.main()
