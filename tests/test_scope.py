from __future__ import annotations

import unittest

from .support import catalog, environment, judge


class ScopeJudgeTests(unittest.TestCase):
    def test_missing_center_frequency_requests_one_question(self) -> None:
        request = {
            "scenario_candidates": [{"scenario": "scenario.usrp.wbfm_receiver", "confidence": 0.93, "rationale": "test"}],
            "parameters": {},
            "environment": environment("gr-uhd", "gr-analog", "gr-blocks", "gr-filter", "gr-audio", devices=[{"driver": "uhd"}]),
        }
        decision = judge().decide(request)
        self.assertEqual("need_more_information", decision["status"])
        self.assertEqual(["center_frequency"], decision["missing_parameters"])
        self.assertEqual(1, len(decision["questions"]))

    def test_valid_hardware_receiver_is_supported_and_deterministic(self) -> None:
        request = {
            "scenario_candidates": [{"scenario": "scenario.usrp.wbfm_receiver", "confidence": 0.93, "rationale": "test"}],
            "parameters": {"center_frequency": {"value": 99_300_000, "unit": "Hz"}},
            "environment": environment("gr-uhd", "gr-analog", "gr-blocks", "gr-filter", "gr-audio", devices=[{"driver": "uhd"}]),
        }
        service = judge()
        first = service.decide(request)
        self.assertEqual("supported", first["status"])
        self.assertEqual(first, service.decide(request))

    def test_out_of_range_parameter_is_rejected(self) -> None:
        request = {
            "scenario_candidates": [{"scenario": "scenario.usrp.wbfm_receiver", "confidence": 1.0, "rationale": "test"}],
            "parameters": {"center_frequency": {"value": 1, "unit": "Hz"}},
            "environment": environment(),
        }
        decision = judge().decide(request)
        self.assertEqual("invalid_parameter", decision["reason_code"])

    def test_unknown_scenario_cannot_bypass_whitelist(self) -> None:
        request = {"scenario_candidates": [{"scenario": "scenario.radio.transmit", "confidence": 1.0, "rationale": "test"}], "parameters": {}, "environment": environment()}
        self.assertEqual("not_whitelisted", judge().decide(request)["reason_code"])

    def test_missing_hardware_offers_whitelisted_file_alternative(self) -> None:
        request = {
            "scenario_candidates": [{"scenario": "scenario.usrp.wbfm_receiver", "confidence": 1.0, "rationale": "test"}],
            "parameters": {"center_frequency": {"value": 99_300_000, "unit": "Hz"}},
            "environment": environment("gr-uhd", "gr-analog", "gr-blocks", "gr-filter", "gr-audio"),
        }
        decision = judge().decide(request)
        self.assertEqual("missing_hardware", decision["reason_code"])
        self.assertEqual(["scenario.file.wbfm_iq_decode"], decision["alternatives"])

    def test_scanned_hardware_requires_successful_probe_evidence(self) -> None:
        scanned = environment("gr-uhd", "gr-analog", "gr-blocks", "gr-filter", "gr-audio", devices=[{"driver": "uhd"}])
        scanned["source"] = "scanned"
        scanned["probes"] = [{
            "name": "uhd", "command": ["uhd_find_devices"], "available": False,
            "success": False, "return_code": None, "device_count": 0,
            "error": "command_not_found",
        }]
        request = {
            "scenario_candidates": [{"scenario": "scenario.usrp.wbfm_receiver", "confidence": 1.0, "rationale": "test"}],
            "parameters": {"center_frequency": {"value": 99_300_000, "unit": "Hz"}},
            "environment": scanned,
        }
        self.assertEqual("missing_hardware", judge().decide(request)["reason_code"])

    def test_valid_whitelisted_composition_is_supported(self) -> None:
        request = {
            "scenario_candidates": [],
            "composition": {"operation": "file_processing", "pipeline": ["source.file.wav", "fragment.audio.conditioning", "sink.file.wav"]},
            "parameters": {},
            "environment": environment("gr-blocks", "gr-filter"),
        }
        decision = judge().decide(request)
        self.assertEqual("supported", decision["status"])
        self.assertIsNone(decision["matched_scenario"])

    def test_untrusted_request_cannot_self_approve_transmission(self) -> None:
        request = {
            "scenario_candidates": [],
            "composition": {"operation": "transmit", "pipeline": ["source.file.wav", "fragment.audio.conditioning", "sink.file.wav"]},
            "parameters": {},
            "environment": environment("gr-blocks", "gr-filter"),
        }
        self.assertEqual("approval_required", judge().decide(request)["reason_code"])
        approved = judge().decide(request, frozenset({"transmit"}))
        self.assertEqual("operation_not_represented", approved["reason_code"])


if __name__ == "__main__":
    unittest.main()
