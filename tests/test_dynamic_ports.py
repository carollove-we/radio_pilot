import copy
import hashlib
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

from gnu_radio_block_search.normalizer import BlockNormalizer
from gnu_radio_flowgraph_ir import FlowgraphIrRecorder
from gnu_radio_flowgraph_ir.validator import FlowgraphReferenceValidator
from gnu_radio_grc.emitter import GrcEmitter, _port_snapshot

from .test_flowgraph_ir import BLOCK_INDEX, ENVIRONMENT, flowgraph_document
from .test_grc import _installed_grc_matches_fixture


def literal(value):
    return {
        "kind": "literal",
        "value_type": "integer" if isinstance(value, int) else "number",
        "value": value,
    }


def symbol(value):
    return {"kind": "catalog_symbol", "value": value}


def node(name, block, **parameters):
    return {"id": name, "block_id": block, "role": name, "parameters": parameters}


def edge(source, target, source_port="0", target_port="0"):
    return {
        "from": {"node": source, "port": source_port},
        "to": {"node": target, "port": target_port},
    }


def graph(nodes, edges, variables=()):
    document = flowgraph_document()
    document.update(
        nodes=nodes, connections=edges, variables=list(variables), assets=[]
    )
    index = copy.deepcopy(BLOCK_INDEX)
    index["blocks"] = []
    for name in sorted({n["block_id"] for n in nodes}):
        path = Path("/usr/share/gnuradio/grc/blocks") / (name + ".block.yml")
        index["blocks"].append(
            BlockNormalizer().normalize(yaml.safe_load(path.read_text()), path)
        )
    return document, index


def sum_graph(count=4):
    return graph(
        [
            node(
                "source",
                "blocks_vector_source_x",
                type=symbol("float"),
                repeat=symbol("False"),
                vector={
                    "kind": "literal",
                    "value_type": "number_array",
                    "value": [1, 2, 3, 4, 5, 6],
                },
            ),
            node(
                "adder",
                "blocks_add_xx",
                type=symbol("float"),
                num_inputs={"kind": "variable_ref", "variable_id": "count"},
            ),
            node("sink", "blocks_null_sink", type=symbol("float")),
        ],
        [edge("source", "adder", target_port=str(i)) for i in range(count)]
        + [edge("adder", "sink")],
        [{"id": "count", "value_type": "integer", "value": count}],
    )


