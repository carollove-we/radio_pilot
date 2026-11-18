"""File assets used by the flowgraph's block parameters."""


def bound_asset_ids(graph):
    return {
        binding["asset_id"]
        for node in graph["nodes"]
        for binding in node["parameters"].values()
        if binding["kind"] == "asset_ref"
    }
