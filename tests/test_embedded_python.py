import copy
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from gnu_radio_artifacts.attempts import attempt_directory
from gnu_radio_compile import GrcCompiler
from gnu_radio_execution import FinalFlowgraphExecutor
from gnu_radio_flowgraph_ir import FlowgraphIrRecorder
from gnu_radio_flowgraph_ir.paths import absolute_path, project_root
from gnu_radio_flowgraph_ir.validator import FlowgraphReferenceValidator

from .fixture_specs import set_tone
from .review_evidence import evidence_args
from .test_complete_experiment import complete_fixture
from .test_flowgraph_ir import BLOCK_INDEX, ENVIRONMENT, flowgraph_document
from .test_simulation import _installed_grc

SOURCE = """import numpy as np
from gnuradio import gr

class blk(gr.sync_block):
    def __init__(self):
        super().__init__(name='Magnitude', in_sig=[np.complex64], out_sig=[np.float32])

    def work(self, input_items, output_items):
        output_items[0][:] = np.abs(input_items[0])
        return len(output_items[0])
"""

CONFIGURED_SOURCE = """import numpy as np
from gnuradio import gr

class blk(gr.sync_block):
    def __init__(self, width=4, gain=2.0):
        super().__init__(name='Magnitude', in_sig=[(np.complex64, width)],
                         out_sig=[(np.float32, width)])
        self.gain = gain

    def work(self, input_items, output_items):
        output_items[0][:] = self.gain * np.abs(input_items[0])
        return len(output_items[0])
"""


def embedded_magnitude(document):
    document["nodes"][1].update(block_id="epy_block", embedded_python={
        "source": SOURCE,
        "inputs": [{"id": "0", "domain": "stream", "dtype": "complex", "vlen": 1}],
        "outputs": [{"id": "0", "domain": "stream", "dtype": "float", "vlen": 1}],
    })


def configured_magnitude(document):
    embedded_magnitude(document)
    node = document["nodes"][1]
    node["parameters"] = {
        "width": {"kind": "variable_ref", "variable_id": "frame_width"},
        "gain": {"kind": "literal", "value_type": "number", "value": 1.0},
    }
    document["variables"].append({"id": "frame_width", "value_type": "integer", "value": 1})
    node["embedded_python"]["source"] = CONFIGURED_SOURCE
    node["embedded_python"]["inputs"][0].update(label="IQ", vlen={"parameter_ref": "width"})
    node["embedded_python"]["outputs"][0].update(label="Magnitude", vlen={"parameter_ref": "width"})


