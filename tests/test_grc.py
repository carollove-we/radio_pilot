from __future__ import annotations

import ast
import copy
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from gnu_radio_flowgraph_ir import FlowgraphIrRecorder
from gnu_radio_flowgraph_ir.current import write_pointer
from gnu_radio_grc.cli import main as grc_main
from gnu_radio_grc.emitter import GrcEmitter
from gnu_radio_review import (
    DspReviewRecorder,
    ReviewContextBuilder,
    ReviewerClearanceRecorder,
)
from gnu_radio_review.task_spec import TaskSpecStore

from .test_flowgraph_ir import BLOCK_INDEX, ENVIRONMENT, flowgraph_document
from .test_review import review_document

GRC_SESSION_ID = "test-grc-session"
GRC_TASK_ID = TaskSpecStore.task_id_for_session(GRC_SESSION_ID)


def _installed_grc_matches_fixture() -> bool:
    try:
        from gnuradio import gr
        from gnuradio.grc.core.platform import Platform  # noqa: F401
    except ImportError:
        return False
    return gr.version() == ENVIRONMENT["gnuradio_version"]


def _cleared_state(
    root: Path, session_id: str = GRC_SESSION_ID,
) -> tuple[Path, dict, dict]:
    task_id = TaskSpecStore.task_id_for_session(session_id)
    state = root / task_id
    (state / "flowgraphs").mkdir(parents=True)
    (state / "reviews").mkdir()
    task_spec = TaskSpecStore().record(state, session_id, [{
        "message_id": "msg-grc-user-1",
        "text": "Read a complex IQ file, calculate magnitude, and write a WAV file.",
    }])
    ir = FlowgraphIrRecorder().record(flowgraph_document(), BLOCK_INDEX, ENVIRONMENT)
    active = {"schema_version": "active-ir/v1",
              "flowgraph_ir_id": ir["artifact"]["ir_id"], "epoch": 1}
    write_pointer(state / "flowgraph-ir.json", ir)
    write_pointer(state / "active-ir.json", active)
    draft = review_document(ir["artifact"]["ir_id"])
    draft["verdict"] = "plausible"
    context = ReviewContextBuilder().build(
        ir, BLOCK_INDEX, ENVIRONMENT, task_spec, active,
    )
    for field in ("task_spec_id", "active_ir_epoch", "review_state_id"):
        draft[field] = context[field]
    review = DspReviewRecorder().record(
        draft, ir, BLOCK_INDEX, ENVIRONMENT, task_spec, active,
    )
    clearance = ReviewerClearanceRecorder().record(
        ir, review, BLOCK_INDEX, ENVIRONMENT, task_spec, active,
    )
    for file, value in (
        (root / "index.json", BLOCK_INDEX),
        (root / "environment.json", ENVIRONMENT),
        (state / "reviewer-clearance.json", clearance),
        (state / "flowgraphs" / f"{ir['artifact']['ir_id']}.json", ir),
        (state / "reviews" / f"{review['artifact']['review_id']}.json", review),
    ):
        file.write_text(json.dumps(value), encoding="utf-8")
    return state, ir, clearance


class GrcValueTests(unittest.TestCase):
    def test_gui_hint_is_layout_data_not_a_quoted_python_string(self):
        for value, expected in [('', ''), (None, ''), ('0,0,1,1', '0,0,1,1')]:
            self.assertEqual(expected, GrcEmitter._binding(
                {'kind': 'literal', 'value': value}, {}, {}, 'gui_hint'))
        with self.assertRaises(ValueError):
            GrcEmitter._binding({'kind': 'literal', 'value': "__import__('os')"}, {}, {}, 'gui_hint')
    def test_asset_home_path_is_expanded_before_generation(self):
        self.assertEqual(repr(os.path.expanduser('~/outout.wav')), GrcEmitter._binding(
            {'kind': 'asset_ref', 'asset_id': 'out'}, {'out': {'path': '~/outout.wav'}}, {},
        ))

    def test_typed_bindings_do_not_inject_unquoted_file_paths(self):
        lower = GrcEmitter()._binding
        self.assertEqual("'sample_rate'", lower(
            {"kind": "literal", "value": "sample_rate"}, {}, {}
        ))
        self.assertEqual("sample_rate", lower(
            {"kind": "variable_ref", "variable_id": "sample_rate"}, {},
            {"sample_rate": {"value": 48000}}
        ))
        self.assertEqual("'/tmp/with space/iq.dat'", lower(
            {"kind": "asset_ref", "asset_id": "iq"},
            {"iq": {"path": "/tmp/with space/iq.dat"}}, {}
        ))
        self.assertEqual("FORMAT_WAV", lower(
            {"kind": "catalog_symbol", "value": "FORMAT_WAV"}, {}, {}
        ))


