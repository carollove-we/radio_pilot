"""Read-only libiio contexts for the installed GNU Radio AD936x blocks.

Never instantiate a GNU Radio IIO block here: its constructor/configuration
writes device attributes. Discovery and preflight only open control contexts.
"""

import argparse
import ctypes
import importlib
import json
import math
import os
import re
from pathlib import Path

from gnu_radio_flowgraph_ir.paths import absolute_path

PHY = "ad9361-phy"
STREAMS = {"rx": "cf-ad9361-lpc", "tx": "cf-ad9361-dds-core-lpc"}
CAPABILITY_POLICY = (
    "Read-only hardware-invariant and current driver/FIR capabilities; no rate or filter writes"
)
AD9361_NO_FIR_FLOOR_HZ = 2_083_333
GRC_OFF_MIN_RATE_HZ = 2_084_000
AD9361_AUTO_FIR_FLOOR_HZ = 520_833
AD9361_DESIGN_FIR_FLOOR_HZ = 520_834
FILTER_SOURCES = frozenset({"Off", "Auto", "File", "Design"})
# AD936x RFPLL (23-bit fractional-N, max step ~4.77 Hz at 6 GHz) and BBPLL
# (integer Hz rounding after FIR/clock configuration) can quantize requested
# targets by a few Hz without representing driver coercion to another band/rate.
FREQUENCY_TOLERANCE_HZ = 10.0
FREQUENCY_REL_TOL = 1e-8
SAMPLE_RATE_TOLERANCE_HZ = 2.0
SAMPLE_RATE_REL_TOL = 1e-6
_LIBAD9361 = False


def _format_hz(value):
    if math.isfinite(value) and float(value).is_integer():
        return str(int(value))
    return f"{value:.6f}".rstrip("0").rstrip(".")


def _format_delta_hz(delta):
    if not math.isfinite(delta):
        return str(delta)
    if delta == 0:
        return "0"
    sign = "+" if delta > 0 else "-"
    return sign + _format_hz(abs(delta))


def _tolerance_hz(requested, *, rel_tol, abs_tol):
    return max(abs_tol, rel_tol * abs(requested)) if math.isfinite(requested) else abs_tol


def _within_tolerance(actual, requested, *, rel_tol, abs_tol):
    return (
        math.isfinite(actual)
        and math.isfinite(requested)
        and math.isclose(actual, requested, rel_tol=rel_tol, abs_tol=abs_tol)
    )


def validate_uri(uri):
    if (
        not isinstance(uri, str)
        or len(uri) > 512
        or not uri.isascii()
        or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in uri)
        or not (uri == "local:" or re.fullmatch(r"(?:ip|usb):[^\s]+", uri))
    ):
        raise ValueError("IIO requires an explicit ip:host, usb:device or local: URI")
    return uri


def open_context(uri):
    module = importlib.import_module("iio")
    context = module.Context(validate_uri(uri))
    context.set_timeout(2000)
    return context


def channel_ids(context, direction):
    device = context.find_device(STREAMS[direction])
    if device is None:
        return []
    ids = {
        channel.id
        for channel in device.channels
        if channel.scan_element and channel.output == (direction == "tx")
    }
    return [
        index
        for index in range(2)
        if {f"voltage{2 * index}", f"voltage{2 * index + 1}"} <= ids
    ]


def _read_attr_text(container, name):
    attrs = getattr(container, "attrs", None)
    if not attrs or name not in attrs:
        return None
    try:
        value = attrs[name].value
    except OSError:
        return None
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _parse_bool_flag(text):
    if not isinstance(text, str):
        return None
    lowered = text.strip().lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off"}:
        return False
    return None


def parse_fir_config(text):
    """Parse AD9361 filter_fir_config text such as 'FIR Rx: 128,4 Tx: 128,4'."""
    if not isinstance(text, str):
        return {}
    parsed = {}
    for direction, label in (("rx", "Rx"), ("tx", "Tx")):
        match = re.search(rf"\b{label}:\s*(\d+)\s*,\s*(\d+)\b", text, re.IGNORECASE)
        if match:
            parsed[direction] = {
                "taps": int(match.group(1)),
                "ratio": int(match.group(2)),
            }
    return parsed


