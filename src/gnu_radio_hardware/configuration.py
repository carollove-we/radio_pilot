"""Derive probe requests from the reviewed IR and installed block definitions."""

import ast
import math
import re
from pathlib import Path

import yaml

from .capabilities import backend_for


def number(value, label, *, integer=False):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise ValueError(f"{label} must be a finite literal number")
    if integer and int(value) != value:
        raise ValueError(f"{label} must be an integer")
    return int(value) if integer else float(value)


def selectors(text):
    """Deliberately reject ambiguous/repeated address fields and default devices."""
    if not isinstance(text, str):
        raise TypeError("device arguments must be a literal string")
    result = {}
    for field in text.split(","):
        if not field.strip():
            continue
        key, sep, value = field.strip().partition("=")
        if not sep or not key or not value or key in result:
            raise ValueError("ambiguous device arguments")
        result[key] = value
    return result


def requests(ir, index, environment, *, for_review=False):
    """Resolve configuration from the IR. Review uses only frozen definitions and selectors."""
    blocks = {b["id"]: b for b in index["blocks"]}
    variables = {v["id"]: v["value"] for v in ir["variables"]}
    devices = {d["device_id"]: d for d in environment["devices"]}
    bound = [
        devices[b["device_id"]]
        for b in ir["hardware_binding"]["devices"]
        if b["device_id"] in devices
    ]
    result, errors = (
        [],
        [
            {
                "node_id": None,
                "message": f"bound device missing from scan: {b['device_id']}",
            }
            for b in ir["hardware_binding"]["devices"]
            if b["device_id"] not in devices
        ],
    )
    for node in ir["nodes"]:
        block = blocks.get(node["block_id"], {})
        name = node["block_id"]
        if not (
            block.get("semantics", {}).get("hardware_related")
            or name.startswith(("uhd_", "soapy_", "osmosdr_", "iio_", "audio_"))
        ):
            continue
        try:
            params = {p["id"]: p for p in block["parameters"]}

            def value(key, fallback=None, *, node=node, params=params):
                parameter = params.get(key)
                binding = node["parameters"].get(key)
                if binding:
                    if binding["kind"] == "literal":
                        return binding["value"]
                    if binding["kind"] == "variable_ref":
                        return variables[binding["variable_id"]]
                    if binding["kind"] != "catalog_symbol" or not parameter:
                        raise ValueError(f"unresolved hardware parameter: {key}")
                    raw = binding["value"]
                    options = parameter.get("options", [])
                    if raw not in options and raw != str(parameter.get("default")):
                        raise ValueError(
                            f"{key}: symbol is not in the installed catalog"
                        )
                else:
                    if parameter is None:
                        return fallback
                    raw = (
                        parameter.get("default")
                        if parameter.get("has_default")
                        else None
                    )
                    if raw is None:
                        raw = (
                            parameter["options"][0] if parameter.get("options") else ""
                        )
                if parameter["dtype"] == "enum":
                    return raw
                if not isinstance(raw, str):
                    return raw
                if (
                    parameter["dtype"] == "string"
                    and binding
                    and binding["kind"] == "catalog_symbol"
                    and raw in parameter.get("options", [])
                ):
                    return raw
                if raw in variables:
                    return variables[raw]
                try:
                    return ast.literal_eval(raw)
                except (SyntaxError, ValueError):
                    if parameter["dtype"] in ("string", "enum"):
                        return raw
                    raise ValueError(f"unresolved block default: {key}={raw}")

            backend = backend_for(name)
            if backend == "alsa":
                pcm = value("device_name", "")
                if not for_review:
                    from .audio import output_device

                    pcm = output_device(pcm)
                count = number(
                    value("num_inputs", 1), "audio input count", integer=True
                )
                rate = number(value("samp_rate"), "audio sample rate", integer=True)
                if not 1 <= count <= 32 or rate <= 0:
                    raise ValueError(
                        "audio requires 1..32 inputs and a positive integer sample rate"
                    )
                if for_review and pcm == "":
                    # The effective default PCM depends on the execution host.
                    continue
                if not isinstance(pcm, str):
                    raise ValueError("audio PCM must be a literal string")
                candidates = [
                    d
                    for d in bound
                    if d.get("kind") == "audio"
                    and d.get("driver") == "alsa"
                    and "output" in d.get("capabilities", [])
                    and d.get("address") == pcm.replace("plughw:", "hw:", 1)
                ]
                if len(candidates) != 1:
                    raise ValueError(
                        f"audio PCM {pcm!r} must identify one scanned, IR-bound playback device"
                    )
                result.append(
                    {
                        "node_id": node["id"],
                        "block_id": name,
                        "backend": backend,
                        "driver": "alsa",
                        "device_id": candidates[0]["device_id"],
                        "pcm": pcm,
                        "direction": "playback",
                        "channels": list(range(count)),
                        "sample_rate_hz": rate,
                        "frequencies_hz": [],
                    }
                )
                continue
            if backend == "iio":
                from .iio import validate_uri

                uri = validate_uri(value("uri"))
                candidates = [d for d in devices.values() if (
                    d.get("kind") == "sdr" and d.get("driver") == "iio"
                    and d.get("discovery_backend") == "iio" and d.get("address") == uri
                )]
                if len(candidates) != 1 or candidates[0] not in bound:
                    raise ValueError("IIO URI must identify exactly one scanned, IR-bound device")
                candidate = candidates[0]
                direction = "rx" if name.endswith("_source") else "tx"
                if candidate.get("direction_status") != "verified" or direction not in candidate.get("capabilities", []):
                    raise ValueError(f"IIO {direction.upper()} stream direction is not verified/supported")
                if name.startswith("iio_pluto_"):
                    channels = [0]
                else:
                    flags = [value(f"{direction}{i}_en") for i in (1, 2)]
                    if any(type(flag) is not bool for flag in flags):
                        raise ValueError("IIO channel enable flags must be literal booleans")
                    channels = [index for index, flag in enumerate(flags) if flag]
                if not channels:
                    raise ValueError("IIO requires at least one enabled IQ channel")
                rate = number(value("samplerate"), "IIO sample rate", integer=True)
                frequency = number(value("frequency"), "IIO frequency", integer=True)
                filter_source = value("filter_source", "'Auto'")
                if isinstance(filter_source, str) and filter_source.startswith(("'", '"')):
                    filter_source = ast.literal_eval(filter_source)
                if filter_source not in {"Off", "Auto", "File", "Design"}:
                    raise ValueError(f"unsupported IIO filter_source: {filter_source!r}")
                if rate <= 0 or frequency < 0:
                    raise ValueError("IIO sample rate must be positive and frequency nonnegative")
                extra = {}
                if filter_source == "Design":
                    extra["fpass_hz"] = number(value("fpass", 0), "IIO filter fpass")
                    extra["fstop_hz"] = number(value("fstop", 0), "IIO filter fstop")
                elif filter_source == "File":
                    filter_binding = node["parameters"].get("filter")
                    assets_by_id = {a["id"]: a for a in ir.get("assets", [])}
                    if filter_binding and filter_binding.get("kind") == "asset_ref":
                        asset = assets_by_id.get(filter_binding.get("asset_id"))
                        filter_path = asset.get("path", "") if isinstance(asset, dict) else ""
                    else:
                        raw_filter = value("filter", "")
                        filter_path = raw_filter if isinstance(raw_filter, str) else ""
                    if not filter_path.strip():
                        raise ValueError("IIO filter_source='File' requires a non-empty filter file")
                    extra["filter_path"] = filter_path.strip()
                result.append({
                    "node_id": node["id"], "block_id": name, "backend": "iio", "driver": "iio",
                    "device_id": candidate["device_id"], "uri": uri,
                    "serial": candidate.get("serial"), "model": candidate.get("model", "AD936x IIO radio"),
                    "direction": direction, "channels": channels,
                    "sample_rate_hz": rate, "frequencies_hz": [frequency] * len(channels),
                    "cpu_format": value("type"),
                    "filter_source": filter_source,
                    **extra,
                })
                continue
            if backend == "uhd":
                backend, driver = "uhd", "uhd"
                # Range queries cannot validate alternate clocks/subdevice mappings
                # without changing hardware settings; fail closed for preflight.
                if not for_review and (
                    value("num_mboards") != 1
                    or value("clock_rate") != 0
                    or value("sd_spec0")
                ):
                    raise ValueError(
                        "alternate motherboard/clock/subdevice mappings need a dedicated preflight adapter"
                    )
                address = selectors(",".join((value("dev_addr"), value("dev_args"))))
                channels = value("stream_chans")
                if not isinstance(channels, list):
                    raise ValueError("stream_chans must resolve to a literal list")
                count = number(value("nchan"), "nchan", integer=True)
                channels = channels or list(range(count))
                if len(channels) != count:
                    raise ValueError("stream channel count differs from nchan")
                rate = value("samp_rate")
                frequencies = [value(f"center_freq{i}") for i in range(count)]
            elif backend == "soapy":
                backend = "soapy"
                if name in ("soapy_custom_source", "soapy_custom_sink"):
                    driver = value("driver")
                elif name in ("soapy_source", "soapy_sink"):
                    driver = value("devname")
                    if driver == "custom":
                        driver = selectors(value("dev")).get("driver")
                else:
                    if for_review:
                        template = block.get("implementation", {}).get("constructor_template") or ""
                    else:
                        template = yaml.safe_load(Path(block["source"]).read_text())[
                            "templates"
                        ]["make"]
                    match = re.search(
                        r"dev\s*=\s*['\"]driver=([a-zA-Z0-9_]+)['\"]", template
                    )
                    if not match:
                        if for_review:
                            continue
                        raise ValueError(
                            "installed Soapy template has no verifiable driver selector"
                        )
                    driver = match[1]
                if not driver or not re.fullmatch(r"[A-Za-z0-9_]+", driver):
                    raise ValueError("Soapy driver must be an installed plugin name")
                address = selectors(value("dev_args"))
                if (
                    name in ("soapy_source", "soapy_sink")
                    and value("devname") == "custom"
                ):
                    custom = selectors(value("dev"))
                    if any(
                        key in address and address[key] != item
                        for key, item in custom.items()
                    ):
                        raise ValueError("conflicting custom Soapy device selectors")
                    address = {**custom, **address}
                if address.get("driver", driver) != driver:
                    raise ValueError("device arguments override the block driver")
                address["driver"] = driver
                count = number(value("nchan", 1), "nchan", integer=True)
                channels = list(range(count))
                rate = value("samp_rate")
                frequencies = [
                    value(
                        f"center_freq{i}" if "center_freq0" in params else "center_freq"
                    )
                    for i in range(count)
                ]
            else:
                if for_review:
                    continue
                raise ValueError(f"no deterministic capability adapter for {name}")
            if not 1 <= count <= 32 or len(set(channels)) != count:
                raise ValueError(
                    "channel count must be 1..32 with distinct channel indices"
                )
            channels = [number(c, "channel", integer=True) for c in channels]
            if min(channels) < 0:
                raise ValueError("channel indices must be nonnegative")
            rate = number(rate, "sample rate")
            frequencies = [number(f, "frequency") for f in frequencies]
            if rate <= 0 or min(frequencies) < 0:
                raise ValueError(
                    "sample rate must be positive and frequencies nonnegative"
                )
            serial = address.get("serial")
            identity_keys = (
                {"serial", "addr", "type", "name"}
                if backend == "uhd"
                else {"serial", "driver", "label", "addr"}
            )
            if not for_review and set(address) - identity_keys:
                raise ValueError(
                    "non-identity device arguments need a dedicated read-only preflight adapter"
                )
            if not serial:
                raise ValueError(
                    "explicit serial= is required; default/first device selection cannot be approved"
                )
            candidates = [
                d
                for d in devices.values()
                if d.get("kind") == "sdr"
                and d.get("driver") == driver
                and d.get("serial") == serial
                and d.get("discovery_backend", backend) == backend
            ]
            if len(candidates) != 1 or candidates[0] not in bound:
                raise ValueError(
                    "serial and driver do not identify exactly one scanned, IR-bound device"
                )
            direction = "rx" if name.endswith("_source") else "tx"
            if candidates[0].get("direction_status") != "verified":
                raise ValueError(f"{driver} device stream direction is not verified by discovery")
            if direction not in candidates[0].get("capabilities", []):
                raise ValueError(f"{driver} device does not support {direction.upper()} streaming")
            result.append(
                {
                    "node_id": node["id"],
                    "block_id": name,
                    "backend": backend,
                    "driver": driver,
                    "device_id": candidates[0]["device_id"],
                    "serial": serial,
                    "selectors": address,
                    "direction": direction,
                    "channels": channels,
                    "sample_rate_hz": rate,
                    "frequencies_hz": frequencies,
                    "cpu_format": value("type"),
                    "otw_format": value("otw", ""),
                    "stream_args": value("stream_args", ""),
                }
            )
        except (KeyError, OSError, ValueError, TypeError) as error:
            errors.append({"node_id": node["id"], "message": str(error)})
    iio_devices = [device for device in result if device["backend"] == "iio"]
    for position, device in enumerate(iio_devices):
        for previous in iio_devices[:position]:
            if device.get("serial") and device["serial"] == previous.get("serial") and device["uri"] != previous["uri"]:
                errors.append({"node_id": device["node_id"], "message": "Use one IIO URI for aliases of the same hardware within a graph"})
            if device["uri"] == previous["uri"] and (
                device["direction"] == previous["direction"]
                or device["sample_rate_hz"] != previous["sample_rate_hz"]
            ):
                errors.append({"node_id": device["node_id"], "message": "One AD936x context requires one block per direction and a shared RX/TX sample rate"})
            elif (
                device["uri"] == previous["uri"]
                and (device.get("filter_source", "Auto") == "Off")
                != (previous.get("filter_source", "Auto") == "Off")
            ):
                errors.append({"node_id": device["node_id"], "message": "One AD936x context shares TRX FIR enable state; RX and TX blocks cannot mix filter_source='Off' with active FIR modes"})
    if not for_review and not result and not errors:
        errors.append(
            {"node_id": None, "message": "IR has no supported hardware source/sink"}
        )
    if not for_review and {r["device_id"] for r in result} != {
        b["device_id"] for b in ir["hardware_binding"]["devices"]
    }:
        errors.append(
            {
                "node_id": None,
                "message": "every bound device must be covered by a capability probe",
            }
        )
    return result, errors
