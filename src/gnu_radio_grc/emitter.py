from __future__ import annotations

import ast
import copy
import hashlib
import json
import math
import os
import re
import tempfile
from collections import ChainMap
from contextlib import nullcontext
from functools import lru_cache
from pathlib import Path
from typing import Any

from gnu_radio_flowgraph_ir.assets import bound_asset_ids
from gnu_radio_flowgraph_ir.embedded import (
    EPB_ID,
    PORT_FIELDS,
    embedded_constructor,
    embedded_ports,
    resolve_embedded_parameters,
)
from gnu_radio_flowgraph_ir.paths import (
    absolute_path,
    project_python,
    project_root,
    relative_path,
    simulation_input_path,
)
from gnu_radio_validation import file_digest

from .inspection import EmbeddedInspectionError


def _python_value(value: Any, value_type: str | None = None) -> str:
    """Encode one schema-typed value as a GRC Python expression."""
    if isinstance(value, str):
        return repr(value)
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("IR numeric values must be finite")
    if value is None or isinstance(value, (bool, int, float)):
        return repr(value)
    if isinstance(value, list):
        if value_type == "integer_array":
            value = [int(item) for item in value]
        return "[" + ", ".join(_python_value(item) for item in value) + "]"
    if isinstance(value, dict) and set(value) == {"real", "imag"}:
        number = complex(value["real"], value["imag"])
        if not (math.isfinite(number.real) and math.isfinite(number.imag)):
            raise ValueError("IR complex values must be finite")
        return repr(number)
    raise ValueError(f"unsupported IR value type: {type(value).__name__}")


def _embedded_source(node, expressions):
    if not expressions:
        return node["embedded_python"]["source"]
    tree, args = embedded_constructor(node)
    # GRC probes with a no-argument constructor. Use the frozen IR values
    # as defaults, including for output paths later overridden by the Runner.
    args.defaults = [ast.parse(expressions[arg.arg], mode="eval").body for arg in args.args[1:]]
    return ast.unparse(tree) + "\n"


@lru_cache(maxsize=128)
def _port_snapshot(payload: str, templates: str):
    from gnuradio.grc.core.Constants import TYPE_TO_SIZEOF

    document = json.loads(payload)
    _platform, _graph, nodes = GrcEmitter()._prepare(document, "task-0000000000000000")
    for connection in document.get("connections", []):
        source, target = connection["from"], connection["to"]
        _graph.connect(
            GrcEmitter._port(nodes[source["node"]].active_sources, source),
            GrcEmitter._port(nodes[target["node"]].active_sinks, target),
        )
    _graph.rewrite()
    result = {}
    for node_id, block in nodes.items():
        for parameter in block.params.values():
            parameter.validate()
        # Run installed block assertions without requiring connections during
        # port discovery. Full graph validation still occurs at generation.
        block._run_asserts()
        result[node_id] = {
            "definition_source": str(Path(block.loaded_from).resolve()),
            "parameter_types": {p.key: p.dtype for p in block.params.values()},
        }
        for direction, ports in (
            ("inputs", block.active_sinks),
            ("outputs", block.active_sources),
        ):
            result[node_id][direction] = [
                {
                    "id": p.key,
                    "label": p.name,
                    "domain": p.domain,
                    "dtype": p.dtype,
                    "vlen": p.vlen,
                    "optional": p.optional,
                    "item_size": TYPE_TO_SIZEOF.get(p.dtype, 0) * p.vlen
                    if p.domain == "stream"
                    else None,
                }
                for p in ports
            ]
        errors = block.get_error_messages()
        if errors:
            raise ValueError(f"node {node_id} dynamic ports: " + "; ".join(errors[:8]))
        for ports in (result[node_id]["inputs"], result[node_id]["outputs"]):
            for port in ports:
                if port["domain"] == "stream" and not port["dtype"]:
                    raise ValueError(
                        f"node {node_id} port {port['id']} has unresolved dtype"
                    )
    return result


