from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path
from typing import Any


def _python_value(value: Any) -> str:
    """Encode one schema-typed value as a GRC Python expression."""
    if isinstance(value, str):
        return repr(value)
    if value is None or isinstance(value, (bool, int, float)):
        return repr(value)
    raise ValueError(f"unsupported IR value type: {type(value).__name__}")


class GrcEmitter:
    """Lower an already-resolved IR through the installed GRC object model."""

    TASK_ID = re.compile(r"task-[0-9a-f]{16}\Z")

    @classmethod
    def _graph_id(cls, task_id: str) -> str:
        if not cls.TASK_ID.fullmatch(task_id):
            raise ValueError(f"invalid conversation task ID: {task_id}")
        return task_id.replace("-", "_")

    @staticmethod
    def _generate_options(flowgraph_ir: dict[str, Any]) -> str:
        return ("qt_gui" if any(
            node["block_id"].startswith("qtgui_") for node in flowgraph_ir["nodes"]
        ) else "no_gui")

    @staticmethod
    def _binding(
        binding: dict[str, Any],
        assets: dict[str, dict[str, Any]],
        variables: dict[str, dict[str, Any]],
        dtype: str | None = None,
    ) -> str:
        kind = binding["kind"]
        if dtype == 'gui_hint':
            value = binding.get('value')
            if kind != 'literal' or (value is not None and not isinstance(value, str)):
                raise ValueError('GUI hint must be a literal layout string or null')
            layout = value.strip() if value else ''
            if not re.fullmatch(r'(?:[A-Za-z_]\w*(?:@\d+)?(?::)?)?(?:\d+(?:,\s*\d+){1,3})?', layout):
                raise ValueError('invalid GUI hint layout')
            return layout
        if kind == "literal":
            return _python_value(binding["value"])
        if kind == "variable_ref":
            variable_id = binding["variable_id"]
            if variable_id not in variables:
                raise ValueError(f"unknown variable: {variable_id}")
            return variable_id
        if kind == "asset_ref":
            asset_id = binding["asset_id"]
            if asset_id not in assets:
                raise ValueError(f"unknown asset: {asset_id}")
            return _python_value(os.path.expanduser(assets[asset_id]["path"]))
        if kind == "catalog_symbol":
            return binding["value"]
        raise ValueError(f"unsupported parameter binding: {kind}")

    def build(self, flowgraph_ir: dict[str, Any], task_id: str):
        graph_id = self._graph_id(task_id)
        # GNU Radio is an optional system dependency; importing this module stays cheap.
        try:
            from gnuradio import gr
            from gnuradio.grc.core.platform import Platform
        except ImportError as error:
            raise RuntimeError("GNU Radio GRC Python modules are not installed") from error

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
        platform.build_library()
        graph = platform.make_flow_graph()
        ir_id = flowgraph_ir["artifact"]["ir_id"]
        graph.options_block.params["id"].set_value(graph_id)
        graph.options_block.params["title"].set_value(f"Reviewer-cleared {task_id} ({ir_id})")
        graph.options_block.params["output_language"].set_value("python")
        graph.options_block.params["generate_options"].set_value(
            self._generate_options(flowgraph_ir)
        )
        graph.options_block.params["run_options"].set_value("run")

        assets = {asset["id"]: asset for asset in flowgraph_ir["assets"]}
        variables = {variable["id"]: variable for variable in flowgraph_ir["variables"]}
        for variable in flowgraph_ir["variables"]:
            block = graph.new_block("variable")
            if block is None:
                raise ValueError("installed GRC has no variable block")
            block.params["id"].set_value(variable["id"])
            block.params["value"].set_value(_python_value(variable["value"]))

        nodes = {}
        for node in flowgraph_ir["nodes"]:
            block = graph.new_block(node["block_id"])
            if block is None:
                raise ValueError(f"installed GRC has no block: {node['block_id']}")
            block.params["id"].set_value(node["id"])
            for parameter_id, binding in node["parameters"].items():
                if parameter_id not in block.params:
                    raise ValueError(
                        f"installed GRC block {node['block_id']} has no parameter: {parameter_id}"
                    )
                block.params[parameter_id].set_value(
                    self._binding(binding, assets, variables, block.params[parameter_id].dtype)
                )
            nodes[node["id"]] = block

        # Dynamic port multiplicity and dtype are evaluated from the actual block parameters.
        graph.rewrite()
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
    def _port(ports: list, endpoint: dict[str, str]):
        for port in ports:
            if port.key == endpoint["port"]:
                return port
        raise ValueError(
            f"installed GRC has no active port {endpoint['node']}:{endpoint['port']}"
        )

    def emit(self, flowgraph_ir: dict[str, Any], task_id: str, output: Path) -> dict[str, Any]:
        platform, graph = self.build(flowgraph_ir, task_id)
        output = Path(output)
        if output.name != f"{task_id}.grc":
            raise ValueError(f"GRC filename must match conversation task ID: {task_id}.grc")
        output.parent.mkdir(parents=True, exist_ok=True)

        # Save to a sibling temporary directory: an invalid export never replaces a result.
        with tempfile.TemporaryDirectory(prefix=".grc-", dir=output.parent) as directory:
            staged = Path(directory) / output.name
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
            generated = staged.read_bytes()
            if output.exists():
                if output.read_bytes() != generated:
                    raise ValueError(f"refusing to overwrite a different GRC file: {output}")
            else:
                os.replace(staged, output)

        return {
            "status": "grc_generated_uncompiled",
            "task_id": task_id,
            "flowgraph_ir_id": flowgraph_ir["artifact"]["ir_id"],
            "grc_output": str(output),
            "grc_sha256": hashlib.sha256(generated).hexdigest(),
            "generate_options": self._generate_options(flowgraph_ir),
            "checks": ["grc_object_validation", "grc_yaml_schema", "grc_round_trip"],
            "not_checked": ["grcc_compilation", "simulation", "runtime_safety"],
        }
