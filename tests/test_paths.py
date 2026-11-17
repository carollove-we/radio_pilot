import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gnu_radio_flowgraph_ir import FlowgraphIrRecorder
from gnu_radio_flowgraph_ir.paths import absolute_path, capture_path, project_python, relative_path
from gnu_radio_grc.emitter import GrcEmitter

from .test_dynamic_ports import edge, graph, node, symbol
from .test_flowgraph_ir import ENVIRONMENT
from .test_grc import _installed_grc_matches_fixture


class ProjectPathTests(unittest.TestCase):
    def test_python_requires_the_project_venv_and_preserves_its_entry_point(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"GRA_ROOT": directory}):
            venv = Path(directory) / ".venv"
            with self.assertRaisesRegex(FileNotFoundError, "Run make sync"):
                project_python()
            python = venv / "bin/python"
            python.parent.mkdir(parents=True)
            python.symlink_to(sys._base_executable)
            (venv / "pyvenv.cfg").write_text(f"home = {python.resolve().parent}\n")
            self.assertEqual(str(python), project_python())

    def test_one_project_base_independent_of_working_directory(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"GRA_ROOT": directory}):
            root = Path(directory)
            self.assertEqual(root / "outputs/result.f32", absolute_path("outputs/result.f32"))
            self.assertEqual("outputs/result.f32", relative_path(root / "outputs/result.f32"))
            with self.assertRaisesRegex(ValueError, r"\.\."):
                absolute_path("outputs/../../outside")
            self.assertEqual(Path("captures/out.f32"), capture_path("captures/out.f32"))
            self.assertEqual(Path("old.wav"), capture_path("/tmp/old.wav"))
            for invalid in ("/etc/out", "../out", "."):
                with self.assertRaises(ValueError):
                    capture_path(invalid)

    @unittest.skipUnless(_installed_grc_matches_fixture(), "requires GNU Radio/GRC")
    def test_relative_assets_generate_compile_and_run_from_another_cwd(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"GRA_ROOT": directory}):
            root = Path(directory)
            (root / "outputs").mkdir()
            document, index = graph([
                node("source", "blocks_vector_source_x", type=symbol("float"), repeat=symbol("False"),
                     vector={"kind": "literal", "value_type": "number_array", "value": [1, -2, 0.5, 4]}),
                node("sink", "blocks_file_sink", type=symbol("float"), file={"kind": "asset_ref", "asset_id": "result"}),
            ], [edge("source", "sink")])
            document["assets"] = [{"id": "result", "kind": "file", "direction": "output", "path": "outputs/result.f32"}]
            artifact = FlowgraphIrRecorder().record(document, index, ENVIRONMENT)
            task = "task-0000000000000000"
            emitted = GrcEmitter().emit(artifact, task, Path("generated") / (task + ".grc"))
            self.assertEqual("generated/" + task + ".grc", emitted["grc_output"])
            foreign = root / "other-cwd"
            foreign.mkdir()
            compiled = subprocess.run(["grcc", "-o", str(foreign), str(absolute_path(emitted["grc_output"]))], cwd=foreign, capture_output=True, text=True, timeout=30)
            self.assertEqual(0, compiled.returncode, compiled.stdout + compiled.stderr)
            ran = subprocess.run([sys.executable, str(foreign / "task_0000000000000000.py")], cwd=foreign, capture_output=True, text=True, timeout=10)
            self.assertEqual(0, ran.returncode, ran.stderr)
            self.assertEqual((1, -2, 0.5, 4), struct.unpack("<4f", (root / "outputs/result.f32").read_bytes()))
            self.assertFalse((foreign / "outputs/result.f32").exists())