@unittest.skipUnless(
    _installed_grc_matches_fixture(), "requires installed GNU Radio/GRC"
)
class DynamicPortTests(unittest.TestCase):
    def test_conditional_parameter_dtype_and_vector_ports_share_grc_resolution(self):
        for variable in (False, True):
            binding = {"kind": "literal", "value_type": "number_array", "value": [1, -2, 0.5, 4]}
            variables = []
            if variable:
                variables = [{"id": "coefficients", "value_type": "number_array", "value": binding["value"]}]
                binding = {"kind": "variable_ref", "variable_id": "coefficients"}
            document, index = graph([
                node("source", "blocks_vector_source_x", type=symbol("float"), repeat=symbol("False"),
                     vector={"kind": "literal", "value_type": "number_array", "value": list(range(8))}),
                node("pack", "blocks_stream_to_vector", type=symbol("float"), num_items=literal(4)),
                node("gain", "blocks_multiply_const_vxx", type=symbol("float"), vlen=literal(4), const=binding),
                node("unpack", "blocks_vector_to_stream", type=symbol("float"), num_items=literal(4)),
                node("sink", "blocks_null_sink", type=symbol("float")),
            ], [edge("source", "pack"), edge("pack", "gain"), edge("gain", "unpack"), edge("unpack", "sink")], variables)
            ports = {}
            FlowgraphReferenceValidator().validate(document, index, ENVIRONMENT, resolved_ports=ports)
            self.assertEqual("real_vector", ports["gain"]["parameter_types"]["const"])
            self.assertEqual(4, ports["gain"]["inputs"][0]["vlen"])
            bad = copy.deepcopy(document)
            gain = next(n for n in bad["nodes"] if n["id"] == "gain")
            gain["parameters"]["const"] = {"kind": "literal", "value_type": "number_array", "value": [1, 2, 3]}
            with self.assertRaises(ValueError):
                FlowgraphReferenceValidator().validate(bad, index, ENVIRONMENT)

    def test_boolean_enums_accept_boolean_data_and_other_enums_require_symbols(self):
        document, index = graph([
            node("source", "blocks_vector_source_x", type=symbol("float"), repeat=symbol("False"),
                 vector={"kind": "literal", "value_type": "number_array", "value": [1, 2, 3]}),
            node("sink", "blocks_file_sink", type=symbol("float"),
                 file={"kind": "asset_ref", "asset_id": "result"},
                 unbuffered={"kind": "literal", "value_type": "boolean", "value": False}),
        ], [edge("source", "sink")])
        document["assets"] = [{"id": "result", "kind": "file", "direction": "output", "path": "outputs/result.f32"}]
        FlowgraphReferenceValidator().validate(document, index, ENVIRONMENT)
        document["nodes"][0]["parameters"]["repeat"] = {"kind": "literal", "value_type": "boolean", "value": False}
        FlowgraphReferenceValidator().validate(document, index, ENVIRONMENT)
        document["nodes"][0]["parameters"]["type"] = {"kind": "literal", "value_type": "string", "value": "float"}
        with self.assertRaisesRegex(ValueError, "catalog_symbol"):
            FlowgraphReferenceValidator().validate(document, index, ENVIRONMENT)

    def test_installed_low_pass_filter_raw_win_requires_catalog_symbol(self):
        document, index = graph([
            node("source", "blocks_null_source", type=symbol("float")),
            node("sink", "blocks_null_sink", type=symbol("float")),
        ], [])
        path = Path("/usr/share/gnuradio/grc/blocks/filter_low_pass_filter.block.yml")
        lpf_record = BlockNormalizer().normalize(yaml.safe_load(path.read_text()), path)
        index["blocks"].append(lpf_record)
        document["nodes"].insert(
            1,
            node(
                "lpf",
                "low_pass_filter",
                type=symbol("fir_filter_fff"),
                decim=literal(1),
                interp=literal(1),
                gain=literal(1),
                samp_rate=literal(48000),
                cutoff_freq=literal(10000),
                width=literal(2000),
                win={"kind": "literal", "value_type": "string", "value": "window.WIN_KAISER"},
                beta=literal(6.76),
            ),
        )
        document["connections"] = [edge("source", "lpf"), edge("lpf", "sink")]
        with self.assertRaisesRegex(ValueError, "catalog_symbol"):
            FlowgraphReferenceValidator().validate(document, index, ENVIRONMENT)
        document["nodes"][1]["parameters"]["win"] = symbol("window.WIN_KAISER")
        FlowgraphReferenceValidator().validate(document, index, ENVIRONMENT)

    def test_parameter_multiplicity_expands_real_ids_and_is_read_only(self):
        document, index = sum_graph()
        before = copy.deepcopy((document, index))
        ports = {}
        FlowgraphReferenceValidator().validate(
            document, index, ENVIRONMENT, resolved_ports=ports
        )
        self.assertEqual(
            ["0", "1", "2", "3"], [p["id"] for p in ports["adder"]["inputs"]]
        )
        self.assertEqual("float", ports["adder"]["inputs"][3]["dtype"])
        self.assertEqual(4, ports["adder"]["inputs"][3]["item_size"])
        definition = Path(ports["adder"]["definition_source"])
        self.assertEqual(
            hashlib.sha256(definition.read_bytes()).hexdigest(),
            ports["adder"]["definition_sha256"],
        )
        self.assertEqual(before, (document, index))

    def test_missing_or_different_catalog_source_cannot_claim_resolved_ports(self):
        document, index = sum_graph()
        changed = copy.deepcopy(index)
        definition = next(b for b in changed["blocks"] if b["id"] == "blocks_add_xx")
        original = Path(definition.pop("source"))
        with self.assertRaisesRegex(ValueError, "catalog source paths"):
            FlowgraphReferenceValidator().resolve_ports(document, changed)
        with tempfile.TemporaryDirectory() as directory:
            copy_path = Path(directory) / original.name
            copy_path.write_bytes(original.read_bytes())
            definition["source"] = str(copy_path)
            with self.assertRaisesRegex(ValueError, "source differs"):
                FlowgraphReferenceValidator().resolve_ports(document, changed)

    def test_shrinking_ports_rejects_dangling_edges_and_lists_available_ids(self):
        document, index = sum_graph()
        document["variables"][0]["value"] = 2
        with self.assertRaisesRegex(ValueError, r"available: \['0', '1'\]"):
            FlowgraphIrRecorder().record(document, index, ENVIRONMENT)

    def test_same_block_instances_resolve_different_port_counts(self):
        document, index = sum_graph()
        document["nodes"].append(
            node(
                "adder_small",
                "blocks_add_xx",
                type=symbol("float"),
                num_inputs=literal(2),
            )
        )
        document["nodes"][2]["parameters"]["num_inputs"] = literal(2)
        document["connections"].extend(
            [
                edge("source", "adder_small", target_port="0"),
                edge("source", "adder_small", target_port="1"),
                edge("adder_small", "sink", target_port="1"),
            ]
        )
        ports = {}
        FlowgraphReferenceValidator().validate(
            document, index, ENVIRONMENT, resolved_ports=ports
        )
        self.assertEqual(4, len(ports["adder"]["inputs"]))
        self.assertEqual(2, len(ports["adder_small"]["inputs"]))

    def test_grc_assertion_errors_are_not_silently_accepted(self):
        document, index = sum_graph(1)
        with self.assertRaisesRegex(ValueError, "Assertion"):
            FlowgraphIrRecorder().record(document, index, ENVIRONMENT)

    def test_vlen_expression_with_variable_and_mismatch(self):
        document, index = graph(
            [
                node("source", "blocks_null_source", type=symbol("float")),
                node(
                    "pack",
                    "blocks_stream_to_vector",
                    type=symbol("float"),
                    num_items={"kind": "variable_ref", "variable_id": "width"},
                ),
                node("sink", "blocks_null_sink", type=symbol("float"), vlen=literal(8)),
            ],
            [edge("source", "pack"), edge("pack", "sink")],
            [{"id": "width", "value_type": "integer", "value": 8}],
        )
        ports = {}
        validator = FlowgraphReferenceValidator()
        validator.validate(document, index, ENVIRONMENT, resolved_ports=ports)
        self.assertEqual(8, ports["pack"]["outputs"][0]["vlen"])
        self.assertEqual(32, ports["pack"]["outputs"][0]["item_size"])
        document["nodes"][-1]["parameters"]["vlen"] = literal(4)
        with self.assertRaisesRegex(ValueError, "vector length mismatch"):
            validator.validate(document, index, ENVIRONMENT)

    def test_hidden_optional_message_ports_follow_parameters(self):
        document, index = graph(
            [
                node("source", "blocks_null_source", type=symbol("float")),
                node("gate", "blocks_copy", type=symbol("float")),
                node("sink", "blocks_null_sink", type=symbol("float")),
            ],
            [edge("source", "gate"), edge("gate", "sink")],
        )
        validator = FlowgraphReferenceValidator()
        ports = validator.resolve_ports(document, index)
        self.assertEqual(["0"], [p["id"] for p in ports["gate"]["inputs"]])
        document["nodes"][1]["parameters"]["showports"] = {
            "kind": "literal",
            "value_type": "boolean",
            "value": True,
        }
        ports = validator.resolve_ports(document, index)
        self.assertEqual(["0", "en"], [p["id"] for p in ports["gate"]["inputs"]])
        self.assertTrue(ports["gate"]["inputs"][1]["optional"])

    def test_message_port_names_are_not_stream_indices(self):
        document, index = graph(
            [
                node("source", "blocks_message_strobe"),
                node("sink", "blocks_message_debug"),
            ],
            [edge("source", "sink", "strobe", "store")],
        )
        ports = {}
        FlowgraphReferenceValidator().validate(
            document, index, ENVIRONMENT, resolved_ports=ports
        )
        self.assertEqual("strobe", ports["source"]["outputs"][0]["id"])
        self.assertEqual("message", ports["sink"]["inputs"][0]["domain"])
        document["nodes"].append(node("second", "blocks_message_strobe"))
        document["connections"].append(edge("second", "sink", "strobe", "store"))
        FlowgraphReferenceValidator().validate(document, index, ENVIRONMENT)

    def test_cache_is_parameter_bound_and_returns_detached_results(self):
        document, index = sum_graph()
        validator = FlowgraphReferenceValidator()
        first = validator.resolve_ports(document, index)
        hits = _port_snapshot.cache_info().hits
        first["adder"]["inputs"].clear()
        again = validator.resolve_ports(document, index)
        self.assertGreater(_port_snapshot.cache_info().hits, hits)
        self.assertEqual(4, len(again["adder"]["inputs"]))
        changed, index = sum_graph(3)
        self.assertEqual(
            3, len(validator.resolve_ports(changed, index)["adder"]["inputs"])
        )

    def test_stream_inputs_cannot_have_multiple_producers(self):
        document, index = sum_graph()
        document["nodes"].append(
            node("other", "blocks_vector_source_x", type=symbol("float"))
        )
        document["connections"].append(edge("other", "adder"))
        with self.assertRaisesRegex(ValueError, "already connected"):
            FlowgraphReferenceValidator().validate(document, index, ENVIRONMENT)


