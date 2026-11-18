"""Conservative stream-lifecycle hints; never execute user code to infer EOF."""

import ast


def graph_lifecycle(ir, index=None):
    definitions = {block["id"]: block for block in (index or {}).get("blocks", [])}
    nodes = {node["id"]: node for node in ir.get("nodes", [])}
    variables = {item["id"]: item["value"] for item in ir.get("variables", [])}
    parents = {name: set() for name in nodes}
    children = {name: set() for name in nodes}
    for edge in ir.get("connections", []):
        source, target = edge["from"]["node"], edge["to"]["node"]
        if not (edge["from"]["port"].isdigit() and edge["to"]["port"].isdigit()):
            return {
                "kind": "unknown",
                "reason": "Message-driven completion requires an explicit waiting choice.",
            }
        parents[target].add(source)
        children[source].add(target)

    pending = {name: len(incoming) for name, incoming in parents.items()}
    ready = [name for name, count in pending.items() if count == 0]
    for name in ready:
        for target in children[name]:
            pending[target] -= 1
            if pending[target] == 0:
                ready.append(target)
    if len(ready) != len(nodes):
        return {
            "kind": "unknown",
            "reason": "Feedback cycles prevent static EOF classification.",
        }

    def parameter(node, name):
        binding = node.get("parameters", {}).get(name, {})
        if not binding:
            entry = next(
                (
                    item
                    for item in definitions.get(node["block_id"], {}).get(
                        "parameters", []
                    )
                    if item["id"] == name
                ),
                {},
            )
            if entry.get("has_default"):
                try:
                    return ast.literal_eval(str(entry["default"]))
                except (ValueError, SyntaxError):
                    return None
        if binding.get("kind") == "variable_ref":
            return variables.get(binding["variable_id"])
        if binding.get("kind") == "catalog_symbol" and binding.get("value") in {
            "True",
            "False",
        }:
            return binding["value"] == "True"
        return binding.get("value")

    memo = {}
    for name in ready:
        node = nodes[name]
        block = node["block_id"]
        value = "unknown"
        if block == "blocks_head":
            count = parameter(node, "num_items")
            if type(count) in (int, float) and count >= 0:
                value = "finite"
        elif block in {
            "blocks_file_source",
            "blocks_wavfile_source",
            "blocks_vector_source_x",
        }:
            repeat = parameter(node, "repeat")
            if type(repeat) is bool:
                value = "continuous" if repeat else "finite"
        elif not parents[name] and (
            block
            in {"analog_sig_source_x", "analog_noise_source_x", "blocks_null_source"}
            or (
                block.startswith(("uhd_", "soapy_", "osmosdr_", "iio_", "audio_"))
                and "source" in block
            )
        ):
            value = "continuous"
        elif parents[name]:
            upstream = {memo[parent] for parent in parents[name]}
            # Native stream consumers terminate at EOF. EPB code and mixed
            # finite/continuous inputs may have custom scheduler behavior.
            if block != "epy_block" and upstream == {"finite"}:
                value = "finite"
            elif block.startswith(
                ("blocks_", "analog_", "qtgui_", "audio_", "uhd_", "soapy_")
            ) and upstream == {"continuous"}:
                value = "continuous"
        memo[name] = value

    outcomes = {memo[name] for name in nodes if not children[name]}
    kind = (
        "continuous"
        if "continuous" in outcomes
        else "finite"
        if outcomes == {"finite"}
        else "unknown"
    )
    return {
        "kind": kind,
        "reason": {
            "finite": "All stream branches end at known EOF or sample limits.",
            "continuous": "A continuous stream branch requires Stop, window close or a time limit.",
            "unknown": "Custom blocks, message paths or unresolved branches prevent proving completion; auto uses background.",
        }[kind],
    }


def completion_policy(context, requested="auto"):
    if requested != "auto":
        return requested
    lifecycle = graph_lifecycle(context.get("ir", {}), context.get("index"))
    return (
        "window_close"
        if context.get("gui") and lifecycle["kind"] != "finite"
        else "eof"
    )


def waiting_policy(plan, duration, requested="auto"):
    if requested != "auto":
        return requested
    return (
        "wait"
        if duration is not None
        or (
            plan["lifecycle"]["kind"] == "finite" and plan["completion_policy"] == "eof"
        )
        else "background"
    )
