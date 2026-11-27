#!/usr/bin/env python3
"""Independent RTL-SDR evaluator receiver for L3 E02 (probe / baseline / capture).

Uses a 100% C++ GNU Radio streaming data plane (gnuradio.soapy.source -> blocks.skiphead
-> [blocks.head] -> blocks.file_sink) so Python's GIL never enters the real-time USB IQ loop,
and does not touch Radio Pilot's Agent workflow or E316 IIO device lock.

Subcommands:
  probe    : Verify RTL-SDR identity, sample-rate ranges, and discrete R820T manual gains.
  baseline : Record passive RF noise floor at 430 MHz, verify [50, 150] kHz dynamic range
             for SNR >= 30 dB and <= -30 dB post-EOF check, and recommend gain/attenuation.
  capture  : Record independent monitor.cf32 + monitor.json covering >= 1s pre-TX and >= 1s
             post-EOF (supports fixed --duration or interactive --stop-on-enter).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import signal
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from gnuradio import blocks, gr, soapy


DEFAULT_SERIAL = "77771111153705700"
DEFAULT_FREQ_HZ = 430_000_000.0
DEFAULT_RATE_HZ = 1_000_000.0
DEFAULT_GAIN_DB = 19.7
DEFAULT_WARMUP_S = 0.50


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_json(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def welch_psd_l3(samples: np.ndarray, fs: float) -> tuple[np.ndarray, np.ndarray]:
    nfft = 4096
    hop = 2048
    w = 0.5 - 0.5 * np.cos(2.0 * np.pi * np.arange(nfft, dtype=np.float64) / nfft)
    frames = np.lib.stride_tricks.sliding_window_view(samples, nfft)[::hop]
    fft_frames = np.fft.fft(frames * w, axis=-1)
    s_raw = np.mean(np.abs(fft_frames) ** 2, axis=0) / (fs * np.sum(w**2))
    freqs = np.fft.fftshift(np.fft.fftfreq(nfft, d=1.0 / fs))
    return freqs, np.fft.fftshift(s_raw)


def create_rtlsdr_source(
    *,
    serial: str,
    freq_hz: float,
    rate_hz: float,
    gain_db: float,
    ppm: float = 0.0,
    bufflen: int = 16384,
) -> tuple[soapy.source, dict]:
    if not serial or not serial.strip():
        raise ValueError("Explicit RTL-SDR --serial is required for deterministic device binding")
    dev_args = f"serial={serial.strip()}"
    stream_args = f"bufflen={bufflen}"
    src = soapy.source("driver=rtlsdr", "fc32", 1, dev_args, stream_args, [""], [""])

    setting_keys = {info.key for info in src.get_setting_info()}
    for key, val in (
        ("direct_samp", "0"),
        ("offset_tune", "false"),
        ("iq_swap", "false"),
        ("digital_agc", "false"),
        ("biastee", "false"),
    ):
        if key in setting_keys:
            src.write_setting(key, val)

    # Set RF frequency, sample rate, and manual fixed tuner gain (AGC strictly disabled)
    src.set_frequency(0, float(freq_hz))
    src.set_sample_rate(0, float(rate_hz))
    if src.has_frequency_correction(0):
        src.set_frequency_correction(0, float(ppm))
    src.set_gain_mode(0, False)
    src.set_gain(0, "TUNER", float(gain_db))

    actual_freq = float(src.get_frequency(0))
    actual_rate = float(src.get_sample_rate(0))
    actual_gain = float(src.get_gain(0, "TUNER"))
    actual_agc = bool(src.get_gain_mode(0))
    actual_ppm = float(src.get_frequency_correction(0)) if src.has_frequency_correction(0) else 0.0

    if actual_agc:
        raise RuntimeError("RTL-SDR hardware AGC remained enabled despite manual gain configuration")
    if not math.isclose(actual_freq, freq_hz, rel_tol=1e-7, abs_tol=10.0):
        raise RuntimeError(f"RTL-SDR coerced center frequency: requested {freq_hz}, got {actual_freq}")
    if not math.isclose(actual_rate, rate_hz, rel_tol=1e-6, abs_tol=2.0):
        raise RuntimeError(f"RTL-SDR coerced sample rate: requested {rate_hz}, got {actual_rate}")

    readback = {
        "driver": "rtlsdr",
        "serial": serial.strip(),
        "channel": 0,
        "requested_frequency_hz": float(freq_hz),
        "actual_frequency_hz": actual_freq,
        "requested_sample_rate_hz": float(rate_hz),
        "actual_sample_rate_hz": actual_rate,
        "requested_tuner_gain_db": float(gain_db),
        "actual_tuner_gain_db": actual_gain,
        "agc_enabled": actual_agc,
        "frequency_correction_ppm": actual_ppm,
        "settings_applied": {
            k: src.read_setting(k)
            for k in ("direct_samp", "offset_tune", "iq_swap", "digital_agc", "biastee")
            if k in setting_keys
        },
    }
    return src, readback


def cmd_probe(args: argparse.Namespace) -> None:
    src, readback = create_rtlsdr_source(
        serial=args.serial,
        freq_hz=args.freq,
        rate_hz=args.rate,
        gain_db=args.gain,
        ppm=args.ppm,
    )
    sr_ranges = [(r.minimum(), r.maximum(), r.step()) for r in src.get_sample_rate_range(0)]
    freq_ranges = [(r.minimum(), r.maximum(), r.step()) for r in src.get_frequency_range(0)]
    gain_range = src.get_gain_range(0, "TUNER")

    test_points = [
        0.0, 0.9, 1.4, 2.7, 3.7, 7.7, 8.7, 12.5, 14.4, 15.7,
        16.6, 19.7, 20.7, 22.9, 25.4, 28.0, 29.7, 32.8, 33.8,
        36.4, 37.2, 38.6, 40.2, 42.1, 43.4, 43.9, 44.5, 48.0, 49.6,
    ]
    snapped_gains = sorted(
        {
            round((src.set_gain(0, "TUNER", g) or src.get_gain(0, "TUNER")), 2)
            for g in test_points
        }
    )
    src.set_gain(0, "TUNER", args.gain)
    del src

    report = {
        "status": "ok",
        "timestamp_utc": utc_now_iso(),
        "readback": readback,
        "capabilities": {
            "frequency_ranges_hz": freq_ranges,
            "sample_rate_ranges_sps": sr_ranges,
            "tuner_gain_range_db": [gain_range.minimum(), gain_range.maximum()],
            "verified_discrete_tuner_gains_db": snapped_gains,
        },
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))


def cmd_baseline(args: argparse.Namespace) -> None:
    out_json = args.output
    out_json.parent.mkdir(parents=True, exist_ok=True)
    tmp_cf32 = out_json.with_suffix(".baseline.cf32")

    src, readback = create_rtlsdr_source(
        serial=args.serial,
        freq_hz=args.freq,
        rate_hz=args.rate,
        gain_db=args.gain,
        ppm=args.ppm,
    )
    warmup_samples = max(0, int(round(args.warmup * args.rate)))
    target_samples = max(4096, int(round(args.duration * args.rate)))

    tb = gr.top_block("e02_rtlsdr_baseline")
    skip = blocks.skiphead(gr.sizeof_gr_complex, warmup_samples)
    head = blocks.head(gr.sizeof_gr_complex, target_samples)
    fsink = blocks.file_sink(gr.sizeof_gr_complex, str(tmp_cf32), False)
    tb.connect(src, skip, head, fsink)

    started_utc = utc_now_iso()
    t0 = time.monotonic()
    tb.run()
    t1 = time.monotonic()
    fsink.close()
    stopped_utc = utc_now_iso()
    del tb, fsink, head, skip, src

    iq = np.fromfile(tmp_cf32, dtype="<c8")
    if not args.keep_iq:
        tmp_cf32.unlink(missing_ok=True)

    freqs, psd = welch_psd_l3(iq.astype(np.complex128), args.rate)
    df = args.rate / 4096.0
    sig_band = (freqs >= 50_000.0) & (freqs <= 150_000.0)
    img_band = (freqs >= -150_000.0) & (freqs <= -50_000.0)
    dc_band = np.abs(freqs) <= 5_000.0

    inband_noise_power = float(np.sum(psd[sig_band]) * df)
    inband_noise_dbfs = 10.0 * math.log10(max(inband_noise_power, 1e-30))
    max_spur_dbfs_per_bin = 10.0 * math.log10(max(float(np.max(psd[sig_band]) * df), 1e-30))
    median_bin_dbfs = 10.0 * math.log10(max(float(np.median(psd[sig_band]) * df), 1e-30))

    target_rx_signal_dbfs = -15.0  # ~0.178 RMS full-scale, peak ~0.40 (safe from 8-bit ADC clipping)
    achievable_snr_db = target_rx_signal_dbfs - inband_noise_dbfs

    report = {
        "schema": "gnu-radio-l3-e02-rtlsdr-baseline/v1",
        "started_utc": started_utc,
        "stopped_utc": stopped_utc,
        "wall_seconds": round(t1 - t0, 4),
        "readback": readback,
        "recorded_samples": int(iq.size),
        "warmup_discarded_samples": warmup_samples,
        "fullband_rms_dbfs": round(10.0 * math.log10(max(float(np.mean(np.abs(iq) ** 2)), 1e-30)), 2),
        "max_abs_iq": round(float(np.max(np.abs(iq))), 6),
        "dc_offset": [round(float(np.mean(iq.real)), 6), round(float(np.mean(iq.imag)), 6)],
        "band_50_150khz": {
            "integrated_noise_dbfs": round(inband_noise_dbfs, 2),
            "median_bin_dbfs": round(median_bin_dbfs, 2),
            "max_spur_bin_dbfs": round(max_spur_dbfs_per_bin, 2),
            "spur_above_median_db": round(max_spur_dbfs_per_bin - median_bin_dbfs, 2),
        },
        "image_band_neg150_neg50khz_dbfs": round(
            10.0 * math.log10(max(float(np.sum(psd[img_band]) * df), 1e-30)), 2
        ),
        "dc_neg5_pos5khz_dbfs": round(
            10.0 * math.log10(max(float(np.sum(psd[dc_band]) * df), 1e-30)), 2
        ),
        "e02_readiness": {
            "recommended_active_rx_rms_range": [0.10, 0.25],
            "recommended_active_rx_peak_max": 0.70,
            "projected_inband_snr_at_minus15dbfs_db": round(achievable_snr_db, 2),
            "supports_30db_snr_and_30db_post_eof": bool(achievable_snr_db >= 33.0),
        },
    }
    write_json(out_json, report)
    print(json.dumps(report, indent=2, ensure_ascii=False))


def cmd_capture(args: argparse.Namespace) -> None:
    out_cf32 = args.output
    out_json = args.meta or out_cf32.with_suffix(".json")
    out_cf32.parent.mkdir(parents=True, exist_ok=True)

    if not args.stop_on_enter and args.duration < 4.0:
        raise ValueError(
            "E02 requires >=1s pre-TX + 1s TX + >=1s post-EOF (>=3.0s minimum); set --duration >= 4.0"
        )

    src, readback = create_rtlsdr_source(
        serial=args.serial,
        freq_hz=args.freq,
        rate_hz=args.rate,
        gain_db=args.gain,
        ppm=args.ppm,
    )
    warmup_samples = max(0, int(round(args.warmup * args.rate)))
    max_samples = None if args.stop_on_enter else int(round(args.duration * args.rate))

    tb = gr.top_block("e02_rtlsdr_monitor")
    skip = blocks.skiphead(gr.sizeof_gr_complex, warmup_samples)
    fsink = blocks.file_sink(gr.sizeof_gr_complex, str(out_cf32), False)
    head = None
    if max_samples is not None:
        head = blocks.head(gr.sizeof_gr_complex, max_samples)
        tb.connect(src, skip, head, fsink)
    else:
        tb.connect(src, skip, fsink)

    stop_event = threading.Event()
    interrupted_by_signal = False

    def handle_sig(_signum, _frame):
        nonlocal interrupted_by_signal
        interrupted_by_signal = True
        stop_event.set()
        tb.stop()

    signal.signal(signal.SIGINT, handle_sig)
    signal.signal(signal.SIGTERM, handle_sig)

    started_utc = utc_now_iso()
    t_start_mono = time.monotonic()
    tb.start()

    # Wait until C++ file_sink has consumed warmup + pre_guard_samples
    pre_guard_samples = int(round(args.pre_guard * args.rate))
    t_first_sample_mono: float | None = None
    t_last_sample_mono: float | None = None
    prev_n = 0
    max_poll_stall_s = 0.0
    last_progress_mono = time.monotonic()

    while not stop_event.is_set():
        n_written = int(fsink.nitems_read(0))
        now = time.monotonic()
        if n_written > 0 and t_first_sample_mono is None:
            t_first_sample_mono = now
        if n_written > prev_n:
            if prev_n > 0:
                max_poll_stall_s = max(max_poll_stall_s, now - last_progress_mono)
            prev_n = n_written
            last_progress_mono = now
            t_last_sample_mono = now
        if n_written >= pre_guard_samples:
            break
        if max_samples is not None and n_written >= max_samples:
            break
        time.sleep(0.04)

    ready_utc = utc_now_iso()
    print(
        f"[MONITOR READY @ {ready_utc}] Warm-up ({args.warmup:.2f}s) + pre-TX baseline "
        f"({args.pre_guard:.2f}s) secured. Trigger E316 TX now!",
        file=sys.stderr,
        flush=True,
    )

    if args.stop_on_enter:
        print(
            "[MONITOR] Press ENTER *after* E316 TX finishes; script will automatically record "
            f"{args.post_guard:.2f}s post-EOF margin before stopping...",
            file=sys.stderr,
            flush=True,
        )
        if not stop_event.is_set():
            try:
                sys.stdin.readline()
            except KeyboardInterrupt:
                interrupted_by_signal = True
        post_target = int(fsink.nitems_read(0)) + int(round(args.post_guard * args.rate))
        while not stop_event.is_set() and int(fsink.nitems_read(0)) < post_target:
            now = time.monotonic()
            cur_n = int(fsink.nitems_read(0))
            if cur_n > prev_n:
                max_poll_stall_s = max(max_poll_stall_s, now - last_progress_mono)
                prev_n = cur_n
                last_progress_mono = now
                t_last_sample_mono = now
            time.sleep(0.04)
        tb.stop()
        tb.wait()
    else:
        # Wait in a background thread so we continue tracking progress & SIGINT cleanly
        waiter = threading.Thread(target=tb.wait, daemon=True)
        waiter.start()
        while waiter.is_alive() and not stop_event.is_set():
            now = time.monotonic()
            cur_n = int(fsink.nitems_read(0))
            if cur_n > prev_n:
                max_poll_stall_s = max(max_poll_stall_s, now - last_progress_mono)
                prev_n = cur_n
                last_progress_mono = now
                t_last_sample_mono = now
            waiter.join(timeout=0.05)
        if stop_event.is_set():
            tb.stop()
        waiter.join()

    t_stop_mono = time.monotonic()
    stopped_utc = utc_now_iso()
    fsink.close()
    del tb, fsink, head, skip, src

    iq = np.memmap(out_cf32, dtype="<c8", mode="r")
    n_rec = int(iq.size)
    non_finite = int(np.count_nonzero(~np.isfinite(iq)))
    abs_iq = np.abs(iq)
    max_abs = float(np.max(abs_iq)) if n_rec > 0 else 0.0
    rms = float(np.sqrt(np.mean(abs_iq.astype(np.float64) ** 2))) if n_rec > 0 else 0.0
    del iq

    if (
        t_first_sample_mono is not None
        and t_last_sample_mono is not None
        and t_last_sample_mono > t_first_sample_mono
        and prev_n > pre_guard_samples
    ):
        steady_span_s = t_last_sample_mono - t_first_sample_mono
        delivered_rate = n_rec / steady_span_s
    else:
        steady_span_s = max(t_stop_mono - t_start_mono - args.warmup, 1e-6)
        delivered_rate = n_rec / steady_span_s

    meta = {
        "schema": "gnu-radio-l3-e02-monitor-capture/v1",
        "role": "independent_evaluator_rf_monitor",
        "started_utc": started_utc,
        "ready_for_tx_utc": ready_utc,
        "stopped_utc": stopped_utc,
        "interrupted_by_signal": interrupted_by_signal,
        "readback": readback,
        "capture": {
            "path": str(out_cf32),
            "format": "cf32_le",
            "recorded_samples": n_rec,
            "recorded_bytes": out_cf32.stat().st_size,
            "sha256": sha256_file(out_cf32),
            "warmup_discarded_samples": warmup_samples,
            "wall_seconds_total": round(t_stop_mono - t_start_mono, 6),
            "steady_window_seconds": round(steady_span_s, 6),
            "delivered_throughput_sps": round(delivered_rate, 2),
            "max_poll_stall_seconds": round(max_poll_stall_s, 6),
            "non_finite_samples": non_finite,
            "rms_amplitude": round(rms, 6),
            "max_abs_iq": round(max_abs, 6),
            "adc_clipping_suspected": bool(max_abs >= 0.96),
            "continuity": "unknown (SoapyRTLSDR provides no hardware overflow counter; checked via wall-clock throughput and max_poll_stall_seconds)",
        },
    }
    write_json(out_json, meta)
    print(json.dumps(meta, indent=2, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    def add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--serial", default=DEFAULT_SERIAL, help="Explicit RTL-SDR USB serial")
        p.add_argument("--freq", type=float, default=DEFAULT_FREQ_HZ, help="RF center frequency in Hz")
        p.add_argument("--rate", type=float, default=DEFAULT_RATE_HZ, help="Sample rate in S/s")
        p.add_argument("--gain", type=float, default=DEFAULT_GAIN_DB, help="Manual R820T tuner gain in dB")
        p.add_argument("--ppm", type=float, default=0.0, help="Frequency correction in ppm")

    p_probe = sub.add_parser("probe", help="Inspect connected RTL-SDR capabilities and discrete gains")
    add_common(p_probe)

    p_base = sub.add_parser("baseline", help="Measure passive RF noise baseline and [50,150] kHz SNR margin")
    add_common(p_base)
    p_base.add_argument("--warmup", type=float, default=DEFAULT_WARMUP_S, help="Warm-up discard in seconds")
    p_base.add_argument("--duration", type=float, default=2.0, help="Baseline duration in seconds")
    p_base.add_argument("--keep-iq", action="store_true", help="Keep raw baseline .cf32 file")
    p_base.add_argument(
        "--output",
        type=Path,
        default=Path(__file__).resolve().parent / "E02" / "baseline.json",
        help="Output baseline JSON path",
    )

    p_cap = sub.add_parser("capture", help="Record monitor.cf32 covering pre-TX, TX, and post-EOF")
    add_common(p_cap)
    p_cap.add_argument("--warmup", type=float, default=DEFAULT_WARMUP_S, help="Initial PLL/DC settle discard (s)")
    p_cap.add_argument("--pre-guard", type=float, default=1.5, help="Pre-TX baseline before READY prompt (s)")
    p_cap.add_argument("--post-guard", type=float, default=1.5, help="Post-EOF capture after ENTER in interactive mode (s)")
    p_cap.add_argument("--duration", type=float, default=10.0, help="Total recorded duration in fixed mode (s)")
    p_cap.add_argument(
        "--stop-on-enter",
        action="store_true",
        help="Record continuously until ENTER is pressed, then capture --post-guard seconds and exit",
    )
    p_cap.add_argument("--output", type=Path, required=True, help="Output monitor.cf32 path")
    p_cap.add_argument("--meta", type=Path, default=None, help="Output monitor.json metadata path")

    args = parser.parse_args()
    if args.cmd == "probe":
        cmd_probe(args)
    elif args.cmd == "baseline":
        cmd_baseline(args)
    else:
        cmd_capture(args)


if __name__ == "__main__":
    main()