def _range_minimum(text):
    parsed = _parse_range_triplet(text)
    return parsed[0] if parsed is not None else None


def _parse_range_triplet(text):
    if not isinstance(text, str):
        return None
    stripped = text.strip()
    if not (stripped.startswith("[") and stripped.endswith("]")):
        return None
    try:
        values = [float(item) for item in stripped[1:-1].split()]
    except ValueError:
        return None
    if len(values) != 3 or not all(math.isfinite(item) for item in values):
        return None
    low, step, high = values
    if high < low or step < 0:
        return None
    return low, step, high


def _format_range_triplet(low, step, high):
    return f"[{_format_hz(low)} {_format_hz(step)} {_format_hz(high)}]"


def derive_sample_rate_ranges(rate_range, fir=None, direction="rx"):
    """Derive hardware-invariant sample-rate envelopes per filter_source without writes."""
    if not isinstance(rate_range, str) or not rate_range.strip():
        return None
    parsed = _parse_range_triplet(rate_range)
    if parsed is None:
        cleaned = rate_range.strip()
        return {
            "off_driver": cleaned,
            "off_grc": cleaned,
            "auto": cleaned,
            "design": cleaned,
        }
    low, step, high = parsed
    ratio_key = "decimation" if direction == "rx" else "interpolation"
    active_ratio = (
        fir.get(ratio_key)
        if isinstance(fir, dict)
        and fir.get("enabled") is True
        and isinstance(fir.get(ratio_key), int)
        and fir[ratio_key] > 1
        else 1
    )
    raw_no_fir = low * active_ratio
    if abs(raw_no_fir - AD9361_NO_FIR_FLOOR_HZ) <= 4.0:
        no_fir_min = float(AD9361_NO_FIR_FLOOR_HZ)
    else:
        no_fir_min = float(int(round(raw_no_fir))) if float(raw_no_fir).is_integer() else raw_no_fir
    grc_off_min = (
        max(no_fir_min, float(GRC_OFF_MIN_RATE_HZ))
        if no_fir_min >= AD9361_NO_FIR_FLOOR_HZ
        else no_fir_min
    )
    if active_ratio == 4:
        auto_min = low
    elif no_fir_min == AD9361_NO_FIR_FLOOR_HZ:
        auto_min = float(AD9361_AUTO_FIR_FLOOR_HZ)
    else:
        auto_min = max(1.0, math.floor(no_fir_min / 4.0))
    design_min = (
        max(auto_min, float(AD9361_DESIGN_FIR_FLOOR_HZ))
        if auto_min == AD9361_AUTO_FIR_FLOOR_HZ
        else auto_min
    )
    return {
        "off_driver": _format_range_triplet(min(no_fir_min, high), step, high),
        "off_grc": _format_range_triplet(min(grc_off_min, high), step, high),
        "auto": _format_range_triplet(min(auto_min, high), step, high),
        "design": _format_range_triplet(min(design_min, high), step, high),
    }


def auto_fir_profile(sample_rate_hz, direction="rx"):
    """Describe the deterministic FIR profile applied by gr-iio Auto (ad9361_set_bb_rate)."""
    ratio_key = "decimation" if direction == "rx" else "interpolation"
    rate = float(sample_rate_hz)
    if rate <= 20_000_000:
        ratio, taps = 4, 128
    elif rate <= 40_000_000:
        ratio, taps = 2, 128
    elif rate <= 53_333_333:
        ratio, taps = 2, 96
    else:
        ratio, taps = 2, 64
    return {
        "enabled": True,
        ratio_key: ratio,
        "taps": taps,
        "group_delay_fir_clock_samples": (taps - 1) / 2.0,
        "group_delay_baseband_samples": (taps - 1) / (2.0 * ratio),
        "basis": "libad9361_set_bb_rate_builtin_fir",
    }


