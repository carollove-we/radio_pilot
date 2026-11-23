"""Bounded read-only capability queries. Never tune, set rates or start streams."""

import argparse
import importlib
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path

from gnu_radio_flowgraph_ir.current import write_pointer
from gnu_radio_flowgraph_ir.paths import absolute_path

CHECKS = (
    "driver_installed",
    "device_accessible",
    "frequency_supported",
    "sample_rate_supported",
    "channel_supported",
    "permissions_valid",
    "runtime_environment_ready",
)


def same(a, b):
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-6)


def ranges_support(ranges, value):
    evidence = []
    supported = False
    for item in ranges:
        low, high, step = (
            float(item.minimum()),
            float(item.maximum()),
            float(item.step()),
        )
        if (
            not all(math.isfinite(v) for v in (low, high, step))
            or step < 0
            or high < low
        ):
            raise ValueError("driver returned invalid capability range")
        evidence.append({"minimum": low, "maximum": high, "step": step})
        within = low <= value <= high
        aligned = step == 0 or math.isclose(
            value, low + round((value - low) / step) * step, rel_tol=0, abs_tol=1e-6
        )
        supported |= within and aligned
    return supported, evidence


def uhd_range(range_, value):
    evidence = {
        "minimum": range_.start(),
        "maximum": range_.stop(),
        "step": range_.step(),
        "nearest": range_.clip(value, True),
    }
    return same(evidence["nearest"], value), evidence


def gr_soapy_probe(r, mark):
    from gnuradio import soapy

    from gnu_radio_environment.scanner import EnvironmentScanner

    executable = shutil.which("SoapySDRUtil")
    if not executable:
        raise ImportError(
            "Soapy preflight needs SoapySDR Python or SoapySDRUtil identity enumeration"
        )
    mark("driver_installed", True, "gnuradio.soapy + SoapySDRUtil")
    selector = ",".join(f"{k}={v}" for k, v in r["selectors"].items())
    enumeration = subprocess.run(
        [executable, "--find=" + selector],
        capture_output=True,
        text=True,
        timeout=8,
        check=False,
    )
    found = EnvironmentScanner._parse_soapy(enumeration.stdout)
    if (
        enumeration.returncode
        or len(found) != 1
        or found[0].get("driver") != r["driver"]
        or found[0].get("serial") != r["serial"]
    ):
        raise ValueError("Soapy enumeration did not resolve one matching driver/serial")
    if r["channels"] != list(range(len(r["channels"]))):
        raise ValueError("gr-soapy preflight requires contiguous stream channels")
    cls = soapy.source if r["direction"] == "rx" else soapy.sink
    # Empty settings/tune args: capability handle only. gr-soapy checks channel
    # count in its constructor; setupStream/activateStream occur in start().
    device = cls(selector, r["cpu_format"], len(r["channels"]), "", "", [""], [""])
    mark(
        "device_accessible",
        True,
        {
            "serial": r["serial"],
            "driver": r["driver"],
            "identity_source": "exact SoapySDRUtil enumeration + constructor selectors",
        },
    )
    mark("permissions_valid", True, {"device_opened_by_effective_uid": os.geteuid()})
    freq = [
        ranges_support(device.get_frequency_range(c), f)
        for c, f in zip(r["channels"], r["frequencies_hz"])
    ]
    rates = [
        ranges_support(device.get_sample_rate_range(c), r["sample_rate_hz"])
        for c in r["channels"]
    ]
    mark(
        "channel_supported",
        True,
        {
            "requested_channels": r["channels"],
            "opened_stream_channels": len(r["channels"]),
        },
    )
    return device, freq, rates


