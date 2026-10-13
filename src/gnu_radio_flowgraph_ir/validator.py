from __future__ import annotations

import re
from typing import Any

from gnu_radio_artifact_schema import validate_flowgraph_draft

SIMPLE_DYNAMIC_TYPE = re.compile(
    r"^\$\{\s*([A-Za-z_][\w]*)(?:\.([A-Za-z_][\w]*))?\s*\}$"
)


class FlowgraphReferenceValidator:
    """Check catalog-backed structure without claiming DSP correctness."""

    def validate(
        self,
        document: dict[str, Any],
        block_index: dict[str, Any],
        environment: dict[str, Any],
    ) -> list[str]:
        validate_flowgraph_draft(document)
        self._check_snapshot_identity(document, block_index, environment)

        assets = self._unique_by_id(document["assets"], "asset")
        variables = self._unique_by_id(document["variables"], "variable")
        nodes = self._unique_by_id(document["nodes"], "node")
        blocks = {
            item.get("id"): item
            for item in block_index.get("blocks", [])
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        }

        selected_blocks: dict[str, dict[str, Any]] = {}
        for node_id, node in nodes.items():
            block_id = node["block_id"]
            block = blocks.get(block_id)
            if block is None:
                raise ValueError(f"unknown block id in flowgraph IR: {block_id}")
            selected_blocks[node_id] = block
            self._check_node_parameters(node, block, assets, variables)
            if block.get("semantics", {}).get("hardware_related") and not document[
                "hardware_binding"
            ]["required"]:
                raise ValueError(
                    f"node {node_id} uses hardware-related block {block_id} "
                    "but hardware_binding.required is false"
                )

        self._check_connections(document["connections"], nodes, selected_blocks, variables)
        self._check_graph_coverage(document["connections"], nodes)
        return [
            "flowgraph_schema",
            "block_snapshot_identity",
            "environment_snapshot_identity",
            "target_gnuradio_version",
            "unique_asset_variable_node_ids",
            "block_reference_existence",
            "parameter_reference_existence",
            "required_parameter_presence",
            "typed_binding_references",
            "typed_binding_compatibility",
            "catalog_symbol_membership",
            "port_reference_existence",
            "port_domain_compatibility",
            "port_dtype_compatibility",
            "graph_node_coverage",
            "hardware_binding_declaration",
        ]

    @staticmethod
    def _check_snapshot_identity(
        document: dict[str, Any],
        block_index: dict[str, Any],
        environment: dict[str, Any],
    ) -> None:
        provenance = document["provenance"]
        if provenance["block_snapshot_id"] != block_index.get("snapshot_id"):
            raise ValueError("block_snapshot_id does not match the current block index")
        if provenance["environment_snapshot_id"] != environment.get("snapshot_id"):
            raise ValueError(
                "environment_snapshot_id does not match the current environment snapshot"
            )
        installed_version = environment.get("gnuradio_version")
        if installed_version and document["target"]["gnuradio_version"] != installed_version:
            raise ValueError(
                "target.gnuradio_version does not match the current environment"
            )

    @staticmethod
    def _unique_by_id(items: list[dict[str, Any]], label: str) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for item in items:
            item_id = item["id"]
            if item_id in result:
                raise ValueError(f"duplicate {label} id: {item_id}")
            result[item_id] = item
        return result

    def _check_node_parameters(
        self,
        node: dict[str, Any],
        block: dict[str, Any],
        assets: dict[str, dict[str, Any]],
        variables: dict[str, dict[str, Any]],
    ) -> None:
        definitions = {
            item.get("id"): item
            for item in block.get("parameters", [])
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        }
        bindings = node["parameters"]
        unknown = sorted(set(bindings) - set(definitions))
        if unknown:
            raise ValueError(
                f"node {node['id']} contains unknown parameter(s): {', '.join(unknown)}"
            )
        missing = sorted(
            parameter_id
            for parameter_id, definition in definitions.items()
            if not definition.get("has_default", False) and parameter_id not in bindings
        )
        if missing:
            raise ValueError(
                f"node {node['id']} is missing required parameter(s): {', '.join(missing)}"
            )

        for parameter_id, binding in bindings.items():
            definition = definitions[parameter_id]
            kind = binding["kind"]
            dtype = str(definition.get("dtype", ""))
            if kind == "variable_ref" and binding["variable_id"] not in variables:
                raise ValueError(
                    f"node {node['id']} parameter {parameter_id} references unknown "
                    f"variable: {binding['variable_id']}"
                )
            if dtype.startswith("file_") and kind != "asset_ref":
                raise ValueError(
                    f"node {node['id']} parameter {parameter_id} must use an asset_ref binding"
                )
            if kind == "asset_ref":
                if binding["asset_id"] not in assets:
                    raise ValueError(
                        f"node {node['id']} parameter {parameter_id} references unknown "
                        f"asset: {binding['asset_id']}"
                    )
                if not dtype.startswith("file_"):
                    raise ValueError(
                        f"node {node['id']} parameter {parameter_id} is not a file parameter"
                    )
                expected_direction = {
                    "file_open": "input",
                    "file_save": "output",
                }.get(dtype)
                if (
                    expected_direction is not None
                    and assets[binding["asset_id"]]["direction"] != expected_direction
                ):
                    raise ValueError(
                        f"node {node['id']} parameter {parameter_id} requires an "
                        f"{expected_direction} asset"
                    )

            expected_type = {
                "int": "integer",
                "short": "integer",
                "byte": "integer",
                "bool": "boolean",
                "string": "string",
                "float": "number",
                "real": "number",
            }.get(dtype)
            if expected_type is not None and kind in {"literal", "variable_ref"}:
                actual_type = (
                    binding["value_type"]
                    if kind == "literal"
                    else variables[binding["variable_id"]]["value_type"]
                )
                compatible = actual_type == expected_type or (
                    expected_type == "number" and actual_type == "integer"
                )
                if not compatible:
                    raise ValueError(
                        f"node {node['id']} parameter {parameter_id} expects {expected_type}, "
                        f"got {actual_type}"
                    )

            options = definition.get("options") or []
            if options:
                if kind != "catalog_symbol":
                    raise ValueError(
                        f"node {node['id']} parameter {parameter_id} must use "
                        "a catalog_symbol binding"
                    )
                if binding["value"] not in options:
                    raise ValueError(
                        f"node {node['id']} parameter {parameter_id} has unknown "
                        f"catalog symbol: {binding['value']}"
                    )
            elif kind == "catalog_symbol" and binding["value"] != str(
                definition.get("default")
            ):
                raise ValueError(
                    f"node {node['id']} parameter {parameter_id} uses a catalog symbol "
                    "that is not recorded by the block catalog"
                )

    def _check_connections(
        self,
        connections: list[dict[str, Any]],
        nodes: dict[str, dict[str, Any]],
        selected_blocks: dict[str, dict[str, Any]],
        variables: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        for connection in connections:
            source = connection["from"]
            target = connection["to"]
            if source["node"] not in nodes:
                raise ValueError(f"connection references unknown source node: {source['node']}")
            if target["node"] not in nodes:
                raise ValueError(f"connection references unknown target node: {target['node']}")
            if source == target:
                raise ValueError("a connection cannot directly connect a port to itself")

            source_port = self._port(
                selected_blocks[source["node"]], "outputs", source["port"], source["node"]
            )
            target_port = self._port(
                selected_blocks[target["node"]], "inputs", target["port"], target["node"]
            )
            if source_port.get("domain") != target_port.get("domain"):
                raise ValueError(
                    f"connection domain mismatch: {source['node']}:{source['port']} -> "
                    f"{target['node']}:{target['port']}"
                )

            source_dtype = self._resolved_dtype(
                source_port, nodes[source["node"]], selected_blocks[source["node"]]
            )
            target_dtype = self._resolved_dtype(
                target_port, nodes[target["node"]], selected_blocks[target["node"]]
            )
            if source_dtype and target_dtype and not self._compatible_dtype(source_dtype, target_dtype):
                raise ValueError(
                    f"connection dtype mismatch ({source_dtype} -> {target_dtype}): "
                    f"{source['node']}:{source['port']} -> {target['node']}:{target['port']}"
                )
            source_vlen = self._resolved_vlen(source_port, nodes[source["node"]], selected_blocks[source["node"]], variables or {})
            target_vlen = self._resolved_vlen(target_port, nodes[target["node"]], selected_blocks[target["node"]], variables or {})
            if source_vlen is not None and target_vlen is not None and source_vlen != target_vlen:
                raise ValueError(f"connection vector length mismatch ({source_vlen} -> {target_vlen}): {source['node']}:{source['port']} -> {target['node']}:{target['port']}")

    @staticmethod
    def _compatible_dtype(source, target):
        if source == target:
            return True
        try:
            from gnuradio.grc.core.Constants import ALIASES_OF, TYPE_TO_SIZEOF
        except ImportError:
            return False
        # Match installed GRC aliases and item widths (e.g. UHD fc32 → complex).
        return source in ALIASES_OF.get(target, set()) and TYPE_TO_SIZEOF.get(source) == TYPE_TO_SIZEOF.get(target)

    @staticmethod
    def _resolved_vlen(port, node, block, variables):
        value = port.get("vlen", 1)
        match = SIMPLE_DYNAMIC_TYPE.fullmatch(str(value))
        if match and not match.group(2):
            parameter = next((p for p in block.get("parameters", []) if p["id"] == match.group(1)), None)
            if parameter is None: return None
            binding = node["parameters"].get(parameter["id"])
            if binding and binding["kind"] == "variable_ref":
                value = variables.get(binding["variable_id"], {}).get("value")
            elif binding and binding["kind"] in {"literal", "catalog_symbol"}:
                value = binding["value"]
            else: value = parameter.get("default")
        # Only resolve observed integer lengths; never evaluate GRC/Python expressions.
        if isinstance(value, bool): return None
        if isinstance(value, int): return value
        if isinstance(value, str) and value.isdigit(): return int(value)
        return None

    @staticmethod
    def _port(
        block: dict[str, Any], direction: str, port_id: str, node_id: str
    ) -> dict[str, Any]:
        for port in block.get(direction, []):
            if isinstance(port, dict) and port.get("id") == port_id:
                return port
        singular = "output" if direction == "outputs" else "input"
        raise ValueError(f"node {node_id} has no {singular} port: {port_id}")

    @staticmethod
    def _selected_parameter_value(
        node: dict[str, Any], parameter: dict[str, Any]
    ) -> Any:
        binding = node["parameters"].get(parameter["id"])
        if binding is None:
            return parameter.get("default")
        if binding["kind"] in {"literal", "catalog_symbol"}:
            return binding["value"]
        return None

    def _resolved_dtype(
        self,
        port: dict[str, Any],
        node: dict[str, Any],
        block: dict[str, Any],
    ) -> str | None:
        dtype = str(port.get("dtype", ""))
        match = SIMPLE_DYNAMIC_TYPE.fullmatch(dtype)
        if match is None:
            return dtype or None
        parameter = next(
            (
                item
                for item in block.get("parameters", [])
                if isinstance(item, dict) and item.get("id") == match.group(1)
            ),
            None,
        )
        if parameter is None:
            return None
        selected = self._selected_parameter_value(node, parameter)
        if selected is None:
            return None
        attribute = match.group(2)
        if attribute is None:
            return str(selected)
        options = parameter.get("options") or []
        attributes = parameter.get("option_attributes", {}).get(attribute, [])
        try:
            return str(attributes[options.index(str(selected))])
        except (ValueError, IndexError):
            return None

    @staticmethod
    def _check_graph_coverage(
        connections: list[dict[str, Any]], nodes: dict[str, dict[str, Any]]
    ) -> None:
        if len(nodes) <= 1:
            return
        referenced = {
            endpoint["node"]
            for connection in connections
            for endpoint in (connection["from"], connection["to"])
        }
        orphaned = sorted(set(nodes) - referenced)
        if orphaned:
            raise ValueError(f"orphan node(s) are not connected: {', '.join(orphaned)}")
