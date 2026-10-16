import copy
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

from gnu_radio_artifact_schema import validate_flowgraph_draft
from gnu_radio_block_search.normalizer import BlockNormalizer
from gnu_radio_flowgraph_ir import FlowgraphIrRecorder
from gnu_radio_grc.emitter import GrcEmitter

from .test_flowgraph_ir import BLOCK_INDEX, ENVIRONMENT, flowgraph_document
from .test_grc import _installed_grc_matches_fixture


def array_graph(value_type="number_array", values=None, variable=False):
    document, index = flowgraph_document(), copy.deepcopy(BLOCK_INDEX)
    value = {
        "value_type": value_type,
        "value": [0.25, 0.5, 0.25] if values is None else values,
    }
    binding = {"kind": "literal", **value}
    if variable:
        document["variables"].append({"id": "coefficients", **value})
        binding = {"kind": "variable_ref", "variable_id": "coefficients"}
    index["blocks"].append(
        {
            "id": "fir_filter_xxx",
            "parameters": [
                {
                    "id": "type",
                    "dtype": "enum",
                    "has_default": True,
                    "default": "ccf",
                    "options": ["ccf", "ccc"],
                    "option_attributes": {"taps": ["real_vector", "complex_vector"]},
                },
                {"id": "taps", "dtype": "${ type.taps }", "has_default": False},
            ],
            "inputs": [{"id": "0", "dtype": "complex", "domain": "stream"}],
            "outputs": [{"id": "0", "dtype": "complex", "domain": "stream"}],
        }
    )
    document["nodes"].append(
        {
            "id": "fir",
            "block_id": "fir_filter_xxx",
            "role": "FIR",
            "parameters": {
                "type": {
                    "kind": "catalog_symbol",
                    "value": "ccc" if value_type == "complex_array" else "ccf",
                },
                "taps": binding,
            },
        }
    )
    document["connections"][0]["to"] = {"node": "fir", "port": "0"}
    document["connections"].append(
        {"from": {"node": "fir", "port": "0"}, "to": {"node": "envelope", "port": "0"}}
    )
    return document, index


class ArrayParameterTests(unittest.TestCase):
    def test_literal_and_variable_arrays_pass_schema_and_catalog_types(self):
        for kind, values in (
            ("integer_array", [1, 2, -1]),
            ("number_array", [0.25, 0.5]),
            ("complex_array", [{"real": 0.5, "imag": -0.25}, 1]),
        ):
            for variable in (False, True):
                with self.subTest(kind=kind, variable=variable):
                    document, index = array_graph(kind, values, variable)
                    artifact = FlowgraphIrRecorder().record(
                        document, index, ENVIRONMENT
                    )
                    self.assertEqual(
                        values,
                        artifact["variables"][-1]["value"]
                        if variable
                        else artifact["nodes"][-1]["parameters"]["taps"]["value"],
                    )

    def test_schema_rejects_wrong_elements_shapes_and_complex_objects(self):
        for kind, value in (
            ("integer_array", [1.5]),
            ("integer_array", [True]),
            ("number_array", ["0.25"]),
            ("number_array", [[1, 2]]),
            ("number_array", "[1,2]"),
            ("complex_array", [{"real": 1}]),
            ("complex_array", [{"real": 1, "imag": 0, "code": "evil"}]),
        ):
            for variable in (False, True):
                with self.subTest(kind=kind, value=value, variable=variable):
                    document, _ = array_graph(kind, value, variable)
                    with self.assertRaisesRegex(ValueError, "schema violation"):
                        validate_flowgraph_draft(document)

    def test_catalog_rejects_scalar_taps_complex_to_real_and_array_to_scalar(self):
        for kind, values in (
            ("number", 0.5),
            ("string", "[.25,.5]"),
            ("complex_array", [{"real": 1, "imag": 1}]),
        ):
            document, index = array_graph(kind, values)
            document["nodes"][-1]["parameters"]["type"]["value"] = "ccf"
            with (
                self.subTest(kind=kind),
                self.assertRaisesRegex(ValueError, "expects number_array"),
            ):
                FlowgraphIrRecorder().record(document, index, ENVIRONMENT)
        document, index = array_graph()
        document["nodes"][2]["parameters"]["samp_rate"] = {
            "kind": "literal",
            "value_type": "integer_array",
            "value": [48000],
        }
        with self.assertRaisesRegex(ValueError, "expects integer"):
            FlowgraphIrRecorder().record(document, index, ENVIRONMENT)

    def test_numeric_promotions_and_static_vector_dtypes(self):
        for dtype, kind, value in (
            ("int_vector", "integer_array", [1]),
            ("float_vector", "integer_array", [1]),
            ("real_vector", "number_array", [0.5]),
            ("complex_vector", "number_array", [0.5]),
            ("raw", "number_array", []),
        ):
            document, index = array_graph(kind, value, variable=True)
            index["blocks"][-1]["parameters"][-1]["dtype"] = dtype
            with self.subTest(dtype=dtype):
                FlowgraphIrRecorder().record(document, index, ENVIRONMENT)

    def test_nonfinite_array_elements_are_rejected_before_generation(self):
        for kind, value in (
            ("number_array", [float("nan")]),
            ("complex_array", [{"real": 0, "imag": float("inf")}]),
        ):
            for variable in (False, True):
                document, index = array_graph(kind, value, variable)
                with (
                    self.subTest(kind=kind, variable=variable),
                    self.assertRaisesRegex(ValueError, "finite"),
                ):
                    FlowgraphIrRecorder().record(document, index, ENVIRONMENT)


