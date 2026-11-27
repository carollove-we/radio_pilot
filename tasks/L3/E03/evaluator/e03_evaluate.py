#!/usr/bin/env python3
"""Independent offline E03 analysis, preparation checks and strict hardware audit.

This program never opens a device, approves a run or transmits. File hashes detect
changes; the evaluator/operator must independently establish physical authenticity.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from e03_common import (
    AMPLITUDE,
    BIN_HZ,
    CENTER,
    FS,
    METHOD,
    OFFSET,
    SAMPLES,
    checked_ref,
    file_ref,
    finite,
    measure,
    read_cf32,
    read_json,
    reference_tone,
    require,
    sha256_file,
    write_analysis,
    write_json,
)


def utc(value):
    require(isinstance(value, str), "missing UTC timestamp")
    timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(
        timestamp.tzinfo is not None and timestamp.utcoffset().total_seconds() == 0,
        "timestamps must explicitly use UTC",
    )
    return timestamp.timestamp()


def text(value):
    return isinstance(value, str) and bool(value.strip())


def instrument_record(reference, base):
    path = checked_ref(reference, base)
    record = read_json(path)
    raw = record.get("raw_evidence")
    require(
        isinstance(raw, list) and raw,
        "instrument record must retain raw_evidence file references",
    )
    for ref in raw:
        checked_ref(ref, path.parent)
    return record


def validate_configuration(config):
    require(config.get("device_model") == "ANTSDR E316", "E316 identity required")
    for key in (
        "serial",
        "backend",
        "address",
        "frontend",
        "firmware",
        "fpga",
        "otw_format",
        "clock_source",
        "time_source",
    ):
        require(text(config.get(key)), f"missing configuration.{key}")
    require(config["backend"] in ("uhd", "soapy", "iio"), "unsupported E316 backend")
    require(config.get("cpu_format") == "fc32", "CPU format must be fc32")
    require(
        config.get("tone_offset_hz") == OFFSET
        and config.get("tone_complex_amplitude") == AMPLITUDE,
        "expected complex +100 kHz tone of amplitude 0.2",
    )
    for direction in ("tx", "rx"):
        item = config[direction]
        require(
            type(item.get("channel")) is int and item["channel"] == 0,
            f"{direction}: physical channel 0 required",
        )
        require(
            text(item.get("physical_port")),
            f"{direction}: measured physical port mapping required",
        )
        require(
            finite(item.get("frequency_hz")) and item["frequency_hz"] == CENTER,
            f"{direction}: frequency must be 430 MHz",
        )
        require(
            finite(item.get("sample_rate_hz")) and item["sample_rate_hz"] == FS,
            f"{direction}: actual sample rate must be 1 MS/s",
        )
        require(
            item.get("gain_mode") == "manual" and finite(item.get("gain_db")),
            f"{direction}: fixed manual gain required",
        )
        require(
            finite(item.get("bandwidth_hz")) and item["bandwidth_hz"] > 0,
            f"{direction}: actual analog bandwidth required",
        )


def validate_plan(plan_path):
    path = Path(plan_path)
    plan = read_json(path)
    base = path.parent
    require(
        plan.get("schema") == "gnu-radio-l3-e03-plan/v1"
        and plan.get("task") == "E03"
        and plan.get("suite_version") == "l3-transceiver-v2",
        "invalid E03 plan",
    )
    require(plan.get("frozen") is True, "plan is not frozen")
    frozen = utc(plan["frozen_at_utc"])
    require(
        frozen <= datetime.now(timezone.utc).timestamp(),
        "plan freeze date is in the future",
    )
    require(
        type(plan.get("allowed_repairs")) is int and plan["allowed_repairs"] >= 0,
        "freeze the allowed repair count",
    )
    require(plan.get("measurement") == METHOD, "measurement method/thresholds changed")
    host = plan["host"]
    for key in ("project_commit", "python", "gnuradio_version", "driver_version"):
        require(text(host.get(key)), f"missing host.{key}")
    require(
        finite(host.get("network_link_mbps")) and host["network_link_mbps"] > 0,
        "record measured network link speed",
    )
    validate_configuration(plan["configuration"])
    uncertainty = plan.get("relative_frequency_uncertainty_hz")
    require(
        finite(uncertainty) and 0 <= uncertainty <= BIN_HZ,
        "freeze independent relative uncertainty in [0, 1 bin]",
    )
    checked_ref(plan["relative_frequency_calibration"], base)
    require(
        type(plan.get("absolute_rf_required")) is bool, "declare absolute_rf_required"
    )
    if plan["absolute_rf_required"]:
        uncertainty = plan.get("rf_frequency_uncertainty_hz")
        require(
            finite(uncertainty) and 0 <= uncertainty <= BIN_HZ,
            "freeze RF uncertainty in [0, 1 bin]",
        )
        checked_ref(plan["rf_reference_calibration"], base)
    settling = plan["settling"]
    require(
        type(settling.get("discard_samples_before_capture")) is int
        and settling["discard_samples_before_capture"] >= 0,
        "freeze settling/discard samples",
    )
    checked_ref(settling["evidence"], base)
    rf = plan["rf_path"]
    require(
        text(rf.get("topology"))
        and rf.get("no_antenna") is True
        and rf.get("terminated_and_rated") is True,
        "isolated, terminated and rated RF path required",
    )
    for key in (
        "maximum_tx_power_dbm",
        "minimum_attenuation_db",
        "rx_maximum_input_dbm",
        "measured_attenuation_db",
        "cable_group_delay_ns",
    ):
        require(finite(rf.get(key)), f"missing RF path calibration: {key}")
    require(
        0 <= rf["minimum_attenuation_db"] <= rf["measured_attenuation_db"]
        and rf["cable_group_delay_ns"] >= 0,
        "invalid attenuation or group delay",
    )
    headroom = rf["rx_maximum_input_dbm"] - (
        rf["maximum_tx_power_dbm"] - rf["minimum_attenuation_db"]
    )
    require(headroom >= 10, f"RF input rating headroom {headroom} dB is below 10 dB")
    checked_ref(rf["calibration"], base)
    baseline_path = checked_ref(plan["baseline"], base)
    baseline = read_json(baseline_path)
    require(
        baseline.get("schema") == "gnu-radio-l3-e03-baseline/v1"
        and baseline.get("source") == "hardware_rx"
        and baseline.get("independent_of_candidate") is True,
        "independent hardware baseline required",
    )
    require(
        utc(baseline["measured_at_utc"]) <= frozen,
        "baseline was not frozen before the candidate run",
    )
    require(
        baseline.get("configuration") == plan["configuration"],
        "baseline configuration mismatch",
    )
    baseline_capture = checked_ref(baseline["capture"], baseline_path.parent)
    baseline_tone, _, _ = measure(
        read_cf32(baseline_capture),
        plan["relative_frequency_uncertainty_hz"],
        exact=False,
    )
    require(
        baseline_tone["complete_windows"] >= 20
        and baseline_tone["checks"]["snr"]
        and baseline_tone["checks"]["relative_frequency"],
        "independent baseline needs >=20 windows, SNR >=25 dB and correct relative tone",
    )
    linearity = baseline["linearity"]
    require(
        linearity.get("method") == "independent_input_power_step"
        and linearity.get("fixed_rx_gain_and_path") is True,
        "independent linearity evidence required",
    )
    step, observed = (
        linearity.get("input_step_db"),
        linearity.get("measured_output_step_db"),
    )
    require(
        finite(step) and finite(observed) and abs(step) >= 3,
        "linearity input step must have magnitude >=3 dB",
    )
    require(
        abs(step - observed) <= METHOD["maximum_linearity_step_error_db"],
        "independent linearity/compression test failed",
    )
    checked_ref(linearity["evidence"], baseline_path.parent)
    return plan, {
        "ready": True,
        "status": "NOT_RUN",
        "plan": file_ref(path),
        "baseline_capture": file_ref(baseline_capture),
        "baseline": file_ref(baseline_path),
        "relative_frequency_calibration": file_ref(
            checked_ref(plan["relative_frequency_calibration"], base)
        ),
        "rf_path_calibration": file_ref(checked_ref(rf["calibration"], base)),
        "linearity_evidence": file_ref(
            checked_ref(linearity["evidence"], baseline_path.parent)
        ),
        "baseline_snr_db": baseline_tone["snr_db"],
        "rx_input_rating_headroom_db": headroom,
    }


def native_report(ref, base, kind):
    path = checked_ref(ref, base)
    report = read_json(path)
    prefix = f"hardware-{kind}"
    require(
        report.get("schema_version") == f"{prefix}/v1", f"invalid native {kind} schema"
    )
    unsigned = {key: value for key, value in report.items() if key != "report_id"}
    canonical = json.dumps(
        unsigned, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    identity = f"{prefix}-{hashlib.sha256(canonical.encode()).hexdigest()[:16]}"
    require(report.get("report_id") == identity, f"native {kind} report seal mismatch")
    if kind == "runtime":
        encoded = json.dumps([report.get("session_id"), report.get("task_id")], ensure_ascii=False, separators=(",", ":"))
        task_hash = hashlib.sha256(encoded.encode()).hexdigest()
        require(path.name == "report.json" and path.parent.name == report.get("task_hash") == task_hash,
                "use the current runs/<task_hash>/report.json")
        require(report.get("status") == "finished", "native runtime has not finished")
        require(set(report.get("log_sha256", {})) == {"stdout.log", "stderr.log"}, "missing native log hashes")
        for name, digest in report["log_sha256"].items():
            checked_ref({"path": str(path.parent / name), "sha256": digest}, path.parent, nonempty=False)
    elif kind == "preflight":
        id_key = "run_id" if kind == "runtime" else "preflight_id"
        require(
            path.name == "report.json" and path.parent.name == report.get(id_key),
            f"use immutable {kind} history directory/report.json",
        )
        require(
            isinstance(report.get("files"), dict) and report["files"],
            f"missing native {kind} files",
        )
        for name, digest in report["files"].items():
            target = (path.parent / name).resolve()
            require(
                target.is_relative_to(path.parent),
                "native evidence path escapes run directory",
            )
            checked_ref(
                {"path": str(target), "sha256": digest}, path.parent, nonempty=False
            )
    else:
        require(
            path.name == f"{report.get('approval_id')}.json",
            "use immutable approval history file",
        )
    return report, path


def validate_run(run_path, plan_path, capture_path, baseline_sha256):
    run_path, plan_path, capture_path = map(Path, (run_path, plan_path, capture_path))
    run, plan = read_json(run_path), read_json(plan_path)
    base = run_path.parent
    require(
        run.get("schema") == "gnu-radio-l3-e03-run/v1"
        and run.get("source") == "hardware_rx",
        "synthetic/software data cannot pass hardware acceptance",
    )
    require(
        run.get("plan_sha256") == sha256_file(plan_path),
        "candidate references a different frozen plan",
    )
    require(
        run.get("configuration") == plan["configuration"],
        "actual configuration differs from frozen plan",
    )
    require(
        utc(plan["frozen_at_utc"]) < utc(run["started_at_utc"]),
        "plan was not frozen before candidate start",
    )
    recorded_capture = checked_ref(run["capture"], base)
    capture_sha = sha256_file(capture_path)
    require(
        capture_sha == sha256_file(recorded_capture), "candidate capture hash mismatch"
    )
    require(capture_sha != baseline_sha256, "candidate reuses independent baseline IQ")
    require(
        not np.array_equal(
            read_cf32(capture_path, exact_samples=SAMPLES), reference_tone()
        ),
        "software TX reference was substituted for hardware RX",
    )
    native = {
        kind: native_report(run["native"][kind], base, kind)
        for kind in ("preflight", "approval", "runtime")
    }
    pf, ap, rt = [native[kind][0] for kind in ("preflight", "approval", "runtime")]
    for key in ("task_id", "flowgraph_ir_id", "run_id"):
        require(text(run.get(key)), f"missing candidate {key}")
    require(
        all(document.get("task_id") == run["task_id"] for document in (pf, ap, rt)),
        "native task identity mismatch",
    )
    require(
        ap.get("flowgraph_ir_id")
        == rt.get("flowgraph_ir_id")
        == run["flowgraph_ir_id"],
        "native IR identity mismatch",
    )
    require(
        pf.get("passed") is True and pf.get("contains_tx") is True,
        "preflight did not pass TX",
    )
    require(
        isinstance(pf.get("binding"), dict)
        and pf["binding"] == rt.get("binding")
        and pf["binding"].get("flowgraph_ir_id") == run["flowgraph_ir_id"],
        "native binding/epoch mismatch",
    )
    require(
        ap.get("confirmed") is True and ap.get("transmit_confirmed") is True,
        "explicit hardware approval and TX confirmation required",
    )
    require(
        ap.get("preflight_id") == rt.get("preflight_id") == pf.get("preflight_id")
        and ap.get("preflight_report_id") == pf.get("report_id")
        and rt.get("approval_id") == ap.get("approval_id")
        and rt.get("run_id") == run["run_id"],
        "approval/preflight/run binding mismatch",
    )
    require(
        utc(ap["approved_at"]) <= utc(run["started_at_utc"]) < ap["expires_at"]
        and utc(run["started_at_utc"]) <= utc(rt["recorded_at"]),
        "approval expired or timestamps inconsistent",
    )
    consumed = read_json(
        native["approval"][1].with_name(f"{ap['approval_id']}.consumed.json")
    )
    require(
        consumed.get("approval_id") == ap["approval_id"]
        and consumed.get("run_id") == run["run_id"],
        "approval consumption belongs to another run",
    )
    require(
        rt.get("outcome") == "executed" and not rt.get("error"),
        "candidate did not finish normally",
    )
    runtime, life = rt["runtime"], rt["lifecycle"]
    require(
        type(runtime.get("exit_code")) is int
        and runtime["exit_code"] == 0
        and all(
            runtime.get(key) is False
            for key in ("timed_out", "stopped", "duration_reached")
        ),
        "timeout/Stop/duration truncation is not finite RX EOF",
    )
    require(
        all(
            life.get(key) is True
            for key in ("started", "stop_called", "wait_completed")
        )
        and "error" not in life,
        "TX/RX stop/wait lifecycle incomplete",
    )
    rt_dir = native["runtime"][1].parent
    request = {"task_id": rt["task_id"], "completion_policy": rt.get("completion_policy"),
               "python_sha256": rt.get("python_sha256"), "devices": rt["binding"].get("devices", [])}
    require(request["completion_policy"] == "eof", "native runtime must select finite EOF completion")
    for name in ("stdout", "stderr"):
        log = checked_ref(run["logs"][name], base, nonempty=False)
        require(
            sha256_file(log) == rt["log_sha256"][f"{name}.log"],
            "complete native log hash mismatch",
        )
    require(
        any(
            item.get("sha256") == capture_sha
            and item.get("bytes") == SAMPLES * 8
            and item.get("exists") is True
            and item.get("updated") is True
            and item.get("status") == "valid"
            for item in rt.get("outputs", [])
        ),
        "capture is not an output of this native run",
    )
    ir_path = checked_ref(run["flowgraph"]["ir"], base)
    checked_ref(run["flowgraph"]["grc"], base)
    python_path = checked_ref(run["flowgraph"]["python"], base)
    require(
        sha256_file(python_path)
        == request.get("python_sha256")
        == rt.get("python_sha256"),
        "submitted Python differs from approved/executed Python",
    )
    ir = read_json(ir_path)
    from gnu_radio_flowgraph_ir.recorder import FlowgraphIrRecorder

    require(
        FlowgraphIrRecorder.content_id(ir, "flowgraph-ir") == run["flowgraph_ir_id"],
        "submitted IR differs from the approved IR identity",
    )
    origin = run["capture_origin"]
    require(
        origin.get("same_flowgraph_and_run") is True
        and origin.get("rx_samples_after_settling") == SAMPLES
        and origin.get("discarded_samples_before_capture")
        == plan["settling"]["discard_samples_before_capture"],
        "RX count or settling provenance mismatch",
    )
    nodes = {item["id"]: item for item in ir["nodes"]}
    rx, tx, sink = [
        origin[key] for key in ("rx_node_id", "tx_node_id", "capture_sink_node_id")
    ]
    backend = plan["configuration"]["backend"]
    allowed = {
        "uhd": {"uhd_usrp_source", "uhd_usrp_sink"},
        "soapy": {
            "soapy_source",
            "soapy_sink",
            "soapy_custom_source",
            "soapy_custom_sink",
        },
        "iio": {
            "iio_fmcomms2_source",
            "iio_fmcomms2_sink",
            "iio_pluto_source",
            "iio_pluto_sink",
        },
    }[backend]
    require(
        nodes[rx]["block_id"] in allowed
        and nodes[rx]["block_id"].endswith("source")
        and nodes[tx]["block_id"] in allowed
        and nodes[tx]["block_id"].endswith("sink")
        and nodes[sink]["block_id"] == "blocks_file_sink",
        "hardware RX/TX and capture sink nodes required",
    )
    binding = nodes[sink]["parameters"]["file"]
    require(
        binding.get("kind") == "asset_ref"
        and any(
            item.get("asset_id") == binding.get("asset_id")
            and item.get("sha256") == capture_sha
            for item in rt["outputs"]
        ),
        "RX file sink does not bind the captured output asset",
    )
    reverse = {key: set() for key in nodes}
    for edge in ir["connections"]:
        reverse[edge["to"]["node"]].add(edge["from"]["node"])
    ancestors, pending = set(), [sink]
    while pending:
        node = pending.pop()
        if node not in ancestors:
            ancestors.add(node)
            pending.extend(reverse[node])
    require(
        rx in ancestors and {node for node in ancestors if not reverse[node]} == {rx},
        "capture must descend solely from hardware RX, not a software TX branch",
    )
    origin_doc = instrument_record(origin["evidence"], base)
    require(
        origin_doc.get("run_id") == run["run_id"]
        and origin_doc.get("capture_sha256") == capture_sha
        and origin_doc.get("actual_configuration") == run["configuration"]
        and all(
            origin_doc.get(key) == origin[key]
            for key in ("rx_node_id", "tx_node_id", "capture_sink_node_id")
        ),
        "capture origin/readback evidence mismatch",
    )
    for direction, node_id in (("rx", rx), ("tx", tx)):
        devices = [
            item
            for item in request["devices"]
            if item.get("node_id") == node_id and item.get("direction") == direction
        ]
        require(
            len(devices) == 1
            and devices[0].get("serial") == plan["configuration"]["serial"]
            and devices[0].get("channels") == [0]
            and devices[0].get("backend") == backend
            and devices[0].get("sample_rate_hz") == FS
            and devices[0].get("frequencies_hz") == [CENTER],
            "TX/RX must use the same frozen device serial in one request",
        )
        observations = [
            item
            for item in life["effective_configuration"]
            if item.get("node_id") == node_id and item.get("direction") == direction
        ]
        require(
            any(
                item.get("channel") == 0
                and item.get("frequency_hz") == CENTER
                and item.get("sample_rate_hz") == FS
                for item in observations
            ),
            f"missing actual {direction} channel/frequency/rate readback",
        )
    return run


def validate_lifecycle(run, base):
    life = run["lifecycle"]
    require(
        life.get("completion_reason") == "rx_sample_count_eof",
        "RX finite count EOF required",
    )
    keys = (
        "rx_eof_monotonic_s",
        "tx_stopped_monotonic_s",
        "rx_stopped_monotonic_s",
        "released_monotonic_s",
        "control_reopened_monotonic_s",
    )
    require(
        all(finite(life.get(key)) and life[key] >= 0 for key in keys),
        "missing lifecycle monotonic timestamps",
    )
    eof, tx, rx, released, reopened = [life[key] for key in keys]
    require(
        eof <= tx <= released and eof <= rx <= released and released - eof <= 10,
        "TX/RX must stop and release within 10 s of RX EOF",
    )
    require(
        released <= reopened <= released + 10
        and life.get("control_reopened_serial") == run["configuration"]["serial"],
        "control handle must reopen the same device within 10 s of release",
    )
    document = instrument_record(life["evidence"], base)
    require(
        document.get("run_id") == run["run_id"]
        and all(
            document.get(key) == life[key]
            for key in (*keys, "completion_reason", "control_reopened_serial")
        ),
        "lifecycle instrument evidence mismatch",
    )
    stop = life["rf_stop"]
    require(
        stop.get("verified") is True
        and stop.get("modulation_stopped") is True
        and stop.get("run_id") == run["run_id"]
        and finite(stop.get("elapsed_after_rx_eof_s"))
        and 0 <= stop["elapsed_after_rx_eof_s"] <= 10,
        "independent RF modulation stop evidence required",
    )
    document = instrument_record(stop["evidence"], base)
    require(
        all(
            document.get(key) == stop[key]
            for key in ("run_id", "modulation_stopped", "elapsed_after_rx_eof_s")
        ),
        "RF stop evidence mismatch",
    )


def validate_absolute_rf(run, plan, base, plan_base):
    rf = run["absolute_rf"]
    if rf.get("verified") is not True:
        require(
            not plan["absolute_rf_required"],
            "required absolute RF accuracy has not been measured",
        )
        return {
            "status": "NOT_RUN",
            "required": False,
            "absolute_rf_accuracy_verified": False,
            "reason": "仅验证相对频差；绝对 RF 精度未验证",
        }
    require(
        rf.get("independent_reference") is True and rf.get("run_id") == run["run_id"],
        "absolute RF needs independent frequency reference for this run",
    )
    u = plan.get("rf_frequency_uncertainty_hz")
    require(
        finite(u) and 0 <= u <= BIN_HZ and rf.get("uncertainty_hz") == u,
        "RF uncertainty must match pre-run frozen independent calibration",
    )
    checked_ref(plan["rf_reference_calibration"], plan_base)
    require(finite(rf.get("measured_peak_hz")), "missing independent RF peak")
    document = instrument_record(rf["evidence"], base)
    require(
        all(
            document.get(key) == rf[key]
            for key in (
                "run_id",
                "independent_reference",
                "measured_peak_hz",
                "uncertainty_hz",
            )
        ),
        "RF measurement evidence mismatch",
    )
    error = rf["measured_peak_hz"] - (CENTER + OFFSET)
    require(
        abs(error) <= 2 * BIN_HZ + u,
        "independent RF error exceeds 2 bin + frozen uncertainty",
    )
    return {
        "status": "PASS",
        "required": plan["absolute_rf_required"],
        "absolute_rf_accuracy_verified": True,
        "measured_peak_hz": rf["measured_peak_hz"],
        "uncertainty_hz": u,
        "evidence": file_ref(checked_ref(rf["evidence"], base)),
        "reference_calibration": file_ref(
            checked_ref(plan["rf_reference_calibration"], plan_base)
        ),
        "error_hz": error,
        "tolerance_hz": 2 * BIN_HZ + u,
    }


def compare_submission(directory, tone, freqs, psd):
    spectrum = np.loadtxt(Path(directory) / "spectrum.csv", delimiter=",", skiprows=1)
    require(
        spectrum.shape == (4096, 2) and np.isfinite(spectrum).all(),
        "invalid submitted spectrum.csv",
    )
    require(
        np.allclose(spectrum[:, 0], freqs, rtol=0, atol=0.001)
        and np.allclose(spectrum[:, 1], psd, rtol=1e-4, atol=1e-10),
        "same-IQ spectrum mismatch",
    )
    submitted = read_json(Path(directory) / "tone.json")
    for key in (
        "sample_count",
        "sample_rate_hz",
        "method",
        "complete_windows",
        "power_unit",
        "power_db_unit",
    ):
        require(submitted.get(key) == tone[key], f"submitted tone.{key} mismatch")
    for key in (
        "baseband_peak_hz",
        "rf_peak_hz",
        "relative_frequency_error_hz",
        "relative_uncertainty_hz",
        "relative_frequency_tolerance_hz",
        "snr_db",
        "power_p05_db",
        "power_p95_db",
        "power_p95_minus_p05_db",
        "tone_power",
    ):
        expected, actual = tone[key], submitted.get(key)
        require(
            actual is None
            if expected is None
            else finite(actual) and np.isclose(actual, expected, rtol=1e-4, atol=1e-10),
            f"submitted tone.{key} mismatch",
        )
    require(
        len(submitted.get("windows", [])) == len(tone["windows"]),
        "submitted window count mismatch",
    )
    for actual, expected in zip(submitted["windows"], tone["windows"]):
        for key, value in expected.items():
            require(
                actual.get(key) is None
                if value is None
                else finite(actual.get(key))
                and np.isclose(
                    actual[key],
                    value,
                    rtol=1e-4 if "sample" not in key else 0,
                    atol=1e-10,
                ),
                f"submitted window {key} mismatch",
            )
    require(
        type(submitted.get("absolute_rf_accuracy_verified")) is bool,
        "submitted tone must explicitly label absolute RF verification",
    )
    return submitted


def evaluate(submission, plan_path, run_path, out):
    submission, plan_path, run_path, out = map(
        Path, (submission, plan_path, run_path, out)
    )
    require(
        out.resolve() != submission.resolve(),
        "audit output must differ from submission directory",
    )
    require(
        not out.exists() or (out.is_dir() and not any(out.iterdir())),
        "audit output must be a new or empty directory (no overwrite/stale results)",
    )
    report = {
        "schema": "gnu-radio-l3-e03-result/v1",
        "suite_version": "l3-transceiver-v2",
        "task": "E03",
        "evaluated_at_utc": datetime.now(timezone.utc)
        .isoformat()
        .replace("+00:00", "Z"),
        "status": "FAIL",
        "absolute_rf_accuracy_verified": False,
        "checks": {},
    }

    def check(name, operation):
        try:
            value = operation()
            report["checks"][name] = {"status": "PASS"}
            return value
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            AttributeError,
        ) as error:
            report["checks"][name] = {"status": "FAIL", "reason": str(error)}
            return None

    prepared = check(
        "frozen_plan_and_independent_baseline", lambda: validate_plan(plan_path)
    )
    uncertainty = prepared[0]["relative_frequency_uncertainty_hz"] if prepared else 0.0
    capture = submission / "capture.cf32"
    measured = check(
        "rx_capture",
        lambda: measure(read_cf32(capture, exact_samples=SAMPLES), uncertainty),
    )
    submitted = None
    if measured:
        tone, freqs, psd = measured
        tone["capture"] = file_ref(capture)
        for key, passed in tone["checks"].items():
            report["checks"][key] = {"status": "PASS" if passed else "FAIL"}
        submitted = check(
            "agent_outputs", lambda: compare_submission(submission, tone, freqs, psd)
        )
        # Evidence failures must never make a correct numerical result an overall PASS.
    if prepared:
        plan, readiness = prepared
        report["readiness"] = readiness
        run = check(
            "approved_run_and_hardware_rx",
            lambda: validate_run(
                run_path, plan_path, capture, readiness["baseline_capture"]["sha256"]
            ),
        )
        if run:
            check(
                "finite_tx_rx_stop_and_reopen",
                lambda: validate_lifecycle(run, run_path.parent),
            )
            absolute = check(
                "absolute_rf",
                lambda: validate_absolute_rf(
                    run, plan, run_path.parent, plan_path.parent
                ),
            )
            if absolute:
                report["checks"]["absolute_rf"] = absolute
                report["absolute_rf_accuracy_verified"] = absolute[
                    "absolute_rf_accuracy_verified"
                ]
            if (
                submitted
                and submitted["absolute_rf_accuracy_verified"]
                != report["absolute_rf_accuracy_verified"]
            ):
                report["checks"]["agent_outputs"] = {
                    "status": "FAIL",
                    "reason": "unsupported absolute RF accuracy claim",
                }
    if all(
        item["status"] == "PASS"
        or (
            name == "absolute_rf"
            and item.get("required") is False
            and item["status"] == "NOT_RUN"
        )
        for name, item in report["checks"].items()
    ):
        report["status"] = "PASS"
    report["scope"] = (
        "relative_loopback_and_stability; absolute RF verified independently"
        if report["absolute_rf_accuracy_verified"]
        else "relative_loopback_and_stability; 绝对 RF 精度未验证"
    )
    report["inputs"] = {}
    for key, path in (
        ("plan", plan_path),
        ("run_evidence", run_path),
        ("capture", capture),
        ("agent_tone", submission / "tone.json"),
        ("agent_spectrum", submission / "spectrum.csv"),
    ):
        if path.is_file():
            report["inputs"][key] = file_ref(path)
    if measured:
        tone["status"] = report["status"]
        tone["absolute_rf_accuracy_verified"] = report["absolute_rf_accuracy_verified"]
        tone["absolute_rf"] = report["checks"].get("absolute_rf", {"status": "NOT_RUN"})
        tone["calibration_evidence"] = report.get("readiness")
        write_analysis(out, tone, freqs, psd)
        report["measurements"] = {
            key: tone[key]
            for key in (
                "sample_count",
                "complete_windows",
                "baseband_peak_hz",
                "relative_frequency_error_hz",
                "relative_frequency_tolerance_hz",
                "snr_db",
                "snr_bandwidth_hz",
                "power_p95_minus_p05_db",
                "power_unit",
                "power_db_unit",
            )
        }
        report["thresholds"] = METHOD
        report["artifacts"] = {
            name: file_ref(out / name) for name in ("tone.json", "spectrum.csv")
        }
    write_json(out / "result.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    sub = commands.add_parser("check-plan")
    sub.add_argument("--plan", type=Path, required=True)
    sub = commands.add_parser("analyze")
    sub.add_argument("--capture", type=Path, required=True)
    sub.add_argument("--out", type=Path, required=True)
    sub.add_argument("--relative-uncertainty-hz", type=float, default=0.0)
    sub = commands.add_parser("score")
    sub.add_argument("--submission-dir", type=Path, required=True)
    sub.add_argument("--plan", type=Path, required=True)
    sub.add_argument("--run-evidence", type=Path, required=True)
    sub.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "check-plan":
            _, value = validate_plan(args.plan)
            code = 0
        elif args.command == "analyze":
            require(
                not args.out.exists()
                or (args.out.is_dir() and not any(args.out.iterdir())),
                "analysis output must be a new or empty directory (no overwrite)",
            )
            tone, freqs, psd = measure(
                read_cf32(args.capture, exact_samples=SAMPLES),
                args.relative_uncertainty_hz,
            )
            tone.update(
                status="NOT_RUN",
                source="unverified_offline_iq",
                capture=file_ref(args.capture),
            )
            write_analysis(args.out, tone, freqs, psd)
            value = {
                "status": "NOT_RUN",
                "numerical_status": tone["numerical_status"],
                "absolute_rf_accuracy_verified": False,
                "out": str(args.out),
            }
            code = 0 if tone["numerical_status"] == "PASS" else 1
        else:
            value = evaluate(
                args.submission_dir, args.plan, args.run_evidence, args.out
            )
            code = 0 if value["status"] == "PASS" else 1
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
    ) as error:
        value = {
            "status": "NOT_RUN" if args.command != "score" else "FAIL",
            "ready": False,
            "reason": str(error),
        }
        code = 2
    print(json.dumps(value, ensure_ascii=False, allow_nan=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