def _libad9361_clock_chain_ok(sample_rate_hz):
    """Run libad9361's pure in-memory integer clock-chain solver when installed."""
    global _LIBAD9361
    if _LIBAD9361 is False:
        loaded = None
        for candidate in ("libad9361.so.0", "/lib/x86_64-linux-gnu/libad9361.so.0"):
            try:
                loaded = ctypes.CDLL(candidate)
                loaded.ad9361_calculate_rf_clock_chain.argtypes = [
                    ctypes.c_ulong,
                    ctypes.c_ulong,
                    ctypes.POINTER(ctypes.c_ulong),
                    ctypes.POINTER(ctypes.c_ulong),
                ]
                loaded.ad9361_calculate_rf_clock_chain.restype = ctypes.c_int
                break
            except (OSError, AttributeError):
                loaded = None
        _LIBAD9361 = loaded
    if _LIBAD9361 is None:
        return None
    rate = int(round(float(sample_rate_hz)))
    if rate <= 0:
        return False
    rx_clks = (ctypes.c_ulong * 6)()
    tx_clks = (ctypes.c_ulong * 6)()
    return _LIBAD9361.ad9361_calculate_rf_clock_chain(rate, 0, rx_clks, tx_clks) == 0


def _parse_ftr_ratio(filter_path, direction):
    if not isinstance(filter_path, str) or not filter_path.strip():
        return None
    try:
        target = absolute_path(filter_path.strip())
        if not target.is_file():
            return None
        with target.open("r", encoding="utf-8", errors="replace") as handle:
            head = handle.read(4096)
    except (OSError, ValueError):
        return None
    pattern = (
        r"^\s*RX\s+\d+\s+GAIN\s+[-+]?\d+\s+DEC\s+(\d+)\b"
        if direction == "rx"
        else r"^\s*TX\s+\d+\s+GAIN\s+[-+]?\d+\s+INT\s+(\d+)\b"
    )
    match = re.search(pattern, head, re.IGNORECASE | re.MULTILINE)
    if not match:
        return None
    ratio = int(match.group(1))
    return ratio if ratio in {1, 2, 4} else None


def invariant_rf_capabilities(caps):
    """Extract FIR-state-invariant RF capability bounds for drift comparison."""
    if not isinstance(caps, dict):
        return None
    normalized = {}
    for direction in STREAMS:
        entry = caps.get(direction)
        if not isinstance(entry, dict):
            continue
        item = {}
        if "frequency_available" in entry:
            item["frequency_available"] = entry["frequency_available"]
        ranges = entry.get("sample_rate_ranges")
        if not isinstance(ranges, dict) and "sampling_frequency_available" in entry:
            ranges = derive_sample_rate_ranges(
                entry["sampling_frequency_available"], entry.get("fir"), direction
            )
        if isinstance(ranges, dict):
            item["sample_rate_ranges"] = ranges
        if item:
            normalized[direction] = item
    return normalized or None


