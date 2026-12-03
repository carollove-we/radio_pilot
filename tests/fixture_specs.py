"""Small declarations shared by workflow tests; no legacy fixture conversion."""


def tone_fixture(
    asset_id="iq_input",
    *,
    count=128,
    frequency=1000,
    amplitude=0.25,
    rate=48000,
    format="cf32_le",
    real=False,
    offset=0,
):
    nodes = [
        {
            "id": "tone",
            "op": "tone",
            "args": {
                "count": count,
                "frequency_hz": frequency,
                "amplitude": amplitude,
                "real": real,
            },
        }
    ]
    output = "tone"
    if offset:
        nodes.extend(
            [
                {
                    "id": "offset",
                    "op": "constant",
                    "args": {"count": count, "value": offset},
                },
                {"id": "signal", "op": "add", "args": {"inputs": ["tone", "offset"]}},
            ]
        )
        output = "signal"
    return {
        "asset_id": asset_id,
        "sample_format": format,
        "sample_rate_hz": rate,
        "nodes": nodes,
        "output": output,
    }


def set_tone(spec, *, count=None, frequency=None, amplitude=None, offset=None):
    for node in spec["nodes"]:
        args = node["args"]
        if count is not None and node["op"] in {"tone", "constant"}:
            args["count"] = count
        if node["op"] == "tone":
            if frequency is not None:
                args["frequency_hz"] = frequency
            if amplitude is not None:
                args["amplitude"] = amplitude
        if node["id"] == "offset" and offset is not None:
            args["value"] = offset
    return spec