@unittest.skipUnless(_installed_grc_matches_fixture(), "requires GNU Radio 3.10.9.2 GRC")
class GrcIntegrationTests(unittest.TestCase):
    def test_float_to_complex_labelled_inputs_use_numeric_grc_ports(self):
        ir = FlowgraphIrRecorder().record(flowgraph_document(), BLOCK_INDEX, ENVIRONMENT)
        ir['nodes'][0]['parameters']['type'] = {'kind': 'catalog_symbol', 'value': 'float'}
        ir['nodes'].append({'id': 'to_complex', 'block_id': 'blocks_float_to_complex',
                            'parameters': {'vlen': {'kind': 'literal', 'value': 1}}})
        ir['connections'][0] = {'from': {'node': 'source', 'port': '0'},
                                 'to': {'node': 'to_complex', 'port': '0'}}
        ir['connections'].extend([
            {'from': {'node': 'source', 'port': '0'}, 'to': {'node': 'to_complex', 'port': '1'}},
            {'from': {'node': 'to_complex', 'port': '0'}, 'to': {'node': 'envelope', 'port': '0'}},
        ])
        GrcEmitter().build(ir, GRC_TASK_ID)

    @staticmethod
    def _run(state: Path, root: Path, *extra: str) -> tuple[int, dict]:
        output = io.StringIO()
        errors = io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            code = grc_main([
                "--state-dir", str(state),
                "--task-id", state.name,
                "--index", str(root / "index.json"),
                "--environment", str(root / "environment.json"),
                *extra,
            ])
        return code, json.loads(output.getvalue() if code == 0 else errors.getvalue())

    def test_clearance_generates_reloadable_grc_and_grcc_compiles(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state, ir, clearance = _cleared_state(root)
            code, receipt = self._run(state, root)
            self.assertEqual(0, code, receipt)
            self.assertEqual("grc_generated_uncompiled", receipt["status"])
            self.assertEqual(ir["artifact"]["ir_id"], receipt["flowgraph_ir_id"])
            self.assertEqual(state.name, receipt["task_id"])
            self.assertEqual(clearance["artifact"]["clearance_id"], receipt["clearance_id"])
            self.assertEqual("no_gui", receipt["generate_options"])
            grc_file = Path(receipt["grc_output"])
            self.assertEqual(
                state / "generated" / ir["artifact"]["ir_id"] / f"{state.name}.grc",
                grc_file,
            )
            self.assertTrue(grc_file.exists())
            self.assertIn("grcc_compilation", receipt["not_checked"])

            from gnuradio import gr
            from gnuradio.grc.core.platform import Platform

            platform = Platform(
                name="GRC round-trip test",
                prefs=gr.prefs(),
                version=gr.version(),
                version_parts=(gr.major_version(), gr.api_version(), gr.minor_version()),
            )
            parsed = platform.parse_flow_graph(str(grc_file))
            self.assertEqual(4, len(parsed["blocks"]))
            self.assertFalse(any(block["id"] == "parameter" for block in parsed["blocks"]))
            sink, = [block for block in parsed["blocks"] if block["name"] == "sink"]
            output_asset, = [asset for asset in ir["assets"] if asset["id"] == "wav_output"]
            self.assertEqual(output_asset["path"], ast.literal_eval(sink["parameters"]["file"]))
            self.assertEqual(2, len(parsed["connections"]))
            self.assertEqual("no_gui", parsed["options"]["parameters"]["generate_options"])
            self.assertEqual(state.name.replace("-", "_"), parsed["options"]["parameters"]["id"])

            repeat_code, repeat = self._run(state, root)
            self.assertEqual(0, repeat_code, repeat)
            self.assertEqual(receipt["grc_sha256"], repeat["grc_sha256"])

            if shutil.which("grcc"):
                compiled = subprocess.run(
                    ["grcc", "-o", str(root), str(grc_file)],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                self.assertEqual(0, compiled.returncode, compiled.stdout + compiled.stderr)
                self.assertTrue((root / f"{state.name.replace('-', '_')}.py").exists())

    def test_qt_sink_generates_qt_gui_grc_and_compiles(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ir = FlowgraphIrRecorder().record(flowgraph_document(), BLOCK_INDEX, ENVIRONMENT)
            ir["nodes"].append({
                "id": "spectrum",
                "block_id": "qtgui_freq_sink_x",
                "role": "spectrum display",
                "parameters": {
                    "type": {"kind": "catalog_symbol", "value": "complex"},
                    "bw": {"kind": "variable_ref", "variable_id": "audio_rate"},
                    "gui_hint": {"kind": "literal", "value_type": "string", "value": ""},
                },
            })
            ir["connections"].append({
                "from": {"node": "source", "port": "0"},
                "to": {"node": "spectrum", "port": "0"},
            })
            output = root / "task-aaaaaaaaaaaaaaaa.grc"
            receipt = GrcEmitter().emit(ir, "task-aaaaaaaaaaaaaaaa", output)
            self.assertEqual("qt_gui", receipt["generate_options"])

            from gnuradio import gr
            from gnuradio.grc.core.platform import Platform

            platform = Platform(
                name="GRC QT generation test",
                prefs=gr.prefs(),
                version=gr.version(),
                version_parts=(gr.major_version(), gr.api_version(), gr.minor_version()),
            )
            parsed = platform.parse_flow_graph(str(output))
            self.assertEqual("qt_gui", parsed["options"]["parameters"]["generate_options"])
            if shutil.which("grcc"):
                compiled = subprocess.run(
                    ["grcc", "-o", str(root), str(output)],
                    capture_output=True, text=True, timeout=30, check=False,
                )
                self.assertEqual(0, compiled.returncode, compiled.stdout + compiled.stderr)
                python = (root / "task_aaaaaaaaaaaaaaaa.py").read_text(encoding="utf-8")
                self.assertIn("from PyQt5 import Qt", python)

    def test_rejects_tampered_clearance_without_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state, ir, clearance = _cleared_state(root)
            tampered = copy.deepcopy(clearance)
            tampered["flowgraph_ir_id"] = "flowgraph-ir-0000000000000000"
            (state / "reviewer-clearance.json").write_text(
                json.dumps(tampered), encoding="utf-8"
            )
            code, result = self._run(state, root)
            self.assertEqual(2, code)
            self.assertIn("approved IR is stale", result["message"])
            self.assertFalse((state / "generated" / ir["artifact"]["ir_id"] / f"{state.name}.grc").exists())

    def test_rejects_tampered_current_ir_without_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state, ir, _ = _cleared_state(root)
            (state / "flowgraph-ir.json").write_text(
                json.dumps({"not": "the approved IR"}), encoding="utf-8",
            )
            code, result = self._run(state, root)
            self.assertEqual(2, code)
            self.assertIn("current flowgraph pointer disagree", result["message"])
            self.assertFalse((state / "generated" / ir["artifact"]["ir_id"] / f"{state.name}.grc").exists())

    def test_emitter_rejects_installed_version_or_port_mismatch(self):
        ir = FlowgraphIrRecorder().record(flowgraph_document(), BLOCK_INDEX, ENVIRONMENT)
        wrong_version = copy.deepcopy(ir)
        wrong_version["target"]["gnuradio_version"] = "0.0.0"
        with self.assertRaisesRegex(ValueError, "installed GRC"):
            GrcEmitter().build(wrong_version, "task-aaaaaaaaaaaaaaaa")

        wrong_port = copy.deepcopy(ir)
        wrong_port["connections"][0]["from"]["port"] = "99"
        with self.assertRaisesRegex(ValueError, "no active port"):
            GrcEmitter().build(wrong_port, "task-aaaaaaaaaaaaaaaa")

    def test_same_ir_in_two_conversations_has_distinct_grc_names(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first, first_ir, _ = _cleared_state(root, "test-grc-first-session")
            second, second_ir, _ = _cleared_state(root, "test-grc-second-session")
            first_code, first_receipt = self._run(first, root)
            second_code, second_receipt = self._run(second, root)
            self.assertEqual(0, first_code, first_receipt)
            self.assertEqual(0, second_code, second_receipt)
            self.assertEqual(first_ir["artifact"]["ir_id"], second_ir["artifact"]["ir_id"])
            self.assertNotEqual(first_receipt["grc_sha256"], second_receipt["grc_sha256"])
            self.assertEqual(f"{first.name}.grc", Path(first_receipt["grc_output"]).name)
            self.assertEqual(f"{second.name}.grc", Path(second_receipt["grc_output"]).name)

    def test_rejects_mismatched_task_id(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state, ir, _ = _cleared_state(root)
            code, result = self._run(state, root, "--task-id", "task-bbbbbbbbbbbbbbbb")
            self.assertEqual(2, code)
            self.assertIn("state directory name", result["message"])
            self.assertFalse((state / "generated" / ir["artifact"]["ir_id"]).exists())

    def test_custom_output_cannot_change_task_bound_filename(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state, _ir, _ = _cleared_state(root)
            code, result = self._run(state, root, "--output", str(root / "wrong.grc"))
            self.assertEqual(2, code)
            self.assertIn("filename must match conversation task ID", result["message"])
            self.assertFalse((root / "wrong.grc").exists())

    def test_rejects_stale_snapshot_and_different_existing_grc(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state, ir, _clearance = _cleared_state(root)
            output = state / "generated" / ir["artifact"]["ir_id"] / f"{state.name}.grc"
            output.parent.mkdir(parents=True)
            output.write_text("user edited this", encoding="utf-8")
            code, result = self._run(state, root)
            self.assertEqual(2, code)
            self.assertIn("refusing to overwrite", result["message"])
            self.assertEqual("user edited this", output.read_text(encoding="utf-8"))

            output.unlink()
            stale = copy.deepcopy(ENVIRONMENT)
            stale["snapshot_id"] = "environment-changed"
            (root / "environment.json").write_text(json.dumps(stale), encoding="utf-8")
            code, result = self._run(state, root)
            self.assertEqual(2, code)
            self.assertIn("environment_snapshot_id", result["message"])
            self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