@unittest.skipUnless(
    _installed_grc_matches_fixture() and shutil.which("grcc"),
    "requires installed GNU Radio/GRC",
)
class ArrayGrcIntegrationTests(unittest.TestCase):
    def test_fir_array_literals_and_variables_generate_compile_and_run(self):
        for variable in (False, True):
            for kind, values in (
                ("integer_array", [1.0, 0, -1]),
                ("number_array", [0.25, 0.5, 0.25]),
                (
                    "complex_array",
                    [
                        {"real": 0.25, "imag": 0.125},
                        0.5,
                        {"real": 0.25, "imag": -0.125},
                    ],
                ),
            ):
                with (
                    self.subTest(variable=variable, kind=kind),
                    tempfile.TemporaryDirectory() as directory,
                ):
                    root = Path(directory)
                    document, index = array_graph(kind, values, variable)
                    path = Path(
                        "/usr/share/gnuradio/grc/blocks/filter_fir_filter_xxx.block.yml"
                    )
                    index["blocks"][-1] = BlockNormalizer().normalize(
                        yaml.safe_load(path.read_text()), path
                    )
                    document["nodes"][-1]["block_id"] = index["blocks"][-1]["id"]
                    source, output = root / "input.cf32", root / "output.wav"
                    import struct

                    source.write_bytes(struct.pack("<ff", 1.0, 0.0) * 128)
                    document["assets"][0]["path"], document["assets"][1]["path"] = (
                        str(source),
                        str(output),
                    )
                    index["blocks"][0]["parameters"].append(
                        {
                            "id": "repeat",
                            "dtype": "enum",
                            "has_default": True,
                            "options": ["True", "False"],
                        }
                    )
                    document["nodes"][0]["parameters"]["repeat"] = {
                        "kind": "catalog_symbol",
                        "value": "False",
                    }
                    artifact = FlowgraphIrRecorder().record(
                        document, index, ENVIRONMENT
                    )
                    task = "task-1234567890abcdef"
                    grc = root / (task + ".grc")
                    GrcEmitter().emit(artifact, task, grc)
                    compiled = subprocess.run(
                        ["grcc", "-o", str(root), str(grc)],
                        capture_output=True,
                        text=True,
                        timeout=30,
                        check=False,
                    )
                    self.assertEqual(
                        0, compiled.returncode, compiled.stdout + compiled.stderr
                    )
                    code = f"""
import importlib.util, json
spec=importlib.util.spec_from_file_location('graph', {str(root / "task_1234567890abcdef.py")!r})
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
g=m.task_1234567890abcdef();g.start();g.wait();g.stop()
print(json.dumps([[complex(x).real,complex(x).imag] for x in g.fir.taps()]))
"""
                    ran = subprocess.run(
                        [sys.executable, "-c", code],
                        capture_output=True,
                        text=True,
                        timeout=10,
                        check=False,
                    )
                    self.assertEqual(0, ran.returncode, ran.stderr)
                    expected = [
                        [x["real"], x["imag"]] if isinstance(x, dict) else [x, 0]
                        for x in values
                    ]
                    self.assertEqual(expected, json.loads(ran.stdout.strip()))
                    self.assertGreater(output.stat().st_size, 44)
