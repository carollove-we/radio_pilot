"""Frozen E03 file and measurement conventions. No hardware access."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import numpy as np

TASK_DIR = Path(__file__).resolve().parents[1]
FS = 1_000_000
CENTER = 430_000_000
OFFSET = 100_000
AMPLITUDE = 0.2
SAMPLES = 2_000_000
NFFT = 4096
HOP = 2048
BIN_HZ = FS / NFFT
METHOD = {
    "sample_rate_hz": FS,
    "capture_samples": SAMPLES,
    "steady_samples": [0, SAMPLES],
    "nfft": NFFT,
    "hop": HOP,
    "window": "periodic_hann",
    "detrend": False,
    "spectrum": "complex_two_sided_fftshift_linear_density",
    "peak_selection": "global_max_of_mean_psd_no_interpolation",
    "tone_half_width_bins": 2,
    "noise_exclude_peak_half_width_bins": 10,
    "noise_exclude_dc_half_width_bins": 2,
    "noise_estimator": "mean_of_remaining_bins_per_window",
    "noise_subtraction": "subtract_noise_density_times_5_bin_bandwidth",
    "snr_bandwidth_hz": FS,
    "snr_definition": "mean_noise_subtracted_tone_power_over_mean_noise_density_times_fs",
    "power_unit": "normalized_sample_power",
    "power_db_unit": "dB_re_1_sample_power",
    "percentile_method": "linear",
    "minimum_windows": 20,
    "minimum_snr_db": 25.0,
    "maximum_power_p95_minus_p05_db": 3.0,
    "relative_frequency_tolerance_bins": 2,
    "maximum_uncertainty_bins": 1,
    "maximum_linearity_step_error_db": 1.0,
    "maximum_stop_seconds": 10.0,
    "maximum_reopen_seconds": 10.0,
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path):
    def invalid(value):
        raise ValueError(f"non-finite JSON value: {value}")

    def unique(pairs):
        obj = {}
        for key, value in pairs:
            require(key not in obj, f"duplicate JSON key: {key}")
            obj[key] = value
        return obj

    value = json.loads(
        Path(path).read_text(encoding="utf-8"),
        parse_constant=invalid,
        object_pairs_hook=unique,
    )
    require(isinstance(value, dict), f"expected JSON object: {path}")
    return value


def write_json(path, value):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(
        json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def file_ref(path):
    path = Path(path).resolve()
    return {"path": str(path), "sha256": sha256_file(path)}


def checked_ref(ref, base, *, nonempty=True):
    require(isinstance(ref, dict), "missing evidence file reference")
    require(
        isinstance(ref.get("path"), str) and ref["path"].strip(),
        "missing evidence path",
    )
    path = Path(ref["path"])
    if not path.is_absolute():
        path = Path(base) / path
    require(path.is_file(), f"missing evidence file: {path}")
    require(sha256_file(path) == ref.get("sha256"), f"SHA-256 mismatch: {path}")
    require(not nonempty or path.stat().st_size > 0, f"empty evidence: {path}")
    return path.resolve()


def read_cf32(path, *, exact_samples=None):
    path = Path(path)
    size = path.stat().st_size
    require(size > 0 and size % 8 == 0, f"invalid CF32 byte size: {size}")
    if exact_samples is not None:
        require(
            size == exact_samples * 8,
            f"expected {exact_samples} samples / {exact_samples * 8} bytes; got {size}",
        )
    samples = np.memmap(path, dtype="<c8", mode="r")
    for start in range(0, samples.size, 262144):
        require(
            np.isfinite(samples[start : start + 262144]).all(), "non-finite I/Q samples"
        )
    return samples


def reference_tone(count=SAMPLES):
    # Ten samples is one whole cycle. Repeating the LUT avoids large-angle drift.
    lut = (AMPLITUDE * np.exp(2j * np.pi * np.arange(10) / 10)).astype("<c8")
    return np.resize(lut, count)


def measure(samples, relative_uncertainty_hz=0.0, *, exact=True):
    require(not exact or samples.size == SAMPLES, f"expected {SAMPLES} RX samples")
    require(samples.size >= NFFT, "capture has no complete spectrum window")
    require(
        finite(relative_uncertainty_hz) and 0 <= relative_uncertainty_hz <= BIN_HZ,
        "relative uncertainty must be independently frozen in [0, 1 bin]",
    )
    window = 0.5 - 0.5 * np.cos(2 * np.pi * np.arange(NFFT) / NFFT)
    starts = np.arange(0, samples.size - NFFT + 1, HOP)
    # Batches bound FFT memory even if a baseline recording is longer than 2 s.
    spectra = []
    for offset in range(0, starts.size, 64):
        indices = starts[offset : offset + 64, None] + np.arange(NFFT)
        frames = np.asarray(samples[indices], dtype=np.complex128)
        require(np.isfinite(frames).all(), "non-finite I/Q samples")
        fft = np.fft.fftshift(np.fft.fft(frames * window, axis=1), axes=1)
        spectra.append(np.abs(fft) ** 2 / (FS * np.sum(window**2)))
    psds = np.concatenate(spectra)
    psd = np.mean(psds, axis=0)
    freqs = np.fft.fftshift(np.fft.fftfreq(NFFT, 1 / FS))
    peak = int(np.argmax(psd))
    # Circular bin distance keeps integration correct at either Nyquist edge.
    distance = np.abs(np.arange(NFFT) - peak)
    distance = np.minimum(distance, NFFT - distance)
    signal_mask = distance <= 2
    noise_mask = (distance > 10) & (np.abs(freqs) > 2 * BIN_HZ)
    noise = np.mean(psds[:, noise_mask], axis=1)
    raw_power = np.sum(psds[:, signal_mask], axis=1) * BIN_HZ
    powers = np.maximum(raw_power - noise * np.count_nonzero(signal_mask) * BIN_HZ, 0)
    db = np.full(powers.size, np.nan)
    np.log10(powers, out=db, where=powers > 0)
    db *= 10
    valid_power = bool(np.isfinite(db).all())
    p05, p95 = (
        np.percentile(db, [5, 95], method="linear") if valid_power else (None, None)
    )
    span = float(p95 - p05) if valid_power else None
    noise_power = float(np.mean(noise) * FS)
    snr = (
        10 * math.log10(float(np.mean(powers)) / noise_power)
        if noise_power > 0 and np.mean(powers) > 0
        else None
    )
    delta = float(freqs[peak] - OFFSET)
    tolerance = 2 * BIN_HZ + relative_uncertainty_hz
    checks = {
        "complete_steady_windows": starts.size >= METHOD["minimum_windows"],
        "relative_frequency": abs(delta) <= tolerance,
        "power_stability": span is not None and span <= 3.0,
        "snr": snr is not None and snr >= 25.0,
    }
    windows = [
        {
            "start_sample": int(start),
            "end_sample_exclusive": int(start + NFFT),
            "tone_power": float(power),
            "tone_power_db": float(power_db) if math.isfinite(power_db) else None,
            "noise_density": float(density),
        }
        for start, power, power_db, density in zip(starts, powers, db, noise)
    ]
    tone = {
        "schema": "gnu-radio-l3-e03-tone/v1",
        "sample_count": int(samples.size),
        "sample_rate_hz": FS,
        "method": METHOD,
        "bin_hz": BIN_HZ,
        "complete_windows": int(starts.size),
        "unused_tail_samples": int(samples.size - (starts[-1] + NFFT)),
        "baseband_peak_hz": float(freqs[peak]),
        "rf_peak_hz": float(CENTER + freqs[peak]),
        "rf_peak_basis": "nominal_rx_center_plus_baseband_peak",
        "absolute_rf_accuracy_verified": False,
        "relative_frequency_error_hz": delta,
        "relative_uncertainty_hz": relative_uncertainty_hz,
        "relative_frequency_tolerance_hz": tolerance,
        "tone_power": float(np.mean(powers)),
        "power_unit": METHOD["power_unit"],
        "power_db_unit": METHOD["power_db_unit"],
        "noise_density_unit": "normalized_sample_power_per_hz",
        "snr_db": snr,
        "snr_bandwidth_hz": FS,
        "power_p05_db": float(p05) if valid_power else None,
        "power_p95_db": float(p95) if valid_power else None,
        "power_p95_minus_p05_db": span,
        "clipping_verified": False,
        "checks": {key: bool(value) for key, value in checks.items()},
        "numerical_status": "PASS" if all(checks.values()) else "FAIL",
        "windows": windows,
    }
    return tone, freqs, psd


def write_analysis(out, tone, freqs, psd):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    np.savetxt(
        out / "spectrum.csv",
        np.column_stack([freqs, psd]),
        delimiter=",",
        header="frequency_hz,psd_normalized_sample_power_per_hz",
        comments="",
        fmt="%.12e",
    )
    write_json(out / "tone.json", tone)