def evaluate_sample_rate(rate_range, fir, request, *, for_grc=False):
    """Evaluate requested IIO sample rate against mode-aware invariant bounds."""
    direction = request["direction"]
    requested = float(request["sample_rate_hz"])
    filter_source = request.get("filter_source", "Auto")
    ranges = derive_sample_rate_ranges(rate_range, fir, direction)
    if ranges is None:
        return None, "IIO_SAMPLE_RATE_UNVERIFIED", "missing sampling_frequency_available", {}
    if filter_source == "Off":
        target = ranges["off_grc"] if for_grc else ranges["off_driver"]
        try:
            supported = available(target, requested)
        except ValueError:
            supported = False
        if supported:
            return True, None, None, {"mode": "Off", "effective_range": target}
        low = _range_minimum(target)
        detail = (
            f"below the no-FIR floor ~{_format_hz(low)} Hz (Off range {target}; "
            f"Auto FIR supports {ranges['auto']})"
            if low is not None and requested < low
            else f"not in Off advertised range {target} (Auto FIR supports {ranges['auto']})"
        )
        return False, "IIO_SAMPLE_RATE_UNSUPPORTED", detail, {"mode": "Off", "effective_range": target}

    if filter_source == "Auto":
        target = ranges["auto"]
        try:
            supported = available(target, requested)
        except ValueError:
            supported = False
        if supported:
            profile = auto_fir_profile(requested, direction)
            return (
                True,
                None,
                None,
                {
                    "mode": "Auto",
                    "effective_range": target,
                    "native_off_range": ranges["off_grc"],
                    "expected_fir": profile,
                },
            )
        return (
            False,
            "IIO_SAMPLE_RATE_UNSUPPORTED",
            f"not in AD936x Auto-FIR range {target} (native Off range: {ranges['off_grc']})",
            {"mode": "Auto", "effective_range": target},
        )

    if filter_source == "Design":
        target = ranges["design"]
        try:
            supported = available(target, requested)
        except ValueError:
            supported = False
        if not supported:
            return (
                False,
                "IIO_SAMPLE_RATE_UNSUPPORTED",
                f"not in AD936x Design-FIR range {target}",
                {"mode": "Design", "effective_range": target},
            )
        fpass = float(request.get("fpass_hz", 0))
        fstop = float(request.get("fstop_hz", 0))
        nyquist = requested / 2.0
        if not (0 < fpass < fstop < nyquist):
            return (
                False,
                "IIO_FILTER_DESIGN_INVALID",
                f"Design filter requires 0 < fpass < fstop < samplerate/2 ({_format_hz(nyquist)} Hz), "
                f"got fpass={_format_hz(fpass)} Hz, fstop={_format_hz(fstop)} Hz",
                {"mode": "Design", "effective_range": target},
            )
        clock_ok = _libad9361_clock_chain_ok(requested)
        if clock_ok is False:
            return (
                False,
                "IIO_SAMPLE_RATE_UNSUPPORTED",
                f"libad9361 clock chain rejected {_format_hz(requested)} Hz",
                {"mode": "Design", "effective_range": target},
            )
        return (
            True,
            None,
            None,
            {
                "mode": "Design",
                "effective_range": target,
                "fpass_hz": fpass,
                "fstop_hz": fstop,
                "clock_chain_verified": clock_ok is True,
            },
        )

    if filter_source == "File":
        outer = ranges["auto"]
        try:
            in_outer = available(outer, requested)
        except ValueError:
            in_outer = False
        if not in_outer:
            return (
                False,
                "IIO_SAMPLE_RATE_UNSUPPORTED",
                f"outside AD936x physical FIR envelope {outer}",
                {"mode": "File", "effective_range": outer},
            )
        ratio = _parse_ftr_ratio(request.get("filter_path"), direction)
        if ratio is None:
            return (
                None,
                "IIO_FILTER_FILE_UNVERIFIED",
                "custom filter file ratio could not be statically verified read-only; "
                "runtime readback still enforces exact rate before streaming",
                {"mode": "File", "outer_range": outer},
            )
        parsed = _parse_range_triplet(ranges["off_driver"])
        if ratio == 1:
            target = ranges["off_driver"]
        elif ratio == 4 or parsed is None:
            target = ranges["auto"]
        else:
            no_fir_low, step, high = parsed
            target = _format_range_triplet(min(max(1.0, math.floor(no_fir_low / 2.0)), high), step, high)
        supported = available(target, requested)
        if supported:
            return (
                True,
                None,
                None,
                {"mode": "File", "fir_ratio": ratio, "effective_range": target},
            )
        return (
            False,
            "IIO_SAMPLE_RATE_UNSUPPORTED",
            f"not in {ratio}x filter-file range {target}",
            {"mode": "File", "fir_ratio": ratio, "effective_range": target},
        )

    return (
        False,
        "HARDWARE_CONFIGURATION_INVALID",
        f"unsupported filter_source={filter_source!r}",
        {},
    )


