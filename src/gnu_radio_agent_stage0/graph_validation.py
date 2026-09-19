from __future__ import annotations

from collections import defaultdict
from typing import Any

from .catalog import Catalog, Record
from .diagnostics import Diagnostic


class GraphValidator:
    """Validate fragment DAGs and typed endpoint connections independently."""

    def validate(self, catalog: Catalog) -> list[Diagnostic]:
        diagnostics: list[Diagnostic] = []
        for fragment in catalog.by_kind("Fragment"):
            diagnostics.extend(self.validate_fragment(fragment, catalog))
        return sorted(diagnostics)

    def validate_fragment(self, fragment: Record, catalog: Catalog) -> list[Diagnostic]:
        spec = fragment.document["spec"]
        node_ids = [node["id"] for node in spec["nodes"]]
        nodes = {node["id"]: node for node in spec["nodes"]}
        adjacency: dict[str, set[str]] = defaultdict(set)
        diagnostics: list[Diagnostic] = []
        if len(node_ids) != len(nodes):
            diagnostics.append(Diagnostic("graph.duplicate_node", "fragment node ids must be unique", str(fragment.source), "$/spec/nodes"))
        for direction, key, capability_direction in (("input", "external_inputs", "inputs"), ("output", "external_outputs", "outputs")):
            for index, external in enumerate(spec.get(key, [])):
                node_id, port_name = self._split(external["maps_to"])
                internal = self._port(catalog, nodes[node_id], capability_direction, port_name) if node_id in nodes else None
                if internal is None:
                    diagnostics.append(Diagnostic("graph.external_port_missing", f"external {direction} maps to unknown endpoint {external['maps_to']!r}", str(fragment.source), f"$/spec/{key}/{index}/maps_to"))
                elif not self._compatible(external, internal):
                    diagnostics.append(Diagnostic("graph.external_contract_mismatch", f"external {direction} is incompatible with {external['maps_to']!r}", str(fragment.source), f"$/spec/{key}/{index}"))
        for index, edge in enumerate(spec["connections"]):
            source_node, source_port = self._split(edge["from"])
            target_node, target_port = self._split(edge["to"])
            if source_node not in nodes or target_node not in nodes:
                diagnostics.append(Diagnostic("graph.node_missing", f"connection references unknown node: {edge}", str(fragment.source), f"$/spec/connections/{index}"))
                continue
            adjacency[source_node].add(target_node)
            source_contract = self._port(catalog, nodes[source_node], "outputs", source_port)
            target_contract = self._port(catalog, nodes[target_node], "inputs", target_port)
            if source_contract is None or target_contract is None:
                missing = edge["from"] if source_contract is None else edge["to"]
                diagnostics.append(Diagnostic("graph.port_missing", f"unknown endpoint {missing!r}", str(fragment.source), f"$/spec/connections/{index}"))
            elif not self._compatible(source_contract, target_contract):
                diagnostics.append(Diagnostic("graph.contract_mismatch", f"incompatible connection {edge['from']} -> {edge['to']}", str(fragment.source), f"$/spec/connections/{index}"))
        if self._has_cycle(nodes, adjacency):
            diagnostics.append(Diagnostic("graph.cycle", "fragment topology must be acyclic", str(fragment.source), "$/spec/connections"))
        return diagnostics

    @staticmethod
    def _split(endpoint: str) -> tuple[str, str]:
        node, separator, port = endpoint.partition(".")
        return (node, port) if separator else ("", "")

    @staticmethod
    def _port(catalog: Catalog, node: dict[str, Any], direction: str, name: str) -> dict[str, Any] | None:
        record = catalog.get(node["capability"])
        if record is None:
            return None
        return next((port for port in record.document["spec"].get(direction, []) if port["name"] == name), None)

    @staticmethod
    def _compatible(source: dict[str, Any], target: dict[str, Any]) -> bool:
        return all(source.get(field) == target.get(field) for field in ("domain", "dtype", "semantic"))

    @staticmethod
    def _has_cycle(nodes: dict[str, Any], adjacency: dict[str, set[str]]) -> bool:
        white, gray, black = 0, 1, 2
        colors = {node: white for node in nodes}

        def visit(node: str) -> bool:
            colors[node] = gray
            for neighbor in adjacency[node]:
                if colors[neighbor] == gray or (colors[neighbor] == white and visit(neighbor)):
                    return True
            colors[node] = black
            return False

        return any(colors[node] == white and visit(node) for node in nodes)