def probe(request):
    checks = {name: {"status": "unknown", "evidence": "not reached"} for name in CHECKS}

    def mark(name, ok, evidence):
        checks[name] = {"status": "unknown" if ok is None else "passed" if ok else "failed", "evidence": evidence}

    try:
        from gnuradio import gr

        for module in request["modules"]:
            importlib.import_module("gnuradio." + module)
        compile(
            absolute_path(request["python_path"]).read_text(), request["python_path"], "exec"
        )
        if request["gui"]:
            from PyQt5 import QtWidgets

            if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
                raise ValueError("QtGUI requires DISPLAY or WAYLAND_DISPLAY")
            app = QtWidgets.QApplication([])
            app.processEvents()
        for path in request["inputs"]:
            with absolute_path(path["path"]).open("rb") as stream:
                stream.read(1)
        for path in request["outputs"]:
            target = absolute_path(path["path"])
            if not os.access(target if target.exists() else target.parent, os.W_OK):
                raise PermissionError(f"output is not writable: {target}")
        mark(
            "runtime_environment_ready",
            gr.version() == request["gnuradio_version"],
            {
                "python": sys.executable,
                "gnuradio": gr.version(),
                "modules": request["modules"],
                "effective_uid": os.geteuid(),
                "display": os.environ.get("DISPLAY"),
                "wayland_display": os.environ.get("WAYLAND_DISPLAY"),
            },
        )
    except Exception as error:  # noqa: BLE001 - driver bindings may raise backend-specific exceptions
        mark("runtime_environment_ready", False, str(error))
    r = request["device"]
    device = None
    try:
        if r["backend"] == "alsa":
            from .audio import output_device, query

            output_device(r["pcm"])
            query(r, mark)
            return checks
        if r["backend"] == "iio":
            from .iio import probe_device

            probe_device(r, mark)
            return checks
        if r["backend"] == "uhd":
            from gnuradio import uhd

            mark("driver_installed", True, "gnuradio.uhd imported")
            cls = uhd.usrp_source if r["direction"] == "rx" else uhd.usrp_sink
            # Instantiating a driver opens the device but does not start the flowgraph.
            device = cls(
                ",".join(f"{k}={v}" for k, v in r["selectors"].items()),
                uhd.stream_args(
                    cpu_format=r["cpu_format"],
                    otw_format=r["otw_format"],
                    args=r["stream_args"],
                    channels=r["channels"],
                ),
            )
            info = [dict(device.get_usrp_info(i)) for i in range(len(r["channels"]))]
            identities = [i.get("mboard_serial") for i in info]
            identity_ok = all(i == r["serial"] for i in identities)
            mark("device_accessible", identity_ok, {"serials": identities})
            mark(
                "permissions_valid",
                identity_ok,
                {"device_opened_by_effective_uid": os.geteuid()},
            )
            mark(
                "channel_supported",
                True,
                {
                    "physical_channels": r["channels"],
                    "opened_stream_channels": len(info),
                },
            )
            freq = [
                uhd_range(device.get_freq_range(i), f)
                for i, f in enumerate(r["frequencies_hz"])
            ]
            rates = [
                uhd_range(device.get_samp_rates(), r["sample_rate_hz"])
                for _ in r["channels"]
            ]
        elif r["backend"] == "soapy":
            importlib.import_module("gnuradio.soapy")
            try:
                soapy = importlib.import_module("SoapySDR")
            except ImportError:
                device, freq, rates = gr_soapy_probe(r, mark)
            else:
                mark("driver_installed", True, "SoapySDR and gnuradio.soapy imported")
                found = list(soapy.Device.enumerate(r["selectors"]))
                if len(found) != 1 or dict(found[0]).get("serial") != r["serial"]:
                    raise ValueError(
                        "device enumeration did not resolve one matching serial"
                    )
                device = soapy.Device(r["selectors"])
                identity_ok = device.getDriverKey() == r["driver"]
                mark(
                    "device_accessible",
                    identity_ok,
                    {
                        "driver": device.getDriverKey(),
                        "serial": r["serial"],
                    },
                )
                mark(
                    "permissions_valid",
                    identity_ok,
                    {"device_opened_by_effective_uid": os.geteuid()},
                )
                direction = (
                    soapy.SOAPY_SDR_RX if r["direction"] == "rx" else soapy.SOAPY_SDR_TX
                )
                count = device.getNumChannels(direction)
                ok = all(c < count for c in r["channels"])
                mark(
                    "channel_supported",
                    ok,
                    {"available_channels": count, "requested_channels": r["channels"]},
                )
                if not ok:
                    return checks
                freq = [
                    ranges_support(device.getFrequencyRange(direction, c), f)
                    for c, f in zip(r["channels"], r["frequencies_hz"])
                ]
                rates = [
                    ranges_support(
                        device.getSampleRateRange(direction, c), r["sample_rate_hz"]
                    )
                    for c in r["channels"]
                ]
        else:
            raise ValueError("unsupported capability backend")
        mark(
            "frequency_supported",
            all(v[0] for v in freq),
            {"requested_hz": r["frequencies_hz"], "ranges": [v[1] for v in freq]},
        )
        mark(
            "sample_rate_supported",
            all(v[0] for v in rates),
            {"requested_hz": r["sample_rate_hz"], "ranges": [v[1] for v in rates]},
        )
    except ImportError as error:
        mark("driver_installed", False, str(error))
    except Exception as error:  # noqa: BLE001 - driver bindings may raise backend-specific exceptions
        mark("device_accessible", False, str(error))
        # Permission is proven by opening with the current UID, never inferred from enumeration.
        checks["permissions_valid"] = {
            "status": "failed" if isinstance(error, PermissionError) else "unknown",
            "evidence": str(error),
        }
    finally:
        del device
    return checks


def main():
    import json

    parser = argparse.ArgumentParser()
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    request = json.loads(args.request.read_text())
    write_pointer(args.output, {"checks": probe(request)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