class GrcEmitter:
    """Lower an already-resolved IR through the installed GRC object model."""

    TASK_ID = re.compile(r"task-[0-9a-f]{16}\Z")

    def __init__(self, *, capture_outputs: bool = False, runtime_outputs: bool = False):
        self.capture_outputs = capture_outputs
        self.runtime_outputs = runtime_outputs

    @staticmethod
    def output_parameters(ir: dict[str, Any]) -> dict[str, str]:
        bound = bound_asset_ids(ir)
        used = {entry["id"] for entry in ir["nodes"] + ir["variables"]}
        result = {}
        for asset in sorted(ir["assets"], key=lambda asset: asset["id"]):
            asset_id = asset["id"]
            if asset["direction"] != "output" or asset_id not in bound:
                continue
            name = "gra_output_" + hashlib.sha256(asset_id.encode()).hexdigest()[:16]
            while name in used:
                name += "_"
            used.add(name)
            result[asset_id] = name
        return result

    @classmethod
    def recorded_output_parameters(cls, ir, grc):
        names = {block["name"] for block in grc["blocks"] if block["id"] == "parameter"}
        if not names:
            return {}
        parameters = cls.output_parameters(ir)
        # The compiler compares the whole GRC with the selected projection.
        return parameters if names.intersection(parameters.values()) else {}

    @classmethod
    def for_delivery(cls, ir, output):
        from yaml import YAMLError

        from .templates import semantic_grc

        path = absolute_path(output)
        if path.is_symlink():
            raise ValueError(f"refusing to overwrite a symlinked GRC file: {path}")
        if not path.exists():
            return cls(runtime_outputs=False)
        try:
            outputs = cls.recorded_output_parameters(ir, semantic_grc(path))
        except (ValueError, TypeError, KeyError, YAMLError) as error:
            raise ValueError(f"refusing to overwrite a different GRC file: {path}") from error
        return cls(runtime_outputs=bool(outputs))

    @classmethod
    def _graph_id(cls, task_id: str) -> str:
        if not cls.TASK_ID.fullmatch(task_id):
            raise ValueError(f"invalid conversation task ID: {task_id}")
        return task_id.replace("-", "_")

    @staticmethod
    def _generate_options(flowgraph_ir: dict[str, Any]) -> str:
        return (
            "qt_gui"
            if any(
                node["block_id"].startswith("qtgui_") for node in flowgraph_ir["nodes"]
            )
            else "no_gui"
        )

    @staticmethod
    def _binding(
        binding: dict[str, Any],
        assets: dict[str, dict[str, Any]],
        variables: dict[str, dict[str, Any]],
        dtype: str | None = None,
        capture_outputs: bool = False,
    ) -> str:
        kind = binding["kind"]
        if dtype == "gui_hint":
            value = binding.get("value")
            if kind != "literal" or (value is not None and not isinstance(value, str)):
                raise ValueError("GUI hint must be a literal layout string or null")
            layout = value.strip() if value else ""
            if not re.fullmatch(
                r"(?:[A-Za-z_]\w*(?:@\d+)?(?::)?)?(?:\d+(?:,\s*\d+){1,3})?", layout
            ):
                raise ValueError("invalid GUI hint layout")
            return layout
        if kind == "literal":
            return _python_value(binding["value"], binding.get("value_type"))
        if kind == "variable_ref":
            variable_id = binding["variable_id"]
            if variable_id not in variables:
                raise ValueError(f"unknown variable: {variable_id}")
            return variable_id
        if kind == "asset_ref":
            asset_id = binding["asset_id"]
            if asset_id not in assets:
                raise ValueError(f"unknown asset: {asset_id}")
            asset = assets[asset_id]
            value = asset["path"]
            if capture_outputs and asset["direction"] == "input" and value.startswith("fixture://"):
                # Case inputs are linked into the private execution directory.
                value = str(simulation_input_path(asset_id, asset.get("fixture_suffix", "")))
            elif not value.startswith("fixture://") and not (capture_outputs and asset["direction"] == "output"):
                value = str(absolute_path(value))
            return _python_value(value)
        if kind == "catalog_symbol":
            return binding["value"]
        raise ValueError(f"unsupported parameter binding: {kind}")

    def _prepare(self, flowgraph_ir: dict[str, Any], task_id: str):
        graph_id = self._graph_id(task_id)
        # GNU Radio is an optional system dependency; importing this module stays cheap.
        try:
            from gnuradio import gr
            from gnuradio.grc.core.platform import Platform
        except ImportError as error:
            raise RuntimeError(
                "GNU Radio GRC Python modules are not installed"
            ) from error

        version = gr.version()
        target = flowgraph_ir["target"]
        if target["backend"] != "grc" or target["gnuradio_version"] != version:
            raise ValueError(
                f"IR targets {target['backend']} {target['gnuradio_version']}; "
                f"installed GRC is {version}"
            )

        platform = Platform(
            name="GNU Radio Agent GRC Emitter",
            prefs=gr.prefs(),
            version=version,
            version_parts=(gr.major_version(), gr.api_version(), gr.minor_version()),
        )
        # GNU Radio 3.10 shares block_classes at class scope; build_library()
        # clears it. Give each lowering its own registry so concurrent viewers
        # cannot remove options or replace block definitions in another graph.
        platform.block_classes = ChainMap({}, platform.block_classes_build_in)
        platform.blocks = platform.block_classes
        platform.build_library()
        graph = platform.make_flow_graph()
        ir_id = flowgraph_ir.get("artifact", {}).get("ir_id", "draft")
        graph.options_block.params["id"].set_value(graph_id)
        graph.options_block.params["title"].set_value(
            f"Reviewer-cleared {task_id} ({ir_id})"
        )
        graph.options_block.params["output_language"].set_value("python")
        graph.options_block.params["generate_options"].set_value(
            self._generate_options(flowgraph_ir)
        )
        graph.options_block.params["run_options"].set_value("run")

        assets = {asset["id"]: asset for asset in flowgraph_ir["assets"]}
        variables = {variable["id"]: variable for variable in flowgraph_ir["variables"]}
        outputs = self.output_parameters(flowgraph_ir) if self.runtime_outputs else {}
        for asset_id, name in outputs.items():
            block = graph.new_block("parameter")
            if block is None:
                raise ValueError("installed GRC has no parameter block")
            block.params["id"].set_value(name)
            block.params["type"].set_value("str")
            block.params["value"].set_value(_python_value(str(absolute_path(assets[asset_id]["path"]))))

        def expression(binding, dtype=None):
            if binding["kind"] == "asset_ref" and binding["asset_id"] in outputs:
                return outputs[binding["asset_id"]]
            return self._binding(binding, assets, variables, dtype, self.capture_outputs)

        for variable in flowgraph_ir["variables"]:
            block = graph.new_block("variable")
            if block is None:
                raise ValueError("installed GRC has no variable block")
            block.params["id"].set_value(variable["id"])
            block.params["value"].set_value(
                _python_value(variable["value"], variable.get("value_type"))
            )

        nodes, embedded = {}, []
        for node in flowgraph_ir["nodes"]:
            block = graph.new_block(node["block_id"])
            if block is None:
                raise ValueError(f"installed GRC has no block: {node['block_id']}")
            block.params["id"].set_value(node["id"])
            nodes[node["id"]] = block
            if node["block_id"] == EPB_ID:
                parameters = resolve_embedded_parameters(node, variables, assets)
                reserved = sorted(parameters.keys() & block.params.keys())
                if reserved:
                    raise ValueError(f"EPB {node['id']} uses reserved GRC parameters: {reserved}")
                defaults = {
                    name: self._binding(binding, assets, variables, capture_outputs=self.capture_outputs)
                    for name, binding in parameters.items()
                }
                expressions = {name: expression(binding) for name, binding in parameters.items()}
                block.params["_source_code"].set_value(_embedded_source(node, defaults))
                embedded.append((block, embedded_ports(node, parameters, assets), defaults, expressions))
                continue
            for parameter_id, binding in node["parameters"].items():
                if parameter_id not in block.params:
                    raise ValueError(
                        f"installed GRC block {node['block_id']} has no parameter: {parameter_id}"
                    )
                block.params[parameter_id].set_value(
                    expression(binding, block.params[parameter_id].dtype)
                )

        # Dynamic port multiplicity and dtype are evaluated from the actual block parameters.
        graph.rewrite()
        for block, definition, defaults, expressions in embedded:
            if block._epy_reload_error:
                raise EmbeddedInspectionError(
                    f"EPB {block.name} cannot be inspected: {block._epy_reload_error}",
                    {"failure_code": "EPB_INSPECTION_FAILED",
                     "operation": "epb_inspect", "node_id": block.name},
                )
            if expressions:
                # An unsuccessful probe is rejected above, so this is the fresh signature.
                _, entry, arguments, *_ = ast.literal_eval(block.states["_io_cache"])
                observed = {name: ast.literal_eval(value) for name, value in arguments}
                expected = {name: ast.literal_eval(value) for name, value in defaults.items()}
                if entry != "blk" or observed != expected:
                    raise EmbeddedInspectionError(
                        f"EPB {block.name} GRC constructor does not match its IR parameters",
                        {"failure_code": "EPB_PARAMETER_MISMATCH", "failure_owner": "planner",
                         "operation": "epb_inspect", "node_id": block.name},
                    )
                for name, expression in expressions.items():
                    block.params[name].set_value(expression)
            for direction, entries in (("inputs", block.active_sinks), ("outputs", block.active_sources)):
                actual = sorted((p.key, p.domain, p.dtype, p.vlen) for p in entries)
                declared = sorted(tuple(p[k] for k in PORT_FIELDS) for p in definition[direction])
                if actual != declared:
                    raise EmbeddedInspectionError(
                        f"EPB {block.name} {direction} do not match the IR. "
                        f"Declared {declared}, GRC constructed {actual}",
                        {"failure_code": "EPB_PORT_MISMATCH", "failure_owner": "planner",
                         "operation": "epb_inspect", "node_id": block.name},
                    )
        return platform, graph, nodes

    def build(self, flowgraph_ir: dict[str, Any], task_id: str):
        platform, graph, nodes = self._prepare(flowgraph_ir, task_id)
        for connection in flowgraph_ir["connections"]:
            source = connection["from"]
            sink = connection["to"]
            source_port = self._port(nodes[source["node"]].active_sources, source)
            sink_port = self._port(nodes[sink["node"]].active_sinks, sink)
            graph.connect(source_port, sink_port)

        graph.rewrite()
        graph.validate()
        if not graph.is_valid():
            errors = graph.get_error_messages()
            raise ValueError("GRC rejected the flowgraph: " + "; ".join(errors[:12]))
        return platform, graph

    @staticmethod
    def resolve_ports(flowgraph_ir: dict[str, Any], block_index: dict[str, Any]):
        # Reuse the existing template fingerprint: cache entries cannot outlive
        # changed installed definitions, implicit variable/options blocks or lowering.
        from .templates import template_fingerprint

        payload = {
            k: flowgraph_ir[k] for k in ("target", "assets", "variables", "nodes")
        }
        payload["path_root"] = str(project_root())
        node_ids = {n["id"] for n in flowgraph_ir["nodes"]}
        payload["connections"] = [
            e
            for e in flowgraph_ir.get("connections", [])
            if e["from"]["node"] in node_ids and e["to"]["node"] in node_ids
        ]
        result = copy.deepcopy(
            _port_snapshot(
                json.dumps(payload, sort_keys=True, separators=(",", ":")),
                template_fingerprint(block_index),
            )
        )
        definitions = {b["id"]: b for b in block_index["blocks"]}
        for node in flowgraph_ir["nodes"]:
            source = definitions[node["block_id"]].get("source")
            if source:
                if Path(source).resolve() != Path(
                    result[node["id"]]["definition_source"]
                ):
                    raise ValueError(
                        f"node {node['id']} catalog source differs from installed GRC definition"
                    )
                result[node["id"]]["definition_sha256"] = file_digest(Path(source))
        return result

    @staticmethod
    def _port(ports: list, endpoint: dict[str, str]):
        for port in ports:
            if port.key == endpoint["port"]:
                return port
        raise ValueError(
            f"installed GRC has no active port {endpoint['node']}:{endpoint['port']}; available: {[p.key for p in ports]}"
        )

    def _render(self, flowgraph_ir, task_id, staged):
        platform, graph = self.build(flowgraph_ir, task_id)
        platform.save_flow_graph(str(staged), graph)
        loaded = platform.make_flow_graph()
        loaded.grc_file_path = str(staged)
        parsed = platform.parse_flow_graph(str(staged))
        if loaded.import_data(parsed):
            raise ValueError("GRC reload dropped a connection")
        loaded.rewrite()
        loaded.validate()
        if not loaded.is_valid():
            raise ValueError(
                "GRC reload rejected the flowgraph: "
                + "; ".join(loaded.get_error_messages()[:12])
            )
        if loaded.export_data() != graph.export_data():
            raise ValueError("GRC round-trip changed blocks, parameters, or connections")

    def _render_embedded(self, flowgraph_ir, staged):
        from gnu_radio_artifacts.sandbox import isolated_command
        from gnu_radio_compile import GrcCompiler

        staged.with_suffix(".json").write_text(json.dumps({
            "ir": flowgraph_ir, "capture_outputs": self.capture_outputs,
            "runtime_outputs": self.runtime_outputs,
        }), encoding="utf-8")
        backend = Path(__file__).resolve().parents[1]
        python = project_python()
        command = isolated_command(
            [python, "-m", "gnu_radio_grc.embedded_worker", str(staged)],
            staged.parent, readonly=(backend,),
            environment={"PYTHONPATH": str(backend), "GRA_ROOT": str(project_root())},
        )
        result = GrcCompiler.command(command, staged.parent, 30)
        if result["exit_code"] != 0 or not staged.is_file() or staged.is_symlink():
            detail = result["stderr"].strip()
            message = detail[-3000:] if detail else "worker timed out or produced no GRC"
            failure = staged.with_suffix(".failure.json")
            details = json.loads(failure.read_text()) if failure.is_file() else {}
            details["diagnostic_excerpt"] = message
            raise EmbeddedInspectionError(f"embedded Python GRC generation failed ({python}): {message}", details)

    def emit(
        self, flowgraph_ir: dict[str, Any], task_id: str, output: Path, *, workspace: Path | None = None
    ) -> dict[str, Any]:
        output = absolute_path(output)
        if output.name != f"{task_id}.grc":
            raise ValueError(
                f"GRC filename must match conversation task ID: {task_id}.grc"
            )
        output.parent.mkdir(parents=True, exist_ok=True)

        # Save to a sibling temporary directory: an invalid export never replaces a result.
        with (nullcontext(workspace) if workspace is not None else
              tempfile.TemporaryDirectory(prefix=".grc-", dir=output.parent)) as directory:
            staged = Path(directory) / output.name
            if any(node["block_id"] == EPB_ID for node in flowgraph_ir["nodes"]):
                self._render_embedded(flowgraph_ir, staged)
            else:
                self._render(flowgraph_ir, task_id, staged)
            generated = staged.read_bytes()
            if output.exists():
                if output.read_bytes() != generated:
                    raise ValueError(
                        f"refusing to overwrite a different GRC file: {output}"
                    )
            else:
                os.replace(staged, output)

        return {
            "status": "grc_generated_uncompiled",
            "task_id": task_id,
            "flowgraph_ir_id": flowgraph_ir["artifact"]["ir_id"],
            "grc_output": relative_path(output),
            "grc_sha256": hashlib.sha256(generated).hexdigest(),
            "generate_options": self._generate_options(flowgraph_ir),
            "checks": ["grc_object_validation", "grc_yaml_schema", "grc_round_trip"],
            "not_checked": ["grcc_compilation", "simulation", "runtime_safety"],
        }
