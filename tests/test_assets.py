from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest

from .support import ROOT, catalog


class AssetTests(unittest.TestCase):
    def test_each_scenario_has_prompts_expected_and_reference_graph(self) -> None:
        for record in catalog().by_kind("Scenario"):
            with self.subTest(scenario=record.id):
                self.assertGreaterEqual(len(record.document["spec"]["utterances"]), 5)
                directory = record.source.parent
                expected = json.loads((directory / "expected.json").read_text(encoding="utf-8"))
                self.assertEqual(record.id, expected["matched_scenario"])
                self.assertTrue((directory / "gnuradio-3.10.9.2/simulation.grc").is_file())
                self.assertTrue((directory / "gnuradio-3.10.9.2/README.md").is_file())

    @unittest.skipUnless(shutil.which("grcc"), "GNU Radio compiler not installed")
    def test_reference_graphs_compile_with_local_grcc(self) -> None:
        with tempfile.TemporaryDirectory(prefix="gra-grcc-") as output:
            for graph in sorted((ROOT / "catalog/scenarios").glob("*/gnuradio-3.10.9.2/simulation.grc")):
                with self.subTest(graph=graph):
                    subprocess.run(["grcc", "-o", output, str(graph)], check=True, capture_output=True, text=True)


if __name__ == "__main__":
    unittest.main()
