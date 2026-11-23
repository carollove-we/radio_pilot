"""Read-only libiio contexts for the installed GNU Radio AD936x blocks.

Never instantiate a GNU Radio IIO block here: its constructor/configuration
writes device attributes. Discovery and preflight only open control contexts.
"""

import argparse
import importlib
import json
import math
import os
import re

PHY = "ad9361-phy"
STREAMS = {"rx": "cf-ad9361-lpc", "tx": "cf-ad9361-dds-core-lpc"}
CAPABILITY_POLICY = (
    "Read-only current driver/FIR capabilities; no rate or filter writes"
)
# AD936x RFPLL (23-bit fractional-N, max step ~4.77 Hz at 6 GHz) and BBPLL
# (integer Hz rounding after FIR/clock configuration) can quantize requested
# targets by a few Hz without representing driver coercion to another band/rate.
FREQUENCY_TOLERANCE_HZ = 10.0
FREQUENCY_REL_TOL = 1e-8
SAMPLE_RATE_TOLERANCE_HZ = 2.0
SAMPLE_RATE_REL_TOL = 1e-6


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
    return values[0]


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
        filter_source = request.get("filter_source", "Auto")
        try:
            supported = available(rate_range, requested_rate)
        except ValueError:
            supported = False
        if not supported:
            if filter_source != "Off":
                issues.append(
                    {
                        "code": "IIO_SAMPLE_RATE_UNVERIFIED_FOR_CURRENT_FIR",
                        "evidence": (
                            f"{node_id} ({direction}): requested sample rate "
                            f"{_format_hz(float(requested_rate))} Hz is not in scanned "
                            f"current-FIR advertised range {rate_range} "
                            f"(filter_source={filter_source}); preflight blocks "
                            "unverified FIR-dependent rates"
                        ),
                    }
                )
            else:
                issues.append(
                    {
                        "code": "IIO_SAMPLE_RATE_UNSUPPORTED",
                        "evidence": (
                            f"{node_id} ({direction}): requested sample rate "
                            f"{_format_hz(float(requested_rate))} Hz is not in scanned "
                            f"advertised range {rate_range}"
                        ),
                    }
                )
        elif filter_source == "Off":
            fir = entry.get("fir")
            ratio_key = "decimation" if direction == "rx" else "interpolation"
            ratio = (
                fir.get(ratio_key)
                if isinstance(fir, dict) and fir.get("enabled") is True
                else None
            )
            low = _range_minimum(rate_range)
            if isinstance(ratio, int) and ratio > 1 and low is not None:
                no_fir_min = low * ratio
                if requested_rate < no_fir_min:
                    issues.append(
                        {
                            "code": "IIO_SAMPLE_RATE_UNSUPPORTED",
                            "evidence": (
                                f"{node_id} ({direction}): requested sample rate "
                                f"{_format_hz(float(requested_rate))} Hz is below the "
                                f"no-FIR floor ~{_format_hz(no_fir_min)} Hz "
                                f"(scanned range {rate_range} assumes active {ratio}x FIR; "
                                "filter_source=Off disables FIR)"
                            ),
                        }
                    )
    return issues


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
    for name, channel, attr, requested in (
        (
            "frequency_supported",
            lo,
            "frequency_available",
            request["frequencies_hz"][0],
        ),
        (
            "sample_rate_supported",
            rate,
            "sampling_frequency_available",
            request["sample_rate_hz"],
        ),
    ):
        try:
            advertised = attribute(channel, attr)
            supported = available(advertised, requested)
            filter_dependent = (
                name == "sample_rate_supported"
                and not supported
                and request.get("filter_source", "Auto") != "Off"
            )
            mark(
                name,
                None if filter_dependent else supported,
                {
                    "requested_hz": requested,
                    "advertised": advertised,
                    "policy": CAPABILITY_POLICY,
                    **(
                        {
                            "reason": "Requested rate is not advertised with the current FIR configuration; support after Auto/File/Design reconfiguration is unverified"
                        }
                        if filter_dependent
                        else {}
                    ),
                },
            )
        except (OSError, ValueError) as error:
            mark(name, None, str(error))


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
