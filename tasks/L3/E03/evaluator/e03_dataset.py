#!/usr/bin/env python3
"""Prepare E03 references/templates or explicitly synthetic offline test data."""

from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path

import numpy as np
from e03_common import (
    AMPLITUDE,
    CENTER,
    FS,
    METHOD,
    OFFSET,
    SAMPLES,
    TASK_DIR,
    read_cf32,
    read_json,
    reference_tone,
    require,
    sha256_file,
    write_json,
)


def empty_ref():
    return {"path": None, "sha256": None}


def configuration_template():
    direction = {
        "channel": 0,
        "physical_port": None,
        "frequency_hz": CENTER,
        "sample_rate_hz": FS,
        "gain_mode": "manual",
        "gain_db": None,
        "bandwidth_hz": None,
    }
    return {
        "device_model": "ANTSDR E316",
        "serial": None,
        "backend": None,
        "address": None,
        "frontend": None,
        "firmware": None,
        "fpga": None,
        "cpu_format": "fc32",
        "otw_format": None,
        "clock_source": None,
        "time_source": None,
        "tx": copy.deepcopy(direction),
        "rx": copy.deepcopy(direction),
        "tone_offset_hz": OFFSET,
        "tone_complex_amplitude": AMPLITUDE,
    }


def plan_template():
    return {
        "schema": "gnu-radio-l3-e03-plan/v1",
        "suite_version": "l3-transceiver-v2",
        "task": "E03",
        "status": "NOT_RUN",
        "frozen": False,
        "frozen_at_utc": None,
        "allowed_repairs": 2,
        "host": {
            "project_commit": None,
            "python": None,
            "gnuradio_version": None,
            "driver_version": None,
            "network_link_mbps": None,
        },
        "configuration": configuration_template(),
        "measurement": copy.deepcopy(METHOD),
        "relative_frequency_uncertainty_hz": None,
        "relative_frequency_calibration": empty_ref(),
        "absolute_rf_required": False,
        "rf_frequency_uncertainty_hz": None,
        "rf_reference_calibration": empty_ref(),
        "settling": {"discard_samples_before_capture": None, "evidence": empty_ref()},
        "rf_path": {
            "topology": "E316 TX0 -> isolated attenuator/coupler path -> E316 RX0",
            "no_antenna": False,
            "terminated_and_rated": False,
            "maximum_tx_power_dbm": None,
            "minimum_attenuation_db": None,
            "rx_maximum_input_dbm": None,
            "measured_attenuation_db": None,
            "cable_group_delay_ns": None,
            "calibration": empty_ref(),
        },
        "baseline": empty_ref(),
        "notes": "Fill from independent measurements, then freeze BEFORE the candidate run. Preparation is not execution approval.",
    }


def baseline_template():
    return {
        "schema": "gnu-radio-l3-e03-baseline/v1",
        "source": "hardware_rx",
        "independent_of_candidate": False,
        "measured_at_utc": None,
        "configuration": configuration_template(),
        "capture": empty_ref(),
        "linearity": {
            "method": "independent_input_power_step",
            "input_step_db": None,
            "measured_output_step_db": None,
            "fixed_rx_gain_and_path": False,
            "evidence": empty_ref(),
        },
        "notes": "A measured baseline and compression/linearity evidence are required; CF32 I/Q ranges do not prove ADC headroom.",
    }


def run_template():
    return {
        "schema": "gnu-radio-l3-e03-run/v1",
        "source": "hardware_rx",
        "run_id": None,
        "task_id": None,
        "flowgraph_ir_id": None,
        "started_at_utc": None,
        "plan_sha256": None,
        "configuration": configuration_template(),
        "capture": empty_ref(),
        "capture_origin": {
            "rx_node_id": None,
            "tx_node_id": None,
            "capture_sink_node_id": None,
            "same_flowgraph_and_run": False,
            "rx_samples_after_settling": SAMPLES,
            "discarded_samples_before_capture": None,
            "evidence": empty_ref(),
        },
        "native": {name: empty_ref() for name in ("preflight", "approval", "runtime")},
        "flowgraph": {name: empty_ref() for name in ("ir", "grc", "python")},
        "logs": {name: empty_ref() for name in ("stdout", "stderr")},
        "lifecycle": {
            "completion_reason": None,
            "rx_eof_monotonic_s": None,
            "tx_stopped_monotonic_s": None,
            "rx_stopped_monotonic_s": None,
            "released_monotonic_s": None,
            "control_reopened_monotonic_s": None,
            "control_reopened_serial": None,
            "evidence": empty_ref(),
            "rf_stop": {
                "verified": False,
                "run_id": None,
                "modulation_stopped": False,
                "elapsed_after_rx_eof_s": None,
                "evidence": empty_ref(),
            },
        },
        "absolute_rf": {
            "verified": False,
            "run_id": None,
            "independent_reference": False,
            "measured_peak_hz": None,
            "uncertainty_hz": None,
            "evidence": empty_ref(),
        },
    }


