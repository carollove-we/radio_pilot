import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from gnu_radio_compile import GrcCompiler
from .test_simulation import _fixture, _installed_grc


@unittest.skipUnless(_installed_grc(), "requires installed GNU Radio")
class CompileEvidenceTests(unittest.TestCase):
    def test_layout_changes_keep_executable_identity_but_topology_changes_fail(self):
        with tempfile.TemporaryDirectory() as folder:
            fixture, grc = _fixture(Path(folder))
            compiler = fixture._compiler()
            document = yaml.safe_load(grc.read_text())
            document["blocks"][0]["states"]["coordinate"] = [100, 200]
            grc.write_text(yaml.safe_dump(document))
            self.assertTrue(compiler._prepare()["grc_hash"])
            document["blocks"][0]["id"] = "blocks_vector_source_x"
            grc.write_text(yaml.safe_dump(document))
            with self.assertRaisesRegex(ValueError, "executable content"):
                compiler._prepare()

    def test_failed_compilation_publishes_diagnostics_without_python(self):
        with tempfile.TemporaryDirectory() as folder:
            fixture, _ = _fixture(Path(folder))
            compiler = fixture._compiler()
            failed = {
                "exit_code": 1,
                "timed_out": False,
                "stdout": "",
                "stderr": "GRC diagnostic\n",
                "log_truncated": False,
            }
            with patch.object(GrcCompiler, "command", return_value=failed):
                result = compiler.run()
            self.assertEqual("compile_failed", compiler.get()["outcome"])
            self.assertIsNone(result["python_path"])
            self.assertIn("GRC diagnostic", Path(result["stage"]["log"]).read_text())
