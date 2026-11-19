"""File encodings belong to assets; stream dtypes describe decoded samples."""

import math
import re

ENCODINGS = ("f32_le", "cf32_le", "wav_pcm16")


def encodings(format_name):
    """Interpret saved labels without rewriting content covered by an IR ID."""
    if not format_name:
        return None
    if isinstance(format_name, list):
        return set(format_name)
    label = format_name.lower().strip().replace("-", "_")
    if label in ENCODINGS:
        return {label}
    if "wav" in label:
        if any(word in label for word in ("f64", "float64", "double")):
            return {"wav_float64"}
        if "f32" in label or "float" in label:
            return {"wav_float32"}
        bits = re.search(r"pcm[_ ]*(?:s|u)?(8|16|24|32)", label)
        return {"wav_pcm" + bits[1]} if bits else {"wav_pcm16"}
    if any(
        word in label
        for word in ("cf32", "complex64", "complex_f32", "complex_float32")
    ):
        return {"cf32_le"}
    if any(word in label for word in ("f32", "float32")):
        return {"f32_le"}
    return {label}


def timing(asset):
    result = {
        key: asset.get("metadata", {})[key]
        for key in ("sample_rate_hz", "channels")
        if key in asset.get("metadata", {})
    }
    # Older assets kept their WAV header requirements in the format label.
    label = asset.get("format", "")
    label = label.lower() if isinstance(label, str) else ""
    rate = re.search(r"\b(\d+(?:\.\d+)?)\s*hz\b", label)
    if rate:
        result.setdefault("sample_rate_hz", float(rate[1]))
    if "mono" in label:
        result.setdefault("channels", 1)
    elif "stereo" in label:
        result.setdefault("channels", 2)
    rate, channels = result.get("sample_rate_hz"), result.get("channels")
    if rate is not None and (
        type(rate) not in (int, float) or not math.isfinite(rate) or rate <= 0
    ):
        raise ValueError(
            f"asset {asset['id']} sample_rate_hz must be finite and positive"
        )
    if channels is not None and (type(channels) is not int or channels < 1):
        raise ValueError(f"asset {asset['id']} channels must be a positive integer")
    return result


def parameter_value(node, name, graph, default=None):
    binding = node.get("parameters", {}).get(name, {})
    if binding.get("kind") == "variable_ref":
        binding = next(
            (
                value
                for value in graph["variables"]
                if value["id"] == binding["variable_id"]
            ),
            {},
        )
    return binding.get("value", default)


def input_contracts(graph, ports):
    contracts = []
    for asset in graph["assets"]:
        if asset["direction"] != "input":
            continue
        declared = encodings(asset.get("format"))
        required = set(declared) if declared is not None else None
        constraints = []
        limits = timing(asset)
        for node in graph["nodes"]:
            for name, binding in node["parameters"].items():
                if (
                    binding.get("kind") != "asset_ref"
                    or binding["asset_id"] != asset["id"]
                ):
                    continue
                reader = {"node_id": node["id"], "parameter": name}
                accepted = declared
                if node["block_id"] == "blocks_wavfile_source":
                    accepted = {
                        "wav_pcm8",
                        "wav_pcm16",
                        "wav_pcm24",
                        "wav_pcm32",
                        "wav_float32",
                        "wav_float64",
                    }
                    channels = parameter_value(node, "nchan", graph, 1)
                    reader["channels"] = channels
                    if "channels" in limits and limits["channels"] != channels:
                        accepted = set()
                    limits.setdefault("channels", channels)
                elif node["block_id"] == "blocks_file_source":
                    dtype = next(
                        iter(ports.get(node["id"], {}).get("outputs", [])), {}
                    ).get("dtype")
                    accepted = {
                        {
                            "float": "f32_le",
                            "complex": "cf32_le",
                            "short": "s16_le",
                            "int": "s32_le",
                            "byte": "u8",
                        }.get(dtype, "unknown_raw")
                    }
                elif node["block_id"] == "blocks_file_meta_source":
                    accepted = {"gnuradio_metadata"}
                reader["accepted_encodings"] = (
                    sorted(accepted) if accepted is not None else None
                )
                reader["basis"] = (
                    "reader_interface"
                    if node["block_id"]
                    in {
                        "blocks_file_source",
                        "blocks_wavfile_source",
                        "blocks_file_meta_source",
                    }
                    else "asset_declaration"
                )
                constraints.append(reader)
                if accepted is not None:
                    required = (
                        set(accepted) if required is None else required & accepted
                    )
        allowed = sorted(set(ENCODINGS) & required) if required is not None else []
        status = "ready" if allowed else "unsupported_encoding"
        if required is None:
            status = "encoding_unspecified"
        elif not required:
            status = "format_conflict"
        contracts.append(
            {
                "asset_id": asset["id"],
                "declared_format": asset.get("format"),
                "required_encodings": sorted(required)
                if required is not None
                else None,
                "allowed_encodings": allowed,
                "readers": constraints,
                "status": status,
                **limits,
            }
        )
    return contracts