@unittest.skipUnless(
    _installed_grc_matches_fixture() and shutil.which("grcc"),
    "requires GNU Radio and grcc",
)
class DynamicPortExecutionTests(unittest.TestCase):
    def test_multi_input_sum_and_multi_output_roundtrip_compile_and_run(self):
        summed, sum_index = sum_graph()
        split, split_index = graph(
            [
                summed["nodes"][0],
                node(
                    "split",
                    "blocks_stream_to_streams",
                    type=symbol("float"),
                    num_streams=literal(3),
                ),
                node(
                    "merge",
                    "blocks_streams_to_stream",
                    type=symbol("float"),
                    num_streams=literal(3),
                ),
                summed["nodes"][-1],
            ],
            [edge("source", "split")]
            + [edge("split", "merge", str(i), str(i)) for i in range(3)]
            + [edge("merge", "sink")],
        )
        for document, index, expected in (
            (summed, sum_index, [4, 8, 12, 16, 20, 24]),
            (split, split_index, [1, 2, 3, 4, 5, 6]),
        ):
            with (
                self.subTest(expected=expected),
                tempfile.TemporaryDirectory() as directory,
            ):
                root = Path(directory)
                output = root / "capture.f32"
                document = copy.deepcopy(document)
                document["nodes"][-1] = node(
                    "sink",
                    "blocks_file_sink",
                    type=symbol("float"),
                    file={"kind": "asset_ref", "asset_id": "capture"},
                )
                document["assets"] = [
                    {
                        "id": "capture",
                        "kind": "file",
                        "direction": "output",
                        "path": str(output),
                    }
                ]
                definition = Path(
                    "/usr/share/gnuradio/grc/blocks/blocks_file_sink.block.yml"
                )
                index = copy.deepcopy(index)
                index["blocks"].append(
                    BlockNormalizer().normalize(
                        yaml.safe_load(definition.read_text()), definition
                    )
                )
                artifact = FlowgraphIrRecorder().record(document, index, ENVIRONMENT)
                task = "task-0000000000000001"
                path = root / (task + ".grc")
                GrcEmitter().emit(artifact, task, path)
                compiled = subprocess.run(
                    ["grcc", "-o", str(root), str(path)],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                self.assertEqual(
                    0, compiled.returncode, compiled.stdout + compiled.stderr
                )
                code = f"""
import importlib.util
s=importlib.util.spec_from_file_location('graph',{str(root / "task_0000000000000001.py")!r})
m=importlib.util.module_from_spec(s);s.loader.exec_module(m);g=m.task_0000000000000001()
g.start();g.wait();g.stop();g.sink.close()
"""
                ran = subprocess.run(
                    [sys.executable, "-c", code],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                self.assertEqual(0, ran.returncode, ran.stderr)
                data = output.read_bytes()
                self.assertEqual(
                    expected, list(struct.unpack("<" + "f" * (len(data) // 4), data))
                )
