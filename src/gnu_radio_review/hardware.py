from __future__ import annotations

from pathlib import Path
from typing import Any

HARDWARE_PREFIXES = {
    "uhd_": ("sdr", "uhd"),
    # Soapy scan records the plugin (rtlsdr/hackrf/...); preflight verifies it.
    "soapy_": ("sdr", None),
    "osmosdr_": ("sdr", "osmosdr"),
    "iio_": ("sdr", "iio"),
    "audio_": ("audio", None),
}

# Codes indicating missing or unverified host hardware availability (external blocker),
# as opposed to Planner-revisable node parameter or binding mismatches ("invalid").
BLOCKING_HARDWARE_CODES = frozenset(
    {
        "HARDWARE_UNBOUND",
        "DEVICE_NOT_IN_LATEST_SCAN",
        "NO_MATCHING_SCANNED_DEVICE_FOR_BLOCK",
        "DEVICE_STREAM_DIRECTION_UNVERIFIED",
        "HARDWARE_BLOCK_UNCLASSIFIED",
    }
)


def classify_hardware_issues(issues: list[dict[str, str]]) -> str:
    if not issues:
        return "passed"
    if any(item.get("code") in BLOCKING_HARDWARE_CODES for item in issues):
        return "blocked"
    return "invalid"


def hardware_review_issues(
    flowgraph_ir: dict[str, Any],
    block_index: dict[str, Any],
    environment: dict[str, Any],
) -> list[dict[str, str]]:
    """Validate hardware claims in an IR against its frozen design snapshot."""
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
        if (blocks.get(node["block_id"], {}).get("semantics", {}).get("hardware_related")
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
        backend = "uhd" if block_id.startswith("uhd_") else "soapy" if block_id.startswith("soapy_") else "iio" if block_id.startswith("iio_") else None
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
    if flowgraph_ir["hardware_binding"]["required"] and not issues:
        from gnu_radio_hardware.configuration import requests
        from gnu_radio_hardware.iio import check_advertised_capabilities

        device_requests, errors = requests(flowgraph_ir, block_index, environment, for_review=True)
        for error in errors:
            node = error["node_id"]
            issues.append({
                "code": "HARDWARE_CONFIGURATION_INVALID",
                "evidence": f"{node}: {error['message']}" if node else error["message"],
            })
        if not errors:
            for req in device_requests:
                if req["backend"] == "iio":
                    device = devices.get(req["device_id"])
                    if device is not None:
                        issues.extend(check_advertised_capabilities(device, req))
    return issues


def hardware_review_advisories(
    flowgraph_ir: dict[str, Any],
    block_index: dict[str, Any],
    environment: dict[str, Any],
) -> list[dict[str, Any]]:
    """Return non-blocking hardware advisories (e.g. Auto FIR group delay) for valid IRs."""
    if not flowgraph_ir.get("hardware_binding", {}).get("required"):
        return []
    if hardware_review_issues(flowgraph_ir, block_index, environment):
        return []
    from gnu_radio_hardware.configuration import requests
    from gnu_radio_hardware.iio import describe_capability_advisories

    devices = {
        item["device_id"]: item
        for item in environment.get("devices", [])
        if isinstance(item.get("device_id"), str)
    }
    device_requests, errors = requests(
        flowgraph_ir, block_index, environment, for_review=True
    )
    if errors:
        return []
    advisories: list[dict[str, Any]] = []
    for req in device_requests:
        if req["backend"] == "iio":
            device = devices.get(req["device_id"])
            if device is not None:
                advisories.extend(describe_capability_advisories(device, req))
    return advisories


def _iio_invariant_caps(caps):
    from gnu_radio_hardware.iio import invariant_rf_capabilities

    return invariant_rf_capabilities(caps)


def _device_selector(device):
    driver = device.get("driver")
    if driver == "alsa":
        return driver, device.get("address")
    if device.get("discovery_backend") == "iio":
        return "iio", driver, device.get("address"), device.get("serial") or device.get("address")
    backend = device.get("discovery_backend") or ("uhd" if driver == "uhd" else "soapy")
    return backend, driver, device.get("serial")


def _compare_bindings(bindings, frozen, observed):
    by_id = {device.get("device_id"): device for device in frozen["devices"]}
    working_probes = {probe["name"] for probe in observed["probes"] if probe["success"]}
    working_probes.update(observed.get("empty_discoveries", []))
    results = []
    for binding in bindings:
        device_id = binding["device_id"]
        original = by_id.get(device_id)
        status, reason = "unverified", "missing_frozen_binding"
        if original:
            selector = _device_selector(original)
            matches = [device for device in observed["devices"] if _device_selector(device) == selector]
            alsa = selector[0] == "alsa"
            discovery = selector[0]
            if alsa:
                address = selector[1] or ""
                discovery = (
                    "alsa_playback" if address.startswith("hw:") else "alsa_playback_pcms"
                )
            if not selector[-1]:
                reason = "missing_device_selector"
            elif len(matches) > 1:
                reason = "ambiguous_device_selector"
            elif not matches:
                connection = None
                replacement = False
                if discovery == "iio":
                    connection = next((probe for probe in observed["probes"]
                                       if probe["name"] == "iio_context" and probe.get("uri") == original.get("address")), None)
                    replacement = any(device.get("discovery_backend") == "iio" and device.get("address") == original.get("address")
                                      for device in observed["devices"])
                if replacement:
                    status, reason = "changed", "iio_hardware_identity_changed"
                elif connection and not connection["success"]:
                    reason = connection.get("error") or "iio_connection_failed"
                else:
                    status, reason = (
                        ("not_found", "bound_device_not_observed")
                        if discovery in working_probes
                        else ("unverified", "discovery_probe_failed")
                    )
            elif discovery == "iio" and original.get("model") != matches[0].get("model"):
                status, reason = "changed", "iio_hardware_identity_changed"
            elif not alsa and matches[0].get("direction_status") != "verified":
                reason = "stream_direction_unverified"
            elif any(original.get(key) != matches[0].get(key) for key in ("capabilities", "stream_channels")):
                status, reason = "changed", "stream_capabilities_changed"
            elif (
                discovery == "iio"
                and "rf_capabilities" in original
                and _iio_invariant_caps(original.get("rf_capabilities"))
                != _iio_invariant_caps(matches[0].get("rf_capabilities"))
            ):
                status, reason = "changed", "rf_capabilities_changed"
            else:
                status, reason = "unchanged", "matched"
        entry = {"device_id": device_id, "status": status, "reason": reason}
        if (
            original
            and original.get("discovery_backend") == "iio"
            and len(matches) == 1
            and matches[0].get("rf_capabilities")
        ):
            entry["rf_capabilities"] = matches[0]["rf_capabilities"]
        results.append(entry)
    return results


def compare_environment(state: Path, index: Path, environment: Path, context_id: str):
    """Observe the current host against an assigned Original Review context."""
    from gnu_radio_environment import EnvironmentScanner
    from gnu_radio_environment.snapshots import FINGERPRINT_FIELDS
    from gnu_radio_flowgraph_ir.current import task_state_lock

    from .reader import load_reader

    def current():
        with task_state_lock(state):
            reader = load_reader(state, "original", index, environment)
            if reader.context_id != context_id:
                raise ValueError("Original Review context changed; reload current evidence")
            return reader.content

    content = current()
    frozen = content["environment"]
    iio_uris = [d["address"] for d in frozen["devices"] if d.get("discovery_backend") == "iio"]
    observed = EnvironmentScanner().scan(state_dir=state, iio_uris=iio_uris)
    current()
    return {
        "context_id": context_id,
        "flowgraph_ir_id": content["flowgraph_ir_id"],
        "active_ir_epoch": content["active_ir_epoch"],
        "status": "unchanged" if frozen["snapshot_id"] == observed["snapshot_id"] else "changed",
        "frozen_snapshot_id": frozen["snapshot_id"],
        "observed_snapshot_id": observed["snapshot_id"],
        "observed_at": observed["captured_at"],
        "changed_fields": [key for key in FINGERPRINT_FIELDS if frozen.get(key) != observed[key]],
        "bound_devices": _compare_bindings(
            content["flowgraph_ir"]["hardware_binding"]["devices"], frozen, observed
        ),
        "probe_failures": [
            {"name": probe["name"], "error": probe["error"]}
            for probe in observed["probes"]
            if not probe["success"] and probe["name"] not in observed.get("empty_discoveries", [])
        ],
    }