@unittest.skipUnless(_installed_grc(), "requires installed GNU Radio")
class EmbeddedPythonTests(unittest.TestCase):
    def test_source_is_part_of_ir_and_validation_does_not_execute_it(self):
        original = flowgraph_document()
        embedded_magnitude(original)
        edited = copy.deepcopy(original)
        edited["nodes"][1]["embedded_python"]["source"] += "\nraise RuntimeError()\n"
        validator = FlowgraphReferenceValidator()
        validator.validate(edited, BLOCK_INDEX, ENVIRONMENT)
        self.assertNotEqual(
            FlowgraphIrRecorder.content_id(original, "flowgraph-ir"),
            FlowgraphIrRecorder.content_id(edited, "flowgraph-ir"),
        )
        edited["nodes"][1]["embedded_python"]["outputs"][0]["vlen"] = 2
        with self.assertRaisesRegex(ValueError, "vector length mismatch"):
            validator.validate(edited, BLOCK_INDEX, ENVIRONMENT)

    def test_experiment_inherits_and_delivers_the_epb(self):
        bwrap = shutil.which("bwrap")
        if not bwrap or subprocess.run(
            [bwrap, "--unshare-net", "--ro-bind", "/", "/", "--", "/usr/bin/true"],
            capture_output=True, timeout=5, check=False,
        ).returncode:
            self.skipTest("requires usable Bubblewrap namespaces")
        python = str(project_root() / ".venv/bin/python")
        check_python = (
            f"import sys\nassert sys.executable == {python!r}, sys.executable\n"
            "assert sys.prefix != sys.base_prefix\n"
        )
        matplotlib = "import matplotlib\n" if find_spec("matplotlib") else ""

        def with_runtime_check(document):
            configured_magnitude(document)
            node = document["nodes"][1]
            trace = Path(document["assets"][-1]["path"]).with_suffix(".csv")
            document["assets"].append({
                "id": "trace", "kind": "file", "direction": "output",
                "path": str(trace), "format": "csv",
            })
            node["parameters"].update(
                trace_path={"kind": "asset_ref", "asset_id": "trace"},
                input_path={"kind": "asset_ref", "asset_id": "iq_input"},
            )
            epb = node["embedded_python"]
            source = epb["source"].replace(
                "width=4, gain=2.0", "width=4, gain=2.0, trace_path='', input_path=''"
            ).replace(
                "self.gain = gain",
                "self.gain = gain\n        self.trace = Path(trace_path)\n"
                "        self.input_path = Path(input_path)\n        self.entries = 0",
            ).replace(
                "return len(output_items[0])",
                "self.entries += len(output_items[0])\n        return len(output_items[0])",
            )
            epb["source"] = (
                check_python + matplotlib
                + "from pathlib import Path\n"
                + "print('EPB interpreter:', sys.executable)\n"
                + source
                + """
    def start(self):
        assert self.input_path.is_file(), self.input_path
        return True

    def stop(self):
        if self.entries >= 128:
            self.trace.write_text(str(self.entries), encoding='utf-8')
        return True
"""
            )

        with tempfile.TemporaryDirectory() as folder:
            workflow, document = complete_fixture(Path(folder), edit_ir=with_runtime_check)
            plan = document["simulation_plan"]
            measurement = plan["measurement_program"]
            measurement["source"] = check_python + measurement["source"].replace(
                " return {'wav_output':",
                " with open(captures['trace']['path']) as trace: entries=int(trace.read())\n"
                " assert captures['trace']['format'] == 'csv'\n"
                " return {'trace':{'entries':entries}, 'wav_output':",
            )
            measurement["outputs"].append({
                "asset_id": "trace", "metrics": [{"name": "entries", "value_type": "integer"}],
            })
            plan["predictions"].append({
                "asset_id": "trace", "metric": "entries", "value_type": "integer", "expected": 128,
                "derivation": "The EPB counts the input items and exports the final count at EOF.",
            })
            document["simulation_flowgraph"]["assets"][-1]["path"] = "captures/trace.csv"
            node = document["simulation_flowgraph"]["nodes"][1]
            node.pop("embedded_python")
            node["parameters"] = {}
            document["simulation_flowgraph"]["variables"][-1]["value"] = 8
            node["original_epb"] = "unknown"
            with self.assertRaisesRegex(ValueError, "approved original EPB"):
                workflow.submit(document, expected_epoch=2)
            node["original_epb"] = "envelope"
            node["parameters"] = {"gain": {"kind": "literal", "value_type": "number", "value": 20}}
            with self.assertRaisesRegex(ValueError, "inherits parameters"):
                workflow.submit(document, expected_epoch=2)
            node["parameters"] = {}
            unbound = copy.deepcopy(document)
            unbound["simulation_flowgraph"]["assets"].append({
                "id": "orphan", "kind": "file", "direction": "output", "path": "captures/orphan.csv",
            })
            with self.assertRaisesRegex(ValueError, "writer bound with asset_ref: orphan"):
                workflow.submit(unbound, expected_epoch=2)
            missing = copy.deepcopy(document)
            missing["simulation_flowgraph"]["assets"].pop()
            with self.assertRaisesRegex(ValueError, "requires original output asset trace"):
                workflow.submit(missing, expected_epoch=2)

            def approve(receipt):
                return workflow.review({
                    "schema_version": "dsp-experiment-review/v1", "verdict": "approved",
                    "flowgraph_ir_id": document["flowgraph_ir_id"], "experiment_id": receipt["experiment_id"],
                    "summary": "Verified EPB magnitude port contract and captures", "findings": [],
                }, **evidence_args(workflow, "experiment"))

            first = {"id": "short-tone", "fixtures": plan.pop("fixtures"), "predictions": plan.pop("predictions")}
            second = copy.deepcopy(first)
            second["id"] = "long-tone"
            set_tone(second["fixtures"][0], count=256)
            for prediction in second["predictions"]:
                if prediction["metric"] in {"frames", "entries"}:
                    prediction["expected"] = 256
            plan["cases"] = [first, second]
            receipt = workflow.submit(document, expected_epoch=2)
            experiment_graph = workflow.experiment()["simulation_flowgraph"]
            self.assertEqual(experiment_graph["nodes"][1]["parameters"]["width"]["value"], 1)
            self.assertEqual({"kind": "asset_ref", "asset_id": "trace"},
                             experiment_graph["nodes"][1]["parameters"]["trace_path"])
            self.assertFalse((workflow.state_dir / "generated").exists())
            approve(receipt)
            self.assertNotIn("embedded_python", json.loads(
                (workflow.state_dir / "dsp-experiment.json").read_text()
            )["document"]["simulation_flowgraph"]["nodes"][1])
            with patch.object(sys, "executable", sys._base_executable):
                result = workflow.execute()
            self.assertEqual(result["simulation"]["outcome"], "passed", result)
            self.assertEqual(result["delivery"]["compile_outcome"], "compiled", result)
            base = workflow.experiment_directory(workflow.experiment())
            compile_directory = attempt_directory(base / "compilation", workflow.compile_get())
            self.assertIn(f"EPB interpreter: {python}", (compile_directory / "compile.log").read_text())
            simulation = workflow.run_get()
            self.assertEqual(python, simulation["runtime"]["python_executable"])
            self.assertEqual("bubblewrap", simulation["runtime"]["execution_mode"])
            self.assertEqual(["passed", "passed"], [case["report"]["outcome"] for case in simulation["cases"]])
            self.assertEqual(python, simulation["measurement"]["python_executable"])
            workflow.report({
                "schema_version": "dsp-analysis/v1", "route": "release", "stage": "delivery",
                "summary": "Magnitude from the approved embedded block passed fixture predictions",
                "evidence": [simulation["report_id"]], "self_check": ["Measured actual WAV samples"],
                "remaining_uncertainty": ["Synthetic tone only"],
            })
            executor = FinalFlowgraphExecutor(
                workflow.state_dir, workflow.task_id, workflow.block_index, workflow.environment,
                expected_epoch=2, expected_ir_id=document["flowgraph_ir_id"],
                expected_experiment_id=receipt["experiment_id"],
                expected_review_id=workflow.experiment_review_artifact()["review_id"],
            )
            with patch.object(sys, "executable", sys._base_executable):
                report = executor.run()
            self.assertEqual(report["outcome"], "executed", report)
            self.assertEqual(python, report["runtime"]["python_executable"])
            self.assertEqual("valid", report["output_status"])
            trace = next(item for item in report["outputs"] if item["asset_id"] == "trace")
            self.assertNotIn("capture_path", trace)
            self.assertEqual("9600", absolute_path(trace["path"]).read_text())
            self.assertEqual(report, FinalFlowgraphExecutor.read(workflow.state_dir, report["run_id"]))

            # The same approved program exits cleanly on a shorter input but omits
            # its trace. The prior trace is unchanged and is not a new output.
            input_file = absolute_path(report["inputs"][0]["path"])
            input_file.write_bytes(input_file.read_bytes()[:32 * 8])
            failed = executor.run()
            self.assertEqual("executed", failed["process_outcome"])
            self.assertEqual("output_missing", failed["outcome"])
            self.assertEqual(["trace"], failed["missing_outputs"])
            self.assertEqual("9600", absolute_path(trace["path"]).read_text())
            self.assertTrue(all("published" not in item for item in failed["outputs"]))
            self.assertNotEqual(failed["run_id"], report["run_id"])
            with self.assertRaisesRegex(ValueError, "RUN_EXPIRED"):
                FinalFlowgraphExecutor.read(workflow.state_dir, report["run_id"])

            set_tone(first["fixtures"][0], count=32)
            failed_receipt = workflow.submit(
                document, expected_epoch=2, expected_experiment_id=receipt["experiment_id"],
            )
            approve(failed_receipt)
            failed_simulation = workflow.execute()["simulation"]
            self.assertEqual("output_missing", failed_simulation["outcome"])
            self.assertEqual(["trace"], failed_simulation["missing_outputs"])
            self.assertEqual(0, failed_simulation["exit_code"])
            for path_key in ("report_path", "log_path"):
                self.assertTrue((workflow.state_dir / failed_simulation[path_key]).is_file())
            self.assertEqual("not_run", workflow.run_get()["measurement"]["status"])

            compiler = GrcCompiler(workflow.state_dir, workflow.task_id, workflow.block_index, workflow.environment)
            compiled = compiler.get()
            name, = compiled["python_modules"]
            path = absolute_path(compiled["python_path"]).with_name(name)
            self.assertIn("def __init__(self, width=1, gain=1.0,", path.read_text(encoding="utf-8"))
            path.write_text("# changed after approval\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "differs from the GRC source"):
                compiler.get()

    def test_ports_resolve_typed_values_without_rewriting_legacy_nodes(self):
        document = flowgraph_document()
        configured_magnitude(document)
        legacy = document["nodes"][0]
        legacy["role"] = legacy.pop("description")
        initial_id = FlowgraphIrRecorder.content_id(document, "flowgraph-ir")
        validator = FlowgraphReferenceValidator()
        ports = {}
        validator.validate(document, BLOCK_INDEX, ENVIRONMENT, resolved_ports=ports)
        self.assertEqual(ports["envelope"]["inputs"][0]["label"], "IQ")
        self.assertEqual(ports["envelope"]["outputs"][0]["vlen"], 1)
        self.assertEqual(ports["envelope"]["parameter_types"]["width"], "integer")
        self.assertEqual(FlowgraphIrRecorder.content_id(document, "flowgraph-ir"), initial_id)
        document["variables"][-1] = {"id": "frame_width", "value_type": "number", "value": 3.5}
        with self.assertRaisesRegex(ValueError, "requires a positive integer parameter"):
            validator.validate(document, BLOCK_INDEX, ENVIRONMENT)
