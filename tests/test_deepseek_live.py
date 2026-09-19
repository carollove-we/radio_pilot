from __future__ import annotations

import os
import unittest

import yaml

from gnu_radio_agent_stage0.agent import Stage0Agent
from gnu_radio_agent_stage0.deepseek import DeepSeekChatClient, DeepSeekConfig
from gnu_radio_agent_stage0.intent import DeepSeekIntentAnalyzer

from .support import ROOT, catalog, judge


LIVE = bool(os.environ.get("DEEPSEEK_API_KEY")) and os.environ.get("RUN_DEEPSEEK_LIVE_TESTS") == "1"


@unittest.skipUnless(LIVE, "set DEEPSEEK_API_KEY and RUN_DEEPSEEK_LIVE_TESTS=1 to run paid live API test")
class DeepSeekLiveTests(unittest.TestCase):
    def test_real_api_full_flow(self) -> None:
        base = catalog()
        analyzer = DeepSeekIntentAnalyzer(DeepSeekChatClient(DeepSeekConfig.from_env()), base, ROOT / "schemas")
        agent = Stage0Agent(analyzer, base, judge(base), ROOT / "schemas")
        environment = yaml.safe_load((ROOT / "examples/environment-full.yaml").read_text(encoding="utf-8"))
        report = agent.inspect("做一个无需硬件的 AM 调制解调仿真环回", environment)
        self.assertEqual("scenario.simulation.am_loopback", report["proposal"]["scenario_candidates"][0]["scenario"])
        self.assertEqual("supported", report["decision"]["status"])


if __name__ == "__main__":
    unittest.main()
