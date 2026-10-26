from __future__ import annotations

from typing import Any

HARDWARE_PREFIXES = {
    "uhd_": ("sdr", "uhd"),
    # Soapy scan records the plugin (rtlsdr/hackrf/...); preflight verifies it.
    "soapy_": ("sdr", None),
    "osmosdr_": ("sdr", "osmosdr"),
    "iio_": ("sdr", "iio"),
    "audio_": ("audio", None),
}


def hardware_review_issues(
    flowgraph_ir: dict[str, Any],
    block_index: dict[str, Any],
    environment: dict[str, Any],
) -> list[dict[str, str]]:
    """Find unsupported claims of locally available hardware in one complete IR."""
    blocks = {item["id"]: item for item in block_index["blocks"]}
    devices = {
        item["device_id"]: item for item in environment["devices"]
        if isinstance(item.get("device_id"), str)
    }
    bindings = flowgraph_ir["hardware_binding"]["devices"]
    issues: list[dict[str, str]] = []
    matched: list[dict[str, Any]] = []
    seen: set[str] = set()

    for binding in bindings:
        device_id = binding.get("device_id")
        if not isinstance(device_id, str) or not device_id:
            issues.append({"code": "DEVICE_ID_MISSING", "evidence": str(binding)})
            continue
        if device_id in seen:
            issues.append({"code": "DEVICE_BINDING_DUPLICATE", "evidence": device_id})
            continue
        seen.add(device_id)
        observed = devices.get(device_id)
        if observed is None:
            issues.append({"code": "DEVICE_NOT_IN_LATEST_SCAN", "evidence": device_id})
            continue
        for key, value in binding.items():
            if key in {"kind", "driver", "discovery_backend", "model", "address", "serial", "capabilities"} and observed.get(key) != value:
                issues.append({
                    "code": "DEVICE_CLAIM_DIFFERS_FROM_SCAN",
                    "evidence": f"{device_id}.{key}",
                })
        matched.append(observed)

    hardware_nodes: list[dict[str, Any]] = []
    for node in flowgraph_ir["nodes"]:
        block_id = node["block_id"].lower()
        if (blocks[node["block_id"]].get("semantics", {}).get("hardware_related")
                or block_id.startswith(tuple(HARDWARE_PREFIXES))):
            hardware_nodes.append(node)

    if hardware_nodes and not flowgraph_ir["hardware_binding"]["required"]:
        issues.append({
            "code": "HARDWARE_NOT_DECLARED",
            "evidence": "hardware_binding.required",
        })
    if flowgraph_ir["hardware_binding"]["required"] and not bindings:
        issues.append({
            "code": "HARDWARE_UNBOUND",
            "evidence": ", ".join(node["id"] for node in hardware_nodes)
            or "hardware_binding.required",
        })
    if bindings and not flowgraph_ir["hardware_binding"]["required"]:
        issues.append({
            "code": "DEVICE_BINDING_WITHOUT_REQUIREMENT",
            "evidence": "hardware_binding.devices",
        })
    for node in hardware_nodes:
        block_id = node["block_id"].lower()
        requirement = next(
            (expected for prefix, expected in HARDWARE_PREFIXES.items()
             if block_id.startswith(prefix)),
            None,
        )
        if requirement is None:
            issues.append({
                "code": "HARDWARE_BLOCK_UNCLASSIFIED",
                "evidence": f"{node['id']}:{node['block_id']}",
            })
            continue
        kind, driver = requirement
        backend = "uhd" if block_id.startswith("uhd_") else "soapy" if block_id.startswith("soapy_") else None
        candidates = [device for device in matched if (
            device.get("kind") == kind
            and (driver is None or device.get("driver") == driver)
            and (backend is None or device.get("discovery_backend", backend) == backend)
        )]
        if not candidates:
            issues.append({
                "code": "NO_MATCHING_SCANNED_DEVICE_FOR_BLOCK",
                "evidence": f"{node['id']}:{node['block_id']}",
            })
            continue
        direction = None
        if block_id.endswith("_source"):
            direction = "input" if kind == "audio" else "rx"
        elif block_id.endswith("_sink"):
            direction = "output" if kind == "audio" else "tx"
        if direction is None:
            continue
        if any(
            (device.get("kind") == "audio" and device.get("driver") == "alsa"
             or device.get("direction_status") == "verified")
            and direction in device.get("capabilities", [])
            for device in candidates
        ):
            continue
        code = ("DEVICE_STREAM_DIRECTION_UNVERIFIED" if any(
            device.get("direction_status") != "verified"
            and not (device.get("kind") == "audio" and device.get("driver") == "alsa")
            for device in candidates
        ) else "DEVICE_STREAM_DIRECTION_UNSUPPORTED")
        issues.append({"code": code, "evidence": f"{node['id']}:{direction}"})
    return issues