def _fir_status(phy, rate_channel, direction, parsed_config, raw_config):
    enabled_text = (
        _read_attr_text(rate_channel, "filter_fir_en")
        or _read_attr_text(
            phy,
            "out_voltage_filter_fir_en"
            if direction == "tx"
            else "in_voltage_filter_fir_en",
        )
        or _read_attr_text(phy, "in_out_voltage_filter_fir_en")
    )
    enabled = _parse_bool_flag(enabled_text)
    cfg = parsed_config.get(direction)
    if enabled is None and cfg is None:
        return None
    ratio_key = "decimation" if direction == "rx" else "interpolation"
    configured_ratio_key = f"configured_{ratio_key}"
    if enabled is False:
        entry = {
            "enabled": False,
            ratio_key: 1,
            "taps": 0,
            "group_delay_baseband_samples": 0.0,
            "group_delay_fir_clock_samples": 0.0,
            "group_delay_basis": "fir_disabled",
        }
        if cfg is not None:
            entry[configured_ratio_key] = cfg["ratio"]
            entry["configured_taps"] = cfg["taps"]
    elif enabled is True:
        entry = {"enabled": True}
        if cfg is not None and cfg["taps"] > 0 and cfg["ratio"] > 0:
            taps, ratio = cfg["taps"], cfg["ratio"]
            entry.update(
                {
                    ratio_key: ratio,
                    configured_ratio_key: ratio,
                    "taps": taps,
                    "configured_taps": taps,
                    "group_delay_fir_clock_samples": (taps - 1) / 2.0,
                    "group_delay_baseband_samples": (taps - 1) / (2.0 * ratio),
                    "group_delay_basis": "linear_phase_symmetric_fir_estimate",
                }
            )
        else:
            if cfg is not None:
                entry[configured_ratio_key] = cfg["ratio"]
                entry["configured_taps"] = cfg["taps"]
            entry["group_delay_basis"] = "unavailable"
    else:
        entry = {
            "enabled": None,
            configured_ratio_key: cfg["ratio"],
            "configured_taps": cfg["taps"],
            "group_delay_basis": "unknown_fir_enable_state",
        }
    if raw_config:
        entry["raw_config"] = raw_config
    return entry


def rf_capabilities(context, channels):
    """Read current advertised frequency, sample-rate and FIR capabilities without writing."""
    phy = context.find_device(PHY)
    raw_fir = _read_attr_text(phy, "filter_fir_config") if phy is not None else None
    parsed_fir = parse_fir_config(raw_fir) if raw_fir else {}
    result = {}
    for direction in STREAMS:
        if not channels.get(direction):
            continue
        lo, rate = control_channels(context, direction)
        entry = {}
        for key, channel, attr in (
            ("frequency_available", lo, "frequency_available"),
            ("sampling_frequency_available", rate, "sampling_frequency_available"),
        ):
            value = _read_attr_text(channel, attr)
            if value is not None:
                entry[key] = value
        fir = _fir_status(phy, rate, direction, parsed_fir, raw_fir)
        if fir is not None:
            entry["fir"] = fir
        if "sampling_frequency_available" in entry:
            ranges = derive_sample_rate_ranges(
                entry["sampling_frequency_available"], fir, direction
            )
            if ranges is not None:
                entry["sample_rate_ranges"] = ranges
        if entry:
            result[direction] = entry
    return {"policy": CAPABILITY_POLICY, **result} if result else None


def check_advertised_capabilities(device, request):
    """Validate an IIO node request against scanned read-only rf_capabilities."""
    caps = device.get("rf_capabilities")
    if not isinstance(caps, dict):
        return []
    direction = request["direction"]
    entry = caps.get(direction)
    if not isinstance(entry, dict):
        return []
    issues = []
    node_id = request["node_id"]
    freq_range = entry.get("frequency_available")
    if isinstance(freq_range, str) and freq_range.strip():
        requested_hz = request["frequencies_hz"][0]
        try:
            supported = available(freq_range, requested_hz)
        except ValueError:
            supported = False
        if not supported:
            issues.append(
                {
                    "code": "IIO_FREQUENCY_UNSUPPORTED",
                    "evidence": (
                        f"{node_id} ({direction}): requested frequency "
                        f"{_format_hz(float(requested_hz))} Hz is not in scanned "
                        f"advertised range {freq_range}"
                    ),
                }
            )
    rate_range = entry.get("sampling_frequency_available")
    if isinstance(rate_range, str) and rate_range.strip():
        requested_rate = request["sample_rate_hz"]
        ok, code, reason, _meta = evaluate_sample_rate(
            rate_range, entry.get("fir"), request, for_grc=True
        )
        if ok is False:
            issues.append(
                {
                    "code": code,
                    "evidence": (
                        f"{node_id} ({direction}, filter_source={request.get('filter_source', 'Auto')}): "
                        f"requested sample rate {_format_hz(float(requested_rate))} Hz is {reason}"
                    ),
                }
            )
    return issues


