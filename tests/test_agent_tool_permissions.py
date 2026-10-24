import json
import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


class AgentToolPermissionsTests(unittest.TestCase):
    def test_allowlists_and_assigned_tools_exist_and_recovery_is_callable(self):
        from gnu_radio_review.evidence import EvidenceError
        from gnu_radio_review.planner_stage import STAGES

        definitions = json.loads(
            (
                ROOT
                / "src/gnu_radio_artifact_schema/schemas/agent-tools-v1.schema.json"
            ).read_text()
        )["$defs"]
        exports = set()
        for path in (ROOT / ".opencode/tools").glob("*.ts"):
            exports.update(re.findall(r'jsonTool\(\s*"([^"]+)"', path.read_text()))
        policies = {}
        for name in ("gnu-radio-block-planner", "simulation-analyst", "dsp-reviewer"):
            document = (ROOT / ".opencode/agents" / (name + ".md")).read_text()
            policy = yaml.safe_load(document.split("---")[1])["permission"]
            policies[name] = policy
            self.assertEqual("deny", policy["*"])
            for tool, verdict in policy.items():
                if verdict == "allow" and tool.startswith("gnu-radio-"):
                    self.assertIn(tool, definitions)
                    self.assertIn(tool, exports)
            recovery = EvidenceError("missing evidence").details["recover_with"]
            self.assertEqual("allow", policy[recovery])
        for stage, (role, scope, submit, result, *_) in STAGES.items():
            if stage in {"core_selection", "core_review"}:
                continue  # Legacy readers remain supported; core tools are no longer exported.
            self.assertEqual("allow", policies[role][submit])
            self.assertIn(submit, exports)
        execution = "gnu-radio-dsp-experiment_execute"
        self.assertEqual("allow", policies["simulation-analyst"][execution])
        for role in ("gnu-radio-block-planner", "dsp-reviewer"):
            self.assertEqual("deny", policies[role].get(execution, policies[role]["*"]))
        for name in (
            "bash",
            "read",
            "edit",
            "gnu-radio-grc_generate",
            "gnu-radio-simulation_run",
        ):
            self.assertTrue(
                all(
                    policy.get(name, policy["*"]) == "deny"
                    for policy in policies.values()
                )
            )
