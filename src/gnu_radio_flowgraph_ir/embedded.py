"""Embedded Python is part of the original IR, with a declared port contract."""

import ast
import copy
import math

EPB_ID = "epy_block"
PORT_FIELDS = ("id", "domain", "dtype", "vlen")


def expand_embedded_nodes(document: dict) -> dict:
    nodes = document.get("nodes")
    if not isinstance(nodes, list):
        return document
    defined = {
        node.get("id"): node["embedded_python"]
        for node in nodes
        if isinstance(node, dict)
        and node.get("block_id") == EPB_ID
        and isinstance(node.get("embedded_python"), dict)
    }
    for node in nodes:
        if not isinstance(node, dict) or "original_epb" not in node:
            continue
        reference = node.pop("original_epb")
        if node.get("block_id") != EPB_ID:
            raise ValueError(f"original_epb requires block_id={EPB_ID}")
        if "embedded_python" in node:
            raise ValueError(
                f"EPB {node.get('id')} cannot declare both embedded_python and original_epb"
            )
        if reference not in defined:
            raise ValueError(
                f"EPB {node.get('id')} original_epb must reference an epy_block with embedded_python in this flowgraph: {reference}"
            )
        node["embedded_python"] = copy.deepcopy(defined[reference])
    return document


def _finite(value):
    if isinstance(value, list):
        return all(_finite(item) for item in value)
    if isinstance(value, dict):
        return all(_finite(item) for item in value.values())
    return not isinstance(value, float) or math.isfinite(value)


def resolve_embedded_parameters(node, variables, assets):
    parameters = {}
    for name, binding in node["parameters"].items():
        kind = binding["kind"]
        if kind == "variable_ref":
            variable_id = binding["variable_id"]
            binding = variables.get(variable_id)
            if binding is None:
                raise ValueError(f"EPB {node['id']} parameter {name} uses unknown variable {variable_id}")
        elif kind == "asset_ref":
            if binding["asset_id"] not in assets:
                raise ValueError(f"EPB {node['id']} parameter {name} uses unknown asset {binding['asset_id']}")
            parameters[name] = dict(binding)
            continue
        elif kind != "literal":
            raise ValueError(f"EPB {node['id']} parameter {name} requires a literal, variable_ref or asset_ref")
        value = binding["value"]
        value_type = binding["value_type"]
        if not _finite(value):
            raise ValueError(f"EPB {node['id']} parameter {name} requires finite values")
        if value_type == "integer":
            value = int(value)
        parameters[name] = {"kind": "literal", "value_type": value_type, "value": value}
    return parameters


def embedded_ports(node, parameters, assets):
    definition = node.get("embedded_python")
    if definition is None:
        raise ValueError(f"EPB {node['id']} requires embedded_python")
    result = {}
    for direction in ("inputs", "outputs"):
        result[direction] = []
        for port in definition[direction]:
            vlen = port["vlen"]
            if isinstance(vlen, dict):
                name = vlen["parameter_ref"]
                binding = parameters.get(name)
                if not binding or binding.get("value_type") != "integer" or binding["value"] < 1:
                    raise ValueError(f"EPB {node['id']} {direction} port {port['id']} vlen requires a positive integer parameter: {name}")
                vlen = binding["value"]
            result[direction].append({
                **port,
                "label": port.get("label", port["id"]),
                "vlen": int(vlen),
                "optional": port["domain"] == "message",
            })
    if parameters:
        result["parameter_types"] = {}
        result["parameter_values"] = {}
        for name, binding in parameters.items():
            if binding["kind"] == "asset_ref":
                asset = assets[binding["asset_id"]]
                result["parameter_types"][name] = "file_open" if asset["direction"] == "input" else "file_save"
            else:
                result["parameter_types"][name] = binding["value_type"]
                result["parameter_values"][name] = binding["value"]
    return result


def embedded_constructor(node):
    tree = ast.parse(node["embedded_python"]["source"], filename=f"EPB {node['id']}")
    classes = [item for item in tree.body if isinstance(item, ast.ClassDef) and item.name == "blk"]
    constructors = [
        item.args for cls in classes for item in cls.body
        if isinstance(item, ast.FunctionDef) and item.name == "__init__"
    ]
    prefix = f"EPB {node['id']} with parameters"
    if len(classes) != 1 or len(constructors) != 1:
        raise ValueError(f"{prefix} requires class blk with an explicit __init__")
    args = constructors[0]
    if not args.args or args.posonlyargs or args.kwonlyargs or args.vararg or args.kwarg:
        raise ValueError(f"{prefix} requires named positional constructor arguments")
    names = {arg.arg for arg in args.args[1:]}
    expected = set(node["parameters"])
    if names != expected:
        raise ValueError(f"{prefix} must bind all constructor arguments: expected {sorted(names)}, got {sorted(expected)}")
    return tree, args


def validate_embedded(node, ports):
    for direction in ("inputs", "outputs"):
        entries = ports[direction]
        if len({port["id"] for port in entries}) != len(entries):
            raise ValueError(f"EPB {node['id']} has duplicate {direction} port IDs")
        for port in entries:
            message = port["domain"] == "message"
            if message != (port["dtype"] == "message") or (message and port["vlen"] != 1):
                raise ValueError(f"EPB {node['id']} has an invalid {direction} port: {port['id']}")
    try:
        compile(node["embedded_python"]["source"], f"EPB {node['id']}", "exec")
    except (SyntaxError, ValueError) as error:
        raise ValueError(f"EPB {node['id']} has invalid Python source: {error}") from error
    if node["parameters"]:
        embedded_constructor(node)