def prepare(directory):
    directory = Path(directory)
    data = directory / "data"
    evaluator = directory / "evaluator"
    files = [data / "tx-reference.cf32", data / "public-manifest.json"] + [
        evaluator / name
        for name in (
            "evaluation-plan.template.json",
            "baseline.template.json",
            "run-evidence.template.json",
        )
    ]
    require(
        not any(path.exists() for path in files),
        "preparation targets exist; use verify or a new --directory (no overwrite)",
    )
    data.mkdir(parents=True, exist_ok=True)
    reference_tone().tofile(data / "tx-reference.cf32")
    write_json(
        data / "public-manifest.json",
        {
            "schema": "gnu-radio-l3-e03-public-input/v1",
            "task": "E03",
            "suite_version": "l3-transceiver-v2",
            "status": "NOT_RUN",
            "purpose": "deterministic_software_tx_reference_not_rx_capture",
            "file": {
                "path": "tx-reference.cf32",
                "format": "cf32_le",
                "bytes": SAMPLES * 8,
                "sample_count": SAMPLES,
                "sha256": sha256_file(data / "tx-reference.cf32"),
            },
            "tx": {
                "frequency_hz": CENTER,
                "sample_rate_hz": FS,
                "channel": 0,
                "tone_offset_hz": OFFSET,
                "complex_amplitude": AMPLITUDE,
            },
            "rx": {
                "frequency_hz": CENTER,
                "sample_rate_hz": FS,
                "channel": 0,
                "sample_count_after_settling": SAMPLES,
            },
            "termination": "TX and RX must stop on finite RX completion; reference file length is not a TX lifetime policy",
        },
    )
    for name, value in (
        ("evaluation-plan", plan_template()),
        ("baseline", baseline_template()),
        ("run-evidence", run_template()),
    ):
        write_json(evaluator / f"{name}.template.json", value)
    return verify(directory)


def verify(directory):
    data = Path(directory) / "data"
    manifest = read_json(data / "public-manifest.json")
    require(
        manifest.get("schema") == "gnu-radio-l3-e03-public-input/v1",
        "invalid manifest schema",
    )
    require(
        manifest.get("purpose") == "deterministic_software_tx_reference_not_rx_capture",
        "reference must not be labelled RX",
    )
    info = manifest["file"]
    path = data / "tx-reference.cf32"
    require(
        info
        == {
            "path": path.name,
            "format": "cf32_le",
            "bytes": SAMPLES * 8,
            "sample_count": SAMPLES,
            "sha256": sha256_file(path),
        },
        "manifest/file mismatch",
    )
    samples = read_cf32(path, exact_samples=SAMPLES)
    require(
        np.array_equal(samples, reference_tone()), "reference tone content mismatch"
    )
    require(
        manifest["tx"]
        == {
            "frequency_hz": CENTER,
            "sample_rate_hz": FS,
            "channel": 0,
            "tone_offset_hz": OFFSET,
            "complex_amplitude": AMPLITUDE,
        },
        "incorrect TX requirements",
    )
    return {
        "status": "NOT_RUN",
        "reference_verified": True,
        "sample_count": SAMPLES,
        "bytes": SAMPLES * 8,
        "sha256": info["sha256"],
    }


def demo(out):
    out = Path(out)
    require(not out.exists(), "demo output exists; choose a new --out")
    out.mkdir(parents=True)
    rng = np.random.default_rng(20261127)
    noise = (rng.normal(size=SAMPLES) + 1j * rng.normal(size=SAMPLES)) * 0.001
    samples = (0.4 * reference_tone() + noise).astype("<c8")
    samples.tofile(out / "synthetic-rx.cf32")
    write_json(
        out / "synthetic.json",
        {
            "source": "synthetic",
            "status": "NOT_RUN",
            "seed": 20261127,
            "capture": {
                "path": "synthetic-rx.cf32",
                "sha256": sha256_file(out / "synthetic-rx.cf32"),
            },
            "expected_numerical_status": "PASS",
            "hardware_acceptance": "NOT_RUN",
            "note": "Not a real RF capture; never submit as hardware evidence.",
        },
    )
    return {"status": "NOT_RUN", "source": "synthetic", "directory": str(out)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("prepare", "verify"):
        sub = commands.add_parser(name)
        sub.add_argument("--directory", type=Path, default=TASK_DIR)
    sub = commands.add_parser("demo")
    sub.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        value = (
            demo(args.out)
            if args.command == "demo"
            else globals()[args.command](args.directory)
        )
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(2, f"E03 data error: {error}\n")
    print(json.dumps(value, ensure_ascii=False))


if __name__ == "__main__":
    main()