def describe_capability_advisories(device, request):
    """Return non-blocking FIR/group-delay advisories for valid IIO configurations."""
    caps = device.get("rf_capabilities")
    entry = caps.get(request["direction"]) if isinstance(caps, dict) else None
    rate_range = entry.get("sampling_frequency_available") if isinstance(entry, dict) else None
    fir = entry.get("fir") if isinstance(entry, dict) else None
    filter_source = request.get("filter_source", "Auto")
    direction = request["direction"]
    requested_rate = float(request["sample_rate_hz"])
    advisories = []
    if filter_source == "Auto":
        profile = auto_fir_profile(requested_rate, direction)
        ranges = (
            derive_sample_rate_ranges(rate_range, fir, direction)
            if isinstance(rate_range, str)
            else None
        )
        advisories.append(
            {
                "code": "IIO_AUTO_FIR_PROFILE",
                "node_id": request["node_id"],
                "direction": direction,
                "sample_rate_hz": int(requested_rate)
                if requested_rate.is_integer()
                else requested_rate,
                "filter_source": "Auto",
                "expected_fir": profile,
                **(
                    {"native_off_range": ranges["off_grc"], "auto_range": ranges["auto"]}
                    if ranges
                    else {}
                ),
                "note": (
                    f"gr-iio Auto mode calls ad9361_set_bb_rate and enables a "
                    f"{profile['taps']}-tap {profile['decimation' if direction == 'rx' else 'interpolation']}x "
                    f"hardware FIR (~{profile['group_delay_baseband_samples']} baseband samples one-way group delay). "
                    "Prefer >=2.084 MSPS with filter_source='Off' when resampling freely to avoid hardware FIR delay."
                ),
            }
        )
    elif filter_source == "File" and isinstance(rate_range, str) and rate_range.strip():
        ok, _code, reason, _meta = evaluate_sample_rate(
            rate_range, fir, request, for_grc=True
        )
        if ok is None:
            advisories.append(
                {
                    "code": "IIO_FILTER_FILE_DEFERRED_TO_PREFLIGHT",
                    "node_id": request["node_id"],
                    "direction": direction,
                    "sample_rate_hz": int(requested_rate)
                    if requested_rate.is_integer()
                    else requested_rate,
                    "filter_source": "File",
                    "note": reason,
                }
            )
    return advisories


def describe(context, uri):
    if context.find_device(PHY) is None:
        raise ValueError(
            "IIO context connected, but no supported ad9361-phy radio was found"
        )
    channels = {direction: channel_ids(context, direction) for direction in STREAMS}
    attributes = context.attrs
    serial = attributes.get("hw_serial") or attributes.get("serial")
    caps = rf_capabilities(context, channels)
    return {
        "kind": "sdr",
        "driver": "iio",
        "discovery_backend": "iio",
        "address": validate_uri(uri),
        **({"serial": serial} if serial else {}),
        "model": attributes.get("hw_model")
        or attributes.get("model")
        or "AD936x IIO radio",
        "capabilities": [direction for direction in STREAMS if channels[direction]],
        "stream_channels": {direction: len(ids) for direction, ids in channels.items()},
        "channel_ids": channels,
        "direction_status": "verified" if any(channels.values()) else "unknown",
        "identity_basis": "IIO URI and hardware serial"
        if serial
        else "IIO URI; hardware serial unavailable",
        **({"rf_capabilities": caps} if caps else {}),
    }


def check_identity(context, request):
    observed = describe(context, request["uri"])
    if request.get("serial") and observed.get("serial") != request["serial"]:
        raise ValueError("opened IIO hardware serial differs from the scanned binding")
    if observed["model"] != request["model"]:
        raise ValueError("opened IIO hardware model differs from the scanned binding")
    return observed


def available(text, requested):
    """IIO ABI: [minimum step maximum], or a space-separated discrete list."""
    if not isinstance(text, str):
        raise ValueError("IIO capability attribute is not text")  # noqa: TRY004 - malformed driver data
    text = text.strip()
    ranged = text.startswith("[") and text.endswith("]")
    values = [float(value) for value in (text[1:-1] if ranged else text).split()]
    if not values or not all(math.isfinite(value) for value in values):
        raise ValueError("IIO capability attribute contains invalid values")
    if ranged:
        if len(values) != 3:
            raise ValueError("IIO capability range must have minimum, step and maximum")
        low, step, high = values
        if high < low or step < 0:
            raise ValueError("IIO capability range is invalid")
        aligned = step == 0 or math.isclose(
            requested,
            low + round((requested - low) / step) * step,
            rel_tol=0,
            abs_tol=1e-6,
        )
        return low <= requested <= high and aligned
    return any(
        math.isclose(requested, value, rel_tol=1e-9, abs_tol=1e-6) for value in values
    )


def attribute(channel, name):
    if channel is None or name not in channel.attrs:
        raise ValueError(f"IIO cannot verify required attribute: {name}")
    return channel.attrs[name].value


def control_channels(context, direction):
    phy = context.find_device(PHY)
    if phy is None:
        raise ValueError("IIO ad9361-phy is missing")
    tx = direction == "tx"
    return phy.find_channel(
        "altvoltage1" if tx else "altvoltage0", True
    ), phy.find_channel("voltage0", tx)


def probe_device(request, mark):
    importlib.import_module("gnuradio.iio")
    importlib.import_module("iio")
    mark("driver_installed", True, "pylibiio + gnuradio.iio")
    context = open_context(request["uri"])
    observed = check_identity(context, request)
    mark("device_accessible", True, observed)
    mark(
        "permissions_valid",
        True,
        {"control_context_opened_by_effective_uid": os.geteuid()},
    )
    ids = observed["channel_ids"][request["direction"]]
    valid_channels = all(index in ids for index in request["channels"])
    mark(
        "channel_supported",
        valid_channels,
        {"available_channels": ids, "requested_channels": request["channels"]},
    )
    if not valid_channels:
        return
    lo, rate = control_channels(context, request["direction"])
    try:
        freq_advertised = attribute(lo, "frequency_available")
        freq_ok = available(freq_advertised, request["frequencies_hz"][0])
        mark(
            "frequency_supported",
            freq_ok,
            {
                "requested_hz": request["frequencies_hz"][0],
                "advertised": freq_advertised,
                "policy": CAPABILITY_POLICY,
            },
        )
    except (OSError, ValueError) as error:
        mark("frequency_supported", None, str(error))

    try:
        rate_advertised = attribute(rate, "sampling_frequency_available")
        # Validate validity of raw driver range text before deriving mode bounds.
        available(rate_advertised, request["sample_rate_hz"])
        current_fir = (
            observed.get("rf_capabilities", {})
            .get(request["direction"], {})
            .get("fir")
        )
        rate_ok, _code, reason, meta = evaluate_sample_rate(
            rate_advertised, current_fir, request, for_grc=False
        )
        mark(
            "sample_rate_supported",
            rate_ok,
            {
                "requested_hz": request["sample_rate_hz"],
                "advertised": rate_advertised,
                "filter_source": request.get("filter_source", "Auto"),
                "policy": CAPABILITY_POLICY,
                **meta,
                **({"reason": reason} if reason else {}),
            },
        )
    except (OSError, ValueError) as error:
        mark("sample_rate_supported", None, str(error))


def readback(request):
    context = open_context(request["uri"])
    observed = check_identity(context, request)
    lo, rate = control_channels(context, request["direction"])
    frequency = float(attribute(lo, "frequency"))
    requested_frequency = float(request["frequencies_hz"][0])
    requested_rate = float(request["sample_rate_hz"])
    stream = context.find_device(STREAMS[request["direction"]])
    observations = []
    for index in request["channels"]:
        if index not in observed["channel_ids"][request["direction"]]:
            raise ValueError("opened IIO stream channel differs from approval")
        iq_rates = []
        for component in (2 * index, 2 * index + 1):
            channel = stream.find_channel(
                f"voltage{component}", request["direction"] == "tx"
            )
            if channel is not None and "sampling_frequency" in channel.attrs:
                iq_rates.append(float(attribute(channel, "sampling_frequency")))
        sample_rate = (
            iq_rates[0] if iq_rates else float(attribute(rate, "sampling_frequency"))
        )
        if not all(
            math.isclose(value, sample_rate, rel_tol=1e-9, abs_tol=1e-6)
            for value in iq_rates
        ):
            raise ValueError(
                "IIO I/Q sampling rates disagree "
                f"(node={request['node_id']} direction={request['direction']} "
                f"channel={index} iq_rates={[int(v) if float(v).is_integer() else v for v in iq_rates]})"
            )
        frequency_ok = _within_tolerance(
            frequency,
            requested_frequency,
            rel_tol=FREQUENCY_REL_TOL,
            abs_tol=FREQUENCY_TOLERANCE_HZ,
        )
        sample_rate_ok = _within_tolerance(
            sample_rate,
            requested_rate,
            rel_tol=SAMPLE_RATE_REL_TOL,
            abs_tol=SAMPLE_RATE_TOLERANCE_HZ,
        )
        if not (frequency_ok and sample_rate_ok):
            mismatched = []
            if not frequency_ok:
                mismatched.append("frequency")
            if not sample_rate_ok:
                mismatched.append("sample_rate")
            freq_tol = _tolerance_hz(
                requested_frequency,
                rel_tol=FREQUENCY_REL_TOL,
                abs_tol=FREQUENCY_TOLERANCE_HZ,
            )
            rate_tol = _tolerance_hz(
                requested_rate,
                rel_tol=SAMPLE_RATE_REL_TOL,
                abs_tol=SAMPLE_RATE_TOLERANCE_HZ,
            )
            raise ValueError(
                "IIO driver coerced frequency/sample rate; stream was not started "
                f"(node={request['node_id']} direction={request['direction']} "
                f"channel={index} mismatched={','.join(mismatched)}; "
                f"frequency: requested={_format_hz(requested_frequency)} Hz "
                f"actual={_format_hz(frequency)} Hz "
                f"delta={_format_delta_hz(frequency - requested_frequency)} Hz "
                f"tol={_format_hz(freq_tol)} Hz; "
                f"sample_rate: requested={_format_hz(requested_rate)} Hz "
                f"actual={_format_hz(sample_rate)} Hz "
                f"delta={_format_delta_hz(sample_rate - requested_rate)} Hz "
                f"tol={_format_hz(rate_tol)} Hz)"
            )
        observations.append(
            {
                "node_id": request["node_id"],
                "direction": request["direction"],
                "channel": index,
                "frequency_hz": frequency,
                "requested_frequency_hz": requested_frequency,
                "frequency_delta_hz": frequency - requested_frequency,
                "sample_rate_hz": sample_rate,
                "requested_sample_rate_hz": requested_rate,
                "sample_rate_delta_hz": sample_rate - requested_rate,
                "uri": request["uri"],
                "identity_basis": observed["identity_basis"],
            }
        )
    return observations


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--discover", action="store_true")
    mode.add_argument("--uri")
    args = parser.parse_args()
    try:
        if args.discover:
            result = {"contexts": importlib.import_module("iio").scan_contexts()}
        else:
            context = open_context(args.uri)
            if context.find_device(PHY) is None:
                result = {
                    "context_connected": True,
                    "uri": args.uri,
                    "unsupported": "Context connected; no supported ad9361-phy radio (not an executable SDR binding)",
                }
            else:
                result = {"device": describe(context, args.uri)}
        print(json.dumps(result))
        return 0
    except (ImportError, OSError, ValueError) as error:
        print(json.dumps({"error": type(error).__name__, "message": str(error)}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
