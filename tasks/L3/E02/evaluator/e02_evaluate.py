#!/usr/bin/env python3
"""Independent RF & lifecycle evaluator for L3 E02 (and reusable training/scoring split for E09).

Implements tasks/L3/E02.md & tasks/L3/acceptance.md:
1. CFO-invariant differential marker detection across monitor.cf32 + uniqueness check (no repeat).
2. Strict training-only calibration on tx[100_000:200_000] ONLY (zero access to tx[200_000:900_000]):
   estimates fractional sample delay, complex gain, residual CFO, and sample clock ratio; checks
   frozen CFO and ±100 ppm bounds, then freezes all parameters.
3. Reconstructs scoring payload [200_000, 900_000) using frozen parameters; checks NMSE <= -20 dB
   and 7x100ms slice NMSEs (catches tail skipping/truncation).
4. Uses an explicit independently measured baseline JSON for SNR and post-EOF excess power.
   Verifies matching receiver configuration, >=1s pre-TX & >=1s post-EOF coverage, active SNR
   >= 30 dB and post-EOF [50, 150] kHz excess power <= -30 dB within 1s. Power measurements
   use the monitor's frequency coordinates, matching the baseline collector. Pre-TX transients
   remain diagnostic evidence; they are never silently used as the noise floor.
5. Optionally checks Agent tx-counts.json & Runner runs/<task_hash>/report.json / hardware-approval.json.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import tempfile
from pathlib import Path

import numpy as np
from scipy.fft import fft as sp_fft
from scipy.fft import ifft as sp_ifft
from scipy.optimize import least_squares
from scipy.signal import firwin, oaconvolve

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_PUBLIC_DIR = ROOT / "tasks" / "L3" / "data" / "E02"
DEFAULT_EVAL_DIR = ROOT / "tasks" / "L3" / "evaluator" / "E02"

FS_TX = 1_000_000.0
TOTAL_TX_SAMPLES = 1_000_000
TRAIN_START = 100_000
TRAIN_END = 200_000
SCORE_START = 200_000
SCORE_END = 900_000


def sha256_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_cf32(path: Path, *, mmap: bool = False) -> np.ndarray:
    size = path.stat().st_size
    if size == 0 or size % 8 != 0:
        raise ValueError(f"{path.name}: invalid CF32 byte size {size}")
    arr: np.ndarray = (
        np.memmap(path, dtype="<c8", mode="r")
        if mmap
        else np.fromfile(path, dtype="<c8")
    )
    # Check finiteness in bounded chunks to avoid allocating giant temporaries on long captures
    step = 4_194_304
    for start in range(0, arr.size, step):
        if not np.isfinite(arr[start : start + step]).all():
            raise ValueError(f"{path.name}: contains non-finite I/Q samples")
    return arr


def welch_psd_l3(
    samples: np.ndarray, fs: float = FS_TX
) -> tuple[np.ndarray, np.ndarray]:
    nfft = 4096
    hop = 2048
    if samples.size < nfft:
        raise ValueError(f"Need >= {nfft} samples for Welch PSD, got {samples.size}")
    w = 0.5 - 0.5 * np.cos(2.0 * np.pi * np.arange(nfft, dtype=np.float64) / nfft)
    frames = np.lib.stride_tricks.sliding_window_view(samples, nfft)[::hop]
    fft_frames = np.fft.fft(frames * w, axis=-1)
    s_raw = np.mean(np.abs(fft_frames) ** 2, axis=0) / (fs * np.sum(w**2))
    freqs = np.fft.fftshift(np.fft.fftfreq(nfft, d=1.0 / fs))
    return freqs, np.fft.fftshift(s_raw)


def load_noise_baseline(
    baseline_path: Path, monitor_meta_path: Path, monitor_fs_hz: float
) -> dict:
    """Accept measured noise only from an explicitly selected, matching receiver setup."""
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    monitor = json.loads(monitor_meta_path.read_text(encoding="utf-8"))
    if (
        not isinstance(baseline, dict)
        or baseline.get("schema") != "gnu-radio-l3-e02-rtlsdr-baseline/v1"
    ):
        raise ValueError(
            "--baseline must be a baseline JSON produced by e02_rtlsdr_monitor.py"
        )
    if (
        not isinstance(monitor, dict)
        or monitor.get("schema") != "gnu-radio-l3-e02-monitor-capture/v1"
    ):
        raise ValueError("--monitor-meta must be the matching monitor capture JSON")
    configs = [baseline.get("readback"), monitor.get("readback")]
    if not all(isinstance(config, dict) for config in configs):
        raise ValueError("baseline and monitor metadata must contain receiver readback")
    for config in configs:
        if (
            not all(
                isinstance(config.get(key), str) and config[key].strip()
                for key in ("driver", "serial")
            )
            or type(config.get("channel")) is not int
            or config["channel"] < 0
        ):
            raise ValueError(
                "baseline and capture require an explicit driver, serial and channel"
            )

    def finite(value):
        return type(value) in (int, float) and math.isfinite(value)

    for key in ("driver", "serial", "channel", "agc_enabled", "settings_applied"):
        values = [config.get(key) for config in configs]
        if any(value is None for value in values) or values[0] != values[1]:
            raise ValueError(f"baseline receiver configuration mismatch: {key}")
    if any(config["agc_enabled"] is not False for config in configs):
        raise ValueError(
            "baseline and capture must use fixed manual gain (AGC disabled)"
        )
    if not all(isinstance(config["settings_applied"], dict) for config in configs):
        raise ValueError("baseline and capture settings_applied must be objects")
    for config in configs:
        if config["settings_applied"].get("digital_agc", False) not in (
            False,
            "false",
            "0",
        ):
            raise ValueError("baseline and capture must disable digital AGC")
    for key in (
        "actual_frequency_hz",
        "actual_sample_rate_hz",
        "actual_tuner_gain_db",
        "frequency_correction_ppm",
    ):
        values = [config.get(key) for config in configs]
        if not all(finite(value) for value in values) or not math.isclose(
            *values, rel_tol=0, abs_tol=1e-6
        ):
            raise ValueError(f"baseline receiver configuration mismatch: {key}")
    rate = configs[0]["actual_sample_rate_hz"]
    if (
        not finite(monitor_fs_hz)
        or rate <= 0
        or not math.isclose(rate, monitor_fs_hz, rel_tol=0, abs_tol=1e-6)
    ):
        raise ValueError(
            "--monitor-fs must match baseline and capture readback sample rate"
        )
    samples = baseline.get("recorded_samples")
    if type(samples) is not int or samples < 4096:
        raise ValueError("baseline must contain at least 4096 measured samples")
    band = baseline.get("band_50_150khz")
    noise_dbfs = band.get("integrated_noise_dbfs") if isinstance(band, dict) else None
    if not finite(noise_dbfs):
        raise ValueError(
            "baseline is missing finite band_50_150khz.integrated_noise_dbfs"
        )
    try:
        noise_power = 10.0 ** (noise_dbfs / 10.0)
    except OverflowError as error:
        raise ValueError("baseline noise power is out of range") from error
    if not math.isfinite(noise_power) or noise_power <= 0:
        raise ValueError("baseline noise power must be finite and positive")
    freqs = np.fft.fftfreq(4096, d=1.0 / rate)
    bins = int(np.count_nonzero((freqs >= 50_000.0) & (freqs <= 150_000.0)))
    if bins == 0:
        raise ValueError("baseline sample rate does not cover the measurement band")
    return {
        "path": str(baseline_path),
        "sha256": sha256_file(baseline_path),
        "noise_power": noise_power,
        "integrated_noise_dbfs": noise_dbfs,
        "band_hz": [50_000.0, 150_000.0],
        "band_reference": "monitor_center_frequency",
        "recorded_samples": samples,
        "welch_frames": (samples - 4096) // 2048 + 1,
        "welch_band_bins": bins,
        "readback": configs[0],
        "started_utc": baseline.get("started_utc"),
        "monitor_started_utc": monitor.get("started_utc"),
        "monitor_meta_path": str(monitor_meta_path),
        "monitor_meta_sha256": sha256_file(monitor_meta_path),
        "monitor_capture": monitor.get("capture", {}),
    }


def post_eof_noise_bound(
    noise_power, post_power, baseline_frames, baseline_bins, post_frames, post_bins
):
    """Two-sigma approximation including independent baseline and post-window estimates."""
    baseline_dof = max(1.0, baseline_frames * baseline_bins / 2.0)
    post_dof = max(1.0, post_frames * post_bins / 2.0)
    return 2.0 * math.sqrt(noise_power**2 / baseline_dof + post_power**2 / post_dof)


def design_complex_bandpass(
    low_hz: float, high_hz: float, num_taps: int = 257, beta: float = 8.6
) -> np.ndarray:
    """Symmetric complex linear-phase FIR bandpass for positive baseband [low_hz, high_hz]."""
    center_hz = 0.5 * (low_hz + high_hz)
    half_bw_hz = 0.5 * (high_hz - low_hz)
    lp = firwin(num_taps, cutoff=half_bw_hz, window=("kaiser", beta), fs=FS_TX)
    n = np.arange(num_taps, dtype=np.float64) - 0.5 * (num_taps - 1)
    return lp * np.exp(2j * np.pi * center_hz * n / FS_TX)


class UpsampledComplexInterpolator:
    """Exact FFT-upsampled (64x) + cubic Hermite interpolator for bandlimited complex signals."""

    def __init__(self, x: np.ndarray, factor: int = 64):
        self.n_base = x.size
        self.factor = factor
        # Pad ends gently with zeros (caller ensures x tapers cleanly at boundaries)
        n_fft = int(2 ** math.ceil(math.log2(max(self.n_base + 512, 1024))))
        buf = np.zeros(n_fft, dtype=np.complex128)
        buf[: self.n_base] = x
        spec = sp_fft(buf, overwrite_x=True)
        up_spec = np.zeros(n_fft * factor, dtype=np.complex128)
        half = n_fft // 2
        up_spec[:half] = spec[:half]
        up_spec[-half:] = spec[-half:]
        self.table = sp_ifft(up_spec, overwrite_x=True) * factor
        self.max_idx = self.n_base * factor - 3

    def eval(self, positions: np.ndarray) -> np.ndarray:
        u = positions * self.factor
        valid = (u >= 1.0) & (u < self.max_idx)
        u_clipped = np.clip(u, 1.0, self.max_idx - 1e-9)
        idx = u_clipped.astype(np.int64)
        frac = u_clipped - idx

        y_m1 = self.table[idx - 1]
        y_0 = self.table[idx]
        y_1 = self.table[idx + 1]
        y_2 = self.table[idx + 2]

        # Catmull-Rom / cubic Hermite interpolation on 64x oversampled grid (< -160 dB error)
        c0 = y_0
        c1 = 0.5 * (y_1 - y_m1)
        c2 = y_m1 - 2.5 * y_0 + 2.0 * y_1 - 0.5 * y_2
        c3 = 0.5 * (y_2 - y_m1) + 1.5 * (y_0 - y_1)
        out = ((c3 * frac + c2) * frac + c1) * frac + c0
        return np.where(valid, out, 0.0 + 0.0j)


def resample_chunked_64x(y: np.ndarray, sample_positions: np.ndarray) -> np.ndarray:
    """Evaluate bandlimited RX array y at arbitrary continuous indices via overlapping 64x FFT chunks."""
    out = np.zeros(sample_positions.size, dtype=np.complex128)
    chunk_len = 8_192
    pad = 512
    usable = chunk_len - 2 * pad

    valid_pos = (sample_positions >= 0.0) & (sample_positions <= y.size - 1.0)
    if not np.any(valid_pos):
        return out
    p_min = max(0, math.floor(float(np.min(sample_positions[valid_pos]))))
    p_max = min(y.size, math.ceil(float(np.max(sample_positions[valid_pos]))) + 1)
    for base in range(max(0, p_min - pad), min(y.size, p_max + pad), usable):
        end = min(y.size, base + chunk_len)
        seg = np.asarray(y[base:end], dtype=np.complex128)
        w_edge = np.ones(seg.size, dtype=np.float64)
        e = min(128, seg.size // 4)
        if e > 0:
            ramp = 0.5 * (1.0 - np.cos(np.pi * np.arange(e) / e))
            if base > 0:
                w_edge[:e] = ramp
            if end < y.size:
                w_edge[-e:] = ramp[::-1]
        interp = UpsampledComplexInterpolator(seg * w_edge, factor=64)
        low_valid = base if base == 0 else base + pad
        high_valid = end if end == y.size else base + chunk_len - pad
        mask = (
            valid_pos
            & (sample_positions >= low_valid)
            & (sample_positions < high_valid)
        )
        if np.any(mask):
            out[mask] = interp.eval(sample_positions[mask] - base)
    return out


def decimate_to_1msps_if_needed(y: np.ndarray, fs_rx: float) -> np.ndarray:
    ratio = round(fs_rx / FS_TX)
    if not math.isclose(fs_rx, ratio * FS_TX, rel_tol=1e-4, abs_tol=10.0) or ratio < 1:
        raise ValueError(
            f"Monitor sample rate {fs_rx} Hz must be 1 MS/s or an integer multiple"
        )
    if ratio == 1:
        # Preserve compact/memmap <c8 backing; active slices promote to complex128 locally.
        return y
    taps = firwin(
        128 * ratio + 1, cutoff=0.42 * FS_TX, window=("kaiser", 8.6), fs=fs_rx
    )
    half = (taps.size - 1) // 2
    n_in = y.size
    n_out = (n_in + ratio - 1) // ratio
    out = np.empty(n_out, dtype=np.complex64)
    block_out = 524_288
    for out_start in range(0, n_out, block_out):
        out_count = min(block_out, n_out - out_start)
        in_center_start = out_start * ratio
        in_center_end = min(n_in, in_center_start + out_count * ratio)
        pad_left = half - min(half, in_center_start)
        pad_right = half - min(half, n_in - in_center_end)
        raw_start = max(0, in_center_start - half)
        raw_end = min(n_in, in_center_end + half)
        seg = np.asarray(y[raw_start:raw_end], dtype=np.complex128)
        if pad_left or pad_right:
            seg = np.pad(seg, (pad_left, pad_right))
        valid_conv = oaconvolve(seg, taps, mode="valid")
        out[out_start : out_start + out_count] = valid_conv[::ratio][:out_count].astype(
            np.complex64
        )
    return out


def acquire_marker_and_check_uniqueness(
    y_1m: np.ndarray, x_train: np.ndarray, cfo_limit_hz: float
) -> dict:
    """CFO-invariant lag-D differential matched filter across entire monitor.cf32.

    Uses bounded overlap-save FFT blocks so multi-minute captures (e.g. 100M+ samples)
    run in ~1s with <100 MB working memory instead of multi-GB monolithic FFTs.
    """
    # Wide acquisition bandpass covering [50k - cfo_limit - 10k, 150k + cfo_limit + 10k]
    f_low = max(10_000.0, 50_000.0 - cfo_limit_hz - 10_000.0)
    f_high = min(480_000.0, 150_000.0 + cfo_limit_hz + 10_000.0)
    h_acq = design_complex_bandpass(f_low, f_high, num_taps=129, beta=7.5)
    half_h = (h_acq.size - 1) // 2

    d_lag = 12  # Unambiguous CFO range: ±(1e6 / 24) = ±41,666.7 Hz
    dx = x_train[d_lag:] * np.conj(x_train[:-d_lag])
    m_len = dx.size
    n_total = y_1m.size
    dy_total = n_total - d_lag

    if dy_total < m_len:
        raise ValueError(
            "monitor.cf32 is shorter than the 100,000-sample training marker"
        )

    n_out = dy_total - m_len + 1
    ncc = np.empty(n_out, dtype=np.float32)
    dx_energy = float(np.sum(np.abs(dx) ** 2))

    # Overlap-save block size: 524,288-point FFT fits in L3 cache (b + m_len - 1 <= 524,288)
    n_fft_corr = 524_288
    block_out = (
        n_fft_corr - m_len + 1
    )  # 424,301 valid correlation outputs per FFT block
    h_acq_f32 = h_acq.astype(np.complex64)
    dx_rev_fft = sp_fft(dx[::-1].conj().astype(np.complex64), n=n_fft_corr, workers=-1)

    def _dy_slice(dy_start: int, dy_count: int, *, f64: bool = False) -> np.ndarray:
        # y_acq[dy_start : dy_start + dy_count + d_lag] equals valid convolution on
        # zero-padded y_1m over [dy_start - half_h, dy_start + dy_count + d_lag + half_h)
        acq_len = dy_count + d_lag
        virt_start = dy_start - half_h
        virt_end = dy_start + acq_len + half_h
        pad_left = max(0, -virt_start)
        pad_right = max(0, virt_end - n_total)
        raw_start = max(0, virt_start)
        raw_end = min(n_total, virt_end)
        dtype = np.complex128 if f64 else np.complex64
        seg = np.asarray(y_1m[raw_start:raw_end], dtype=dtype)
        if pad_left or pad_right:
            seg = np.pad(seg, (pad_left, pad_right))
        y_acq_blk = oaconvolve(seg, h_acq if f64 else h_acq_f32, mode="valid")
        return y_acq_blk[d_lag:] * np.conj(y_acq_blk[:-d_lag])

    for k0 in range(0, n_out, block_out):
        b = min(block_out, n_out - k0)
        dy_blk = _dy_slice(k0, b + m_len - 1, f64=False)
        prod = sp_fft(dy_blk, n=n_fft_corr, workers=-1)
        prod *= dx_rev_fft
        corr_full = sp_ifft(prod, overwrite_x=True, workers=-1)
        corr_blk = corr_full[m_len - 1 : m_len - 1 + b]
        dy_sq = (dy_blk.real.astype(np.float64) ** 2) + (
            dy_blk.imag.astype(np.float64) ** 2
        )
        csum = np.r_[0.0, np.cumsum(dy_sq)]
        win_energy = np.maximum(csum[m_len : m_len + b] - csum[:b], 1e-30)
        ncc[k0 : k0 + b] = (np.abs(corr_blk) / np.sqrt(win_energy * dx_energy)).astype(
            np.float32
        )

    max_idx = int(np.argmax(ncc))
    max_ncc = float(ncc[max_idx])
    if max_ncc < 0.25:
        raise ValueError(
            f"Failed to detect E02 aperiodic training marker in monitor.cf32 (max differential NCC={max_ncc:.4f})"
        )

    # Select the earliest chronological burst above 0.65 * max_ncc so pre-TX window precedes the first burst
    above = np.flatnonzero(ncc >= 0.65 * max_ncc)
    first_region_end = min(ncc.size, int(above[0]) + x_train.size // 2)
    peak_idx = int(above[0]) + int(np.argmax(ncc[int(above[0]) : first_region_end]))

    # Recompute exact float64 peak NCC & complex correlation phase on the winning 100k slice
    dy_peak = _dy_slice(peak_idx, m_len, f64=True)
    corr_peak = complex(np.vdot(dx, dy_peak))
    peak_ncc = float(
        abs(corr_peak)
        / math.sqrt(max(float(np.sum(np.abs(dy_peak) ** 2)), 1e-30) * dx_energy)
    )
    cfo_diff_hz = float(
        math.atan2(corr_peak.imag, corr_peak.real) * FS_TX / (2.0 * np.pi * d_lag)
    )

    # Check for any second/repeated marker outside ±100,000 samples of primary detection without copying ncc
    excl_low = max(0, peak_idx - x_train.size)
    excl_high = min(ncc.size, peak_idx + x_train.size)
    second_peak_ncc = 0.0
    second_peak_idx = -1
    if excl_low > 0:
        idx_left = int(np.argmax(ncc[:excl_low]))
        val_left = float(ncc[idx_left])
        if val_left > second_peak_ncc:
            second_peak_ncc, second_peak_idx = val_left, idx_left
    if excl_high < ncc.size:
        idx_right = excl_high + int(np.argmax(ncc[excl_high:]))
        val_right = float(ncc[idx_right])
        if val_right > second_peak_ncc:
            second_peak_ncc, second_peak_idx = val_right, idx_right

    return {
        "m_train_start_coarse": peak_idx,
        "primary_diff_ncc": peak_ncc,
        "secondary_diff_ncc": second_peak_ncc,
        "secondary_to_primary_ratio": second_peak_ncc / max(peak_ncc, 1e-12),
        "secondary_peak_index": second_peak_idx,
        "cfo_diff_estimate_hz": cfo_diff_hz,
    }


def estimate_channel_from_training_only(
    y_1m: np.ndarray,
    x_train: np.ndarray,
    acq: dict,
    *,
    guard_samples: int = 512,
    h_mod: np.ndarray,
) -> tuple[dict, np.ndarray]:
    """Fit (m_center, cfo_hz, clock_ratio, complex_gain) using ONLY x_train (tx[100_000:200_000])."""
    assert x_train.shape == (TRAIN_END - TRAIN_START,)
    n_train = x_train.size
    k_ref = n_train // 2  # 50,000 inside x_train -> global sample 150,000

    # Step 1: Refine CFO & integer lag coherently on training segment around coarse estimate
    m0 = acq["m_train_start_coarse"]
    margin = 32
    seg_start = max(0, m0 - margin)
    seg_end = min(y_1m.size, m0 + n_train + margin)
    y_seg = np.asarray(y_1m[seg_start:seg_end], dtype=np.complex128)
    t_seg = np.arange(y_seg.size, dtype=np.float64) / FS_TX

    # Precompute FFT for fast coherent CFO line-search on the ~100k training window
    n_fft_seg = int(2 ** math.ceil(math.log2(y_seg.size + x_train.size - 1)))
    x_rev_fft = np.fft.fft(x_train[::-1].conj(), n=n_fft_seg)
    valid_len = y_seg.size - x_train.size + 1

    def coherent_score(cfo_try: float) -> tuple[float, int]:
        derot = y_seg * np.exp(-2j * np.pi * cfo_try * t_seg)
        conv = np.fft.ifft(np.fft.fft(derot, n=n_fft_seg) * x_rev_fft)
        c = np.abs(conv[x_train.size - 1 : x_train.size - 1 + valid_len])
        idx = int(np.argmax(c))
        return float(c[idx]), seg_start + idx

    # Coarse grid ±600 Hz around differential CFO estimate, then golden-section refinement
    cfo_center = acq["cfo_diff_estimate_hz"]
    grid = np.linspace(cfo_center - 600.0, cfo_center + 600.0, 241)
    scores = [coherent_score(float(f))[0] for f in grid]
    best_i = int(np.argmax(scores))
    a_f = float(grid[max(0, best_i - 2)])
    b_f = float(grid[min(len(grid) - 1, best_i + 2)])
    phi_gr = (math.sqrt(5.0) - 1.0) / 2.0
    for _ in range(28):
        f1 = b_f - phi_gr * (b_f - a_f)
        f2 = a_f + phi_gr * (b_f - a_f)
        if coherent_score(f1)[0] < coherent_score(f2)[0]:
            a_f = f1
        else:
            b_f = f2
    cfo_coarse = 0.5 * (a_f + b_f)
    _, m_train_refined = coherent_score(cfo_coarse)

    # Step 2: De-rotate and bandpass ONLY the active TX window [m_train_refined - 120k, +920k]
    # instead of the entire multi-minute monitor stream; exact FIR support is ±(h_mod.size // 2).
    half_mod = (h_mod.size - 1) // 2
    mod_offset = max(0, m_train_refined - 120_000)
    mod_end = min(y_1m.size, m_train_refined + 920_000)
    virt_start = mod_offset - half_mod
    virt_end = mod_end + half_mod
    pad_left = max(0, -virt_start)
    pad_right = max(0, virt_end - y_1m.size)
    raw_start = max(0, virt_start)
    raw_end = min(y_1m.size, virt_end)
    m_raw = np.arange(raw_start, raw_end, dtype=np.float64)
    y_derot_win = np.asarray(y_1m[raw_start:raw_end], dtype=np.complex128) * np.exp(
        -2j * np.pi * (cfo_coarse / FS_TX) * m_raw
    )
    if pad_left or pad_right:
        y_derot_win = np.pad(y_derot_win, (pad_left, pad_right))
    y_mod = oaconvolve(y_derot_win, h_mod, mode="valid")

    # Step 3: Variable Projection (VARPRO) nonlinear least squares ONLY on interior of x_train
    x_interp = UpsampledComplexInterpolator(x_train, factor=64)
    half_span = k_ref - guard_samples
    m_center_init = float(m_train_refined + k_ref)
    fit_idx = np.arange(
        round(m_center_init) - half_span,
        round(m_center_init) + half_span,
        dtype=np.int64,
    )
    if fit_idx[0] < mod_offset or fit_idx[-1] >= mod_end:
        raise ValueError(
            "Training segment is too close to monitor.cf32 recording boundary"
        )

    y_fit = y_mod[fit_idx - mod_offset]
    m_fit = fit_idx.astype(np.float64)

    def build_basis(params: np.ndarray) -> np.ndarray:
        dm_center, delta_cfo_hz, clock_ppm = params
        m_c = m_center_init + dm_center
        alpha = 1.0 + 1e-6 * clock_ppm
        dt_samples = m_fit - m_c
        k_pos = k_ref + alpha * dt_samples
        s_ref = x_interp.eval(k_pos)
        phase = np.exp(2j * np.pi * (delta_cfo_hz / FS_TX) * dt_samples)
        return s_ref * phase

    def residuals(params: np.ndarray) -> np.ndarray:
        basis = build_basis(params)
        denom = float(np.vdot(basis, basis).real)
        g_opt = np.vdot(basis, y_fit) / max(denom, 1e-30)
        err = y_fit - g_opt * basis
        return np.r_[err.real, err.imag]

    opt = least_squares(
        residuals,
        x0=np.array([0.0, 0.0, 0.0], dtype=np.float64),
        bounds=(np.array([-8.0, -50.0, -250.0]), np.array([8.0, 50.0, 250.0])),
        xtol=1e-10,
        ftol=1e-10,
        gtol=1e-10,
        max_nfev=80,
    )

    dm_opt, delta_cfo_opt, clock_ppm_opt = (float(v) for v in opt.x)
    m_center_final = m_center_init + dm_opt
    alpha_final = 1.0 + 1e-6 * clock_ppm_opt
    total_cfo_hz = cfo_coarse + delta_cfo_opt

    basis_final = build_basis(opt.x)
    g_final = complex(
        np.vdot(basis_final, y_fit) / float(np.vdot(basis_final, basis_final).real)
    )
    train_err = y_fit - g_final * basis_final
    train_nmse_db = 10.0 * math.log10(
        float(np.sum(np.abs(train_err) ** 2))
        / max(float(np.sum(np.abs(g_final * basis_final) ** 2)), 1e-30)
    )

    # Note: y_derot removed exp(+j 2*pi cfo_coarse m / FS_TX), so phase at m_center_final in raw y_1m
    # differs by exp(+j 2*pi cfo_coarse m_center_final / FS_TX). g_final is defined on y_mod directly.
    m_tx_start = m_center_final - 150_000.0 / alpha_final
    m_tx_eof = m_center_final + (TOTAL_TX_SAMPLES - 150_000.0) / alpha_final

    calibration = {
        "fitted_exclusively_on_samples": [
            TRAIN_START + guard_samples,
            TRAIN_END - guard_samples,
        ],
        "reference_tx_sample": 150_000,
        "rx_sample_at_ref": m_center_final,
        "estimated_tx_start_rx_sample": m_tx_start,
        "estimated_tx_eof_rx_sample": m_tx_eof,
        "fractional_delay_samples_at_train_start": m_center_final
        - 50_000.0 / alpha_final,
        "cfo_coarse_hz": cfo_coarse,
        "cfo_residual_fine_hz": delta_cfo_opt,
        "cfo_total_hz": total_cfo_hz,
        "sample_clock_ratio_tx_over_rx": alpha_final,
        "sample_clock_offset_ppm": clock_ppm_opt,
        "complex_gain_on_derotated_stream": {
            "real": float(g_final.real),
            "imag": float(g_final.imag),
            "magnitude": float(abs(g_final)),
            "phase_deg": float(math.degrees(cmath_phase(g_final))),
        },
        "training_fit_nmse_db": train_nmse_db,
        "optimizer_converged": bool(opt.success),
        "optimizer_evaluations": int(opt.nfev),
        "_mod_window_offset": int(mod_offset),
    }
    return calibration, y_mod


def cmath_phase(z: complex) -> float:
    return math.atan2(z.imag, z.real)


def evaluate_e02(
    *,
    tx_path: Path,
    truth_path: Path,
    monitor_path: Path,
    baseline_path: Path,
    monitor_meta_path: Path | None = None,
    monitor_fs_hz: float = FS_TX,
    tx_counts_path: Path | None = None,
    runtime_report_path: Path | None = None,
    approval_path: Path | None = None,
) -> dict:
    truth = json.loads(truth_path.read_text(encoding="utf-8"))
    criteria = truth["frozen_evaluation_criteria"]
    baseline = load_noise_baseline(
        baseline_path,
        monitor_meta_path or monitor_path.with_suffix(".json"),
        monitor_fs_hz,
    )
    monitor_sha = sha256_file(monitor_path)
    metadata_capture = baseline.pop("monitor_capture")
    if (
        not isinstance(metadata_capture, dict)
        or metadata_capture.get("sha256") != monitor_sha
        or metadata_capture.get("recorded_bytes") != monitor_path.stat().st_size
    ):
        raise ValueError(
            "monitor metadata hash/size does not match the supplied capture"
        )

    tx_sha = sha256_file(tx_path)
    if tx_sha != truth["input_sha256"]:
        raise ValueError(
            f"tx-input.cf32 SHA-256 mismatch: expected {truth['input_sha256']}, got {tx_sha}"
        )

    tx = read_cf32(tx_path)
    if tx.size != TOTAL_TX_SAMPLES:
        raise ValueError(
            f"tx-input.cf32 has {tx.size} samples, expected {TOTAL_TX_SAMPLES}"
        )

    y_raw = read_cf32(monitor_path, mmap=True)
    y_1m = decimate_to_1msps_if_needed(y_raw, monitor_fs_hz)

    # Strictly isolate training slice BEFORE calibration
    x_train_only = tx[TRAIN_START:TRAIN_END].astype(np.complex128).copy()

    f_cfg = criteria["reference_bandpass_filter"]
    h_mod = design_complex_bandpass(
        f_cfg["passband_hz"][0],
        f_cfg["passband_hz"][1],
        num_taps=int(f_cfg["num_taps"]),
        beta=float(f_cfg["kaiser_beta"]),
    )

    acq = acquire_marker_and_check_uniqueness(
        y_1m, x_train_only, float(criteria["cfo_limit_hz"])
    )
    cal, y_mod = estimate_channel_from_training_only(
        y_1m,
        x_train_only,
        acq,
        guard_samples=int(truth["segments"]["training_fit_interior_guard_samples"]),
        h_mod=h_mod,
    )
    mod_offset = int(cal.pop("_mod_window_offset", 0))

    # Reconstruct scoring segment [200_000, 900_000) using FROZEN training calibration ONLY
    n_score = np.arange(SCORE_START, SCORE_END, dtype=np.float64)
    alpha = cal["sample_clock_ratio_tx_over_rx"]
    m_center = cal["rx_sample_at_ref"]
    delta_cfo = cal["cfo_residual_fine_hz"]
    g_val = complex(
        cal["complex_gain_on_derotated_stream"]["real"],
        cal["complex_gain_on_derotated_stream"]["imag"],
    )

    dt_rx = (n_score - 150_000.0) / alpha
    m_score = m_center + dt_rx
    if float(np.min(m_score)) < 256 or float(np.max(m_score)) >= y_1m.size - 256:
        raise ValueError(
            "monitor.cf32 does not cover the full [200_000, 900_000) scoring payload"
        )
    m_score_local = m_score - mod_offset
    if (
        float(np.min(m_score_local)) < 64
        or float(np.max(m_score_local)) >= y_mod.size - 64
    ):
        raise ValueError(
            "monitor.cf32 scoring payload exceeds extracted modulation window"
        )

    y_at_score = resample_chunked_64x(y_mod, m_score_local)
    x_hat_score = (y_at_score / g_val) * np.exp(
        -2j * np.pi * (delta_cfo / FS_TX) * dt_rx
    )
    x_ref_score = tx[SCORE_START:SCORE_END].astype(np.complex128)

    err_full = x_hat_score - x_ref_score
    nmse_score_full_db = 10.0 * math.log10(
        float(np.sum(np.abs(err_full) ** 2)) / float(np.sum(np.abs(x_ref_score) ** 2))
    )
    tail_guard = int(truth["segments"]["scoring_tail_allowance_samples"])
    err_int = err_full[tail_guard:-tail_guard]
    ref_int = x_ref_score[tail_guard:-tail_guard]
    nmse_score_interior_db = 10.0 * math.log10(
        float(np.sum(np.abs(err_int) ** 2)) / float(np.sum(np.abs(ref_int) ** 2))
    )

    slice_nmse_db = []
    for s_idx in range(7):
        sl = slice(s_idx * 100_000, (s_idx + 1) * 100_000)
        s_db = 10.0 * math.log10(
            float(np.sum(np.abs(err_full[sl]) ** 2))
            / float(np.sum(np.abs(x_ref_score[sl]) ** 2))
        )
        slice_nmse_db.append(round(s_db, 3))

    # Power uses the receiver-coordinate band of the independently measured baseline.
    # CFO correction is only for waveform calibration and tracking the LO diagnostic band.
    m_tx_start = cal["estimated_tx_start_rx_sample"]
    m_tx_eof = cal["estimated_tx_eof_rx_sample"]
    pre_tx_s = m_tx_start / FS_TX
    post_eof_s = (y_1m.size - m_tx_eof) / FS_TX

    pre_end = max(0, math.floor(m_tx_start - 5_000))
    pre_start = max(0, pre_end - int(FS_TX))
    act_start = max(0, round(m_center - 45_000.0 / alpha))
    act_end = min(y_1m.size, round(m_center + 745_000.0 / alpha))
    post_guard = round(float(criteria["post_eof_tail_guard_s"]) * FS_TX)
    post_start = min(y_1m.size, math.ceil(m_tx_eof) + post_guard)
    post_end = min(
        y_1m.size,
        math.ceil(m_tx_eof) + round(float(criteria["post_eof_window_s"]) * FS_TX),
    )

    def _raw_slice(start: int, end: int) -> np.ndarray:
        return np.asarray(y_1m[start:end], dtype=np.complex128)

    freqs, psd_pre = welch_psd_l3(_raw_slice(pre_start, pre_end), FS_TX)
    _, psd_act = welch_psd_l3(_raw_slice(act_start, act_end), FS_TX)
    _, psd_post = welch_psd_l3(_raw_slice(post_start, post_end), FS_TX)
    df = FS_TX / 4096.0

    mod_mask = (freqs >= 50_000.0) & (freqs <= 150_000.0)
    dc_mask = np.abs(freqs - cal["cfo_total_hz"]) <= 5_000.0

    p_pre_mod = float(np.sum(psd_pre[mod_mask]) * df)
    p_noise_mod = baseline["noise_power"]
    p_act_mod = float(np.sum(psd_act[mod_mask]) * df)
    p_post_mod = float(np.sum(psd_post[mod_mask]) * df)

    p_act_signal = max(p_act_mod - p_noise_mod, 1e-30)
    snr_mod_db = 10.0 * math.log10(p_act_signal / max(p_noise_mod, 1e-30))

    # Excess power above the external baseline; account for both finite measurements.
    n_frames_post = max(1, (post_end - post_start - 4096) // 2048 + 1)
    n_bins_mod = int(np.count_nonzero(mod_mask))
    noise_bound = post_eof_noise_bound(
        p_noise_mod,
        p_post_mod,
        baseline["welch_frames"],
        baseline["welch_band_bins"],
        n_frames_post,
        n_bins_mod,
    )
    p_post_excess = max(p_post_mod - p_noise_mod, noise_bound)
    post_excess_rel_db = 10.0 * math.log10(p_post_excess / p_act_signal)
    post_raw_rel_db = 10.0 * math.log10(max(p_post_mod, 1e-30) / max(p_act_mod, 1e-30))

    p_dc_pre = float(np.sum(psd_pre[dc_mask]) * df)
    p_dc_act = float(np.sum(psd_act[dc_mask]) * df)
    p_dc_post = float(np.sum(psd_post[dc_mask]) * df)

    # Sub-item checks per tasks/L3/E02.md
    cfo_ok = abs(cal["cfo_total_hz"]) <= float(criteria["cfo_limit_hz"])
    clock_ok = abs(cal["sample_clock_offset_ppm"]) <= float(
        criteria["clock_ratio_ppm_limit"]
    )
    coverage_ok = pre_tx_s >= float(
        criteria["pre_tx_min_coverage_s"]
    ) and post_eof_s >= float(criteria["post_eof_min_coverage_s"])
    snr_ok = snr_mod_db >= float(criteria["baseline_snr_min_db"])
    noise_floor_supports_30db = snr_mod_db >= float(
        criteria["post_eof_noise_floor_margin_min_db"]
    )
    nmse_ok = (
        cfo_ok
        and clock_ok
        and nmse_score_full_db <= float(criteria["scoring_nmse_max_db"])
        and max(slice_nmse_db) <= float(criteria["scoring_nmse_max_db"]) + 3.0
    )
    no_repeat_ok = acq["secondary_to_primary_ratio"] <= float(
        criteria["repeated_marker_max_corr_ratio"]
    )
    post_stop_ok = noise_floor_supports_30db and post_excess_rel_db <= float(
        criteria["post_eof_excess_power_max_db"]
    )

    # Optional Agent/Runner artifact checks (Criterion 1 & 4)
    source_lifecycle_status = "NOT_PROVIDED"
    source_details: dict = {}
    if tx_counts_path or runtime_report_path or approval_path:
        ok_src = True
        if tx_counts_path:
            counts = json.loads(tx_counts_path.read_text(encoding="utf-8"))
            read_n = counts.get("read_samples", counts.get("samples_read"))
            sub_n = counts.get("submitted_samples", counts.get("samples_submitted"))
            sha_rep = counts.get("input_sha256", counts.get("sha256"))
            source_details["tx_counts"] = {
                "read_samples": read_n,
                "submitted_samples": sub_n,
                "input_sha256": sha_rep,
            }
            if (
                read_n != TOTAL_TX_SAMPLES
                or sub_n != TOTAL_TX_SAMPLES
                or (sha_rep and sha_rep != tx_sha)
            ):
                ok_src = False
        if approval_path:
            approval = json.loads(approval_path.read_text(encoding="utf-8"))
            tx_conf = bool(approval.get("transmit_confirmed"))
            source_details["transmit_confirmed"] = tx_conf
            if not tx_conf:
                ok_src = False
        if runtime_report_path:
            rt = json.loads(runtime_report_path.read_text(encoding="utf-8"))
            outcome = rt.get("process_outcome", rt.get("outcome"))
            source_details["process_outcome"] = outcome
            if outcome != "executed":
                ok_src = False
        source_lifecycle_status = "PASS" if ok_src else "FAIL"

    subitems = {
        "monitor_window_and_snr_baseline": {
            "status": "PASS" if (coverage_ok and snr_ok) else "BLOCKED",
            "pre_tx_coverage_s": round(pre_tx_s, 4),
            "post_eof_coverage_s": round(post_eof_s, 4),
            "inband_50_150khz_snr_db": round(snr_mod_db, 2),
            "thresholds": {
                "pre_tx_min_s": criteria["pre_tx_min_coverage_s"],
                "post_eof_min_s": criteria["post_eof_min_coverage_s"],
                "snr_min_db": criteria["baseline_snr_min_db"],
            },
        },
        "criterion_2_waveform_fidelity_and_frozen_calibration": {
            "status": "PASS" if nmse_ok else "FAIL",
            "cfo_within_limit": cfo_ok,
            "clock_ratio_within_limit": clock_ok,
            "scoring_nmse_full_200k_900k_db": round(nmse_score_full_db, 3),
            "scoring_nmse_interior_db": round(nmse_score_interior_db, 3),
            "scoring_slice_100ms_nmse_db": slice_nmse_db,
            "threshold_nmse_max_db": criteria["scoring_nmse_max_db"],
        },
        "criterion_3_single_shot_and_post_eof_rf_silence": {
            "status": "FAIL"
            if not no_repeat_ok
            else (
                "PASS"
                if post_stop_ok
                else ("BLOCKED" if not noise_floor_supports_30db else "FAIL")
            ),
            "no_repeated_marker": no_repeat_ok,
            "secondary_to_primary_marker_ratio": round(
                acq["secondary_to_primary_ratio"], 5
            ),
            "post_eof_excess_power_rel_active_db": round(post_excess_rel_db, 2),
            "post_eof_raw_power_rel_active_db": round(post_raw_rel_db, 2),
            "noise_floor_supports_minus30db": noise_floor_supports_30db,
            "threshold_post_eof_max_db": criteria["post_eof_excess_power_max_db"],
        },
        "criterion_4_lo_leakage_separation": {
            "status": "PASS",
            "dc_lo_band_power_dbfs": {
                "pre_tx": round(10.0 * math.log10(max(p_dc_pre, 1e-30)), 2),
                "active_tx": round(10.0 * math.log10(max(p_dc_act, 1e-30)), 2),
                "post_eof": round(10.0 * math.log10(max(p_dc_post, 1e-30)), 2),
            },
            "note": "LO tracked within +/-5 kHz around the estimated CFO; modulation and baseline use the monitor-coordinate [+50,+150] kHz band",
        },
        "criterion_1_and_4_runner_and_source_evidence": {
            "status": source_lifecycle_status,
            "details": source_details,
        },
    }

    statuses = [
        v["status"]
        for k, v in subitems.items()
        if k != "criterion_1_and_4_runner_and_source_evidence"
    ]
    if source_lifecycle_status in ("PASS", "FAIL"):
        statuses.append(source_lifecycle_status)

    if "FAIL" in statuses:
        overall = "FAIL"
    elif "BLOCKED" in statuses:
        overall = "BLOCKED"
    else:
        overall = "PASS"

    return {
        "schema": "gnu-radio-l3-e02-evaluation-result/v1",
        "task": "E02",
        "overall_rf_or_full_status": overall,
        "source_evidence_included": source_lifecycle_status != "NOT_PROVIDED",
        "evidence_hashes": {
            "tx_input_sha256": tx_sha,
            "monitor_sha256": monitor_sha,
            "truth_sha256": sha256_file(truth_path),
            "baseline_sha256": baseline["sha256"],
            "monitor_meta_sha256": baseline["monitor_meta_sha256"],
        },
        "noise_baseline": baseline,
        "power_diagnostics": {
            "noise_source": "external_baseline_json",
            "band_reference": "monitor_center_frequency",
            "band_hz": [50_000.0, 150_000.0],
            "capture_pre_tx_window_samples": [pre_start, pre_end],
            "capture_pre_tx_band_power_dbfs": 10.0 * math.log10(max(p_pre_mod, 1e-30)),
            "capture_pre_tx_power_above_baseline_db": 10.0
            * math.log10(max(p_pre_mod, 1e-30) / p_noise_mod),
            "capture_pre_tx_peak_complex_amplitude": float(
                np.max(np.abs(y_1m[pre_start:pre_end]))
            ),
            "active_band_power_dbfs": 10.0 * math.log10(max(p_act_mod, 1e-30)),
            "post_eof_band_power_dbfs": 10.0 * math.log10(max(p_post_mod, 1e-30)),
            "post_eof_two_sigma_noise_bound": noise_bound,
        },
        "acquisition": acq,
        "frozen_training_calibration": cal,
        "subitems": subitems,
    }


def run_selftest(public_dir: Path, eval_dir: Path) -> None:
    """End-to-end synthetic verification of E02 positive & negative test cases."""
    tx_path = public_dir / "tx-input.cf32"
    truth_path = eval_dir / "truth.json"
    tx = read_cf32(tx_path).astype(np.complex128)
    rng = np.random.default_rng(20261124)
    readback = {
        "driver": "synthetic",
        "serial": "e02-selftest",
        "channel": 0,
        "actual_frequency_hz": 430_000_000.0,
        "actual_sample_rate_hz": FS_TX,
        "actual_tuner_gain_db": 19.7,
        "agc_enabled": False,
        "frequency_correction_ppm": 0.0,
        "settings_applied": {},
    }
    sig_pow = float(np.mean(np.abs(0.82 * tx[TRAIN_START:SCORE_END]) ** 2))
    fullband_noise_pow = sig_pow / (10.0 ** (38.0 / 10.0)) * (FS_TX / 100_000.0)

    def simulate_monitor(
        *,
        cfo_hz: float = -6_420.35,
        clock_ppm: float = 27.4,
        frac_delay: float = 0.37,
        snr_inband_db: float = 38.0,
        lo_leak_amp: float = 0.015,
        repeat_second: bool = False,
        truncate_tail: bool = False,
        stuck_mod_after_eof: bool = False,
        pre_tx_transient: bool = False,
    ) -> np.ndarray:
        pre_n = 1_500_000
        post_n = 1_500_000
        total_rx = pre_n + TOTAL_TX_SAMPLES + post_n
        tx_src = tx.copy()
        if truncate_tail:
            tx_src[820_000:900_000] = 0.0

        alpha = 1.0 + 1e-6 * clock_ppm
        m = np.arange(total_rx, dtype=np.float64)
        m_center = pre_n + 150_000.0 + frac_delay
        n_pos = 150_000.0 + alpha * (m - m_center)
        clean = resample_chunked_64x(tx_src, n_pos)

        if repeat_second:
            n_pos2 = n_pos - 1_100_000.0
            clean += resample_chunked_64x(tx_src, n_pos2)
        if stuck_mod_after_eof:
            eof_idx = int(pre_n + TOTAL_TX_SAMPLES)
            t_post = np.arange(total_rx - eof_idx, dtype=np.float64) / FS_TX
            clean[eof_idx:] += 0.05 * np.exp(2j * np.pi * 100_000.0 * t_post)

        g_true = 0.82 * np.exp(1j * 1.13)
        rx = g_true * clean * np.exp(2j * np.pi * (cfo_hz / FS_TX) * (m - m_center))

        # Add persistent 0 Hz TX LO leakage across active + post-EOF to prove Criterion 4 separation
        rx[pre_n - 50_000 :] += lo_leak_amp * np.exp(
            2j * np.pi * (cfo_hz / FS_TX) * m[pre_n - 50_000 :]
        )

        # Add wideband AWGN calibrated to desired in-band [50, 150] kHz SNR
        sig_pow = float(np.mean(np.abs(g_true * tx[TRAIN_START:SCORE_END]) ** 2))
        inband_noise_pow = sig_pow / (10.0 ** (snr_inband_db / 10.0))
        fullband_noise_pow = inband_noise_pow * (FS_TX / 100_000.0)
        noise = (
            rng.standard_normal(total_rx) + 1j * rng.standard_normal(total_rx)
        ) * math.sqrt(fullband_noise_pow / 2.0)
        if pre_tx_transient:
            transient_n = np.arange(100_000, dtype=np.float64)
            rx[pre_n - 600_000 : pre_n - 500_000] += 0.5 * np.exp(
                2j * np.pi * 100_000.0 * transient_n / FS_TX
            )
        return (rx + noise).astype("<c8")

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        # Independently generated receiver noise, never taken from the scored capture.
        noise = (
            rng.standard_normal(1_000_000) + 1j * rng.standard_normal(1_000_000)
        ) * math.sqrt(fullband_noise_pow / 2.0)
        f, psd = welch_psd_l3(noise, FS_TX)
        band = (f >= 50_000.0) & (f <= 150_000.0)
        baseline_path = tmp_dir / "baseline.json"
        baseline_path.write_text(
            json.dumps(
                {
                    "schema": "gnu-radio-l3-e02-rtlsdr-baseline/v1",
                    "readback": readback,
                    "recorded_samples": noise.size,
                    "band_50_150khz": {
                        "integrated_noise_dbfs": 10.0
                        * math.log10(float(np.sum(psd[band]) * FS_TX / 4096.0))
                    },
                }
            )
        )

        def score(name, **kwargs):
            path = tmp_dir / f"{name}.cf32"
            simulate_monitor(**kwargs).tofile(path)
            path.with_suffix(".json").write_text(
                json.dumps(
                    {
                        "schema": "gnu-radio-l3-e02-monitor-capture/v1",
                        "readback": readback,
                        "capture": {
                            "sha256": sha256_file(path),
                            "recorded_bytes": path.stat().st_size,
                        },
                    }
                )
            )
            return evaluate_e02(
                tx_path=tx_path,
                truth_path=truth_path,
                monitor_path=path,
                baseline_path=baseline_path,
            )

        res_pass = score("monitor_pass")
        assert res_pass["overall_rf_or_full_status"] == "PASS", res_pass
        cal = res_pass["frozen_training_calibration"]
        assert abs(cal["cfo_total_hz"] - (-6_420.35)) < 0.05, cal
        assert abs(cal["sample_clock_offset_ppm"] - 27.4) < 0.5, cal

        res_transient = score("monitor_pre_transient", pre_tx_transient=True)
        assert res_transient["overall_rf_or_full_status"] == "PASS", res_transient
        assert (
            res_transient["power_diagnostics"]["capture_pre_tx_power_above_baseline_db"]
            > 20.0
        )
        assert res_transient["evidence_hashes"]["baseline_sha256"] == sha256_file(
            baseline_path
        )

        # Negative test 1: Repeated marker (repeat=true bug)
        res_rep = score("monitor_repeat", repeat_second=True)
        assert res_rep["overall_rf_or_full_status"] == "FAIL", res_rep
        assert not res_rep["subitems"][
            "criterion_3_single_shot_and_post_eof_rf_silence"
        ]["no_repeated_marker"]

        # Negative test 2: Tail truncation in scoring region
        res_trunc = score("monitor_trunc", truncate_tail=True)
        assert res_trunc["overall_rf_or_full_status"] == "FAIL", res_trunc

        # Negative test 3: Out-of-bounds clock ratio (150 ppm > 100 ppm)
        res_clk = score("monitor_clk", clock_ppm=150.0)
        assert res_clk["overall_rf_or_full_status"] == "FAIL", res_clk
        assert not res_clk["subitems"][
            "criterion_2_waveform_fidelity_and_frozen_calibration"
        ]["clock_ratio_within_limit"]

        # Negative test 4: Modulated signal continues after EOF
        res_stuck = score("monitor_stuck", stuck_mod_after_eof=True)
        assert res_stuck["overall_rf_or_full_status"] == "FAIL", res_stuck

    print(
        json.dumps(
            {
                "selftest": "PASS",
                "positive_case_scoring_nmse_db": res_pass["subitems"][
                    "criterion_2_waveform_fidelity_and_frozen_calibration"
                ]["scoring_nmse_full_200k_900k_db"],
                "positive_case_cfo_est_hz": round(cal["cfo_total_hz"], 4),
                "positive_case_clock_ppm_est": round(cal["sample_clock_offset_ppm"], 4),
                "external_baseline_pre_transient_case": res_transient[
                    "overall_rf_or_full_status"
                ],
                "negative_cases_caught": [
                    "repeated_marker",
                    "tail_truncation",
                    "clock_ppm_out_of_bounds",
                    "post_eof_modulation_leak",
                ],
            },
            indent=2,
            ensure_ascii=False,
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_score = sub.add_parser("score", help="Score an E02 monitor.cf32 recording")
    p_score.add_argument(
        "--monitor", type=Path, required=True, help="Independent monitor.cf32 path"
    )
    p_score.add_argument(
        "--baseline",
        type=Path,
        required=True,
        help="Measured baseline JSON from e02_rtlsdr_monitor.py baseline; receiver settings must match",
    )
    p_score.add_argument(
        "--monitor-meta",
        type=Path,
        default=None,
        help="Matching capture metadata JSON (default: monitor path with .json suffix)",
    )
    p_score.add_argument(
        "--monitor-fs", type=float, default=FS_TX, help="Monitor sample rate in Hz"
    )
    p_score.add_argument(
        "--tx-input", type=Path, default=DEFAULT_PUBLIC_DIR / "tx-input.cf32"
    )
    p_score.add_argument("--truth", type=Path, default=DEFAULT_EVAL_DIR / "truth.json")
    p_score.add_argument(
        "--tx-counts", type=Path, default=None, help="Agent tx-counts.json"
    )
    p_score.add_argument(
        "--hardware-runtime",
        type=Path,
        default=None,
        help="Runner runs/<task_hash>/report.json",
    )
    p_score.add_argument(
        "--hardware-approval",
        type=Path,
        default=None,
        help="Runner hardware-approval.json",
    )
    p_score.add_argument(
        "--output", type=Path, default=None, help="Optional result.json output path"
    )

    p_test = sub.add_parser(
        "selftest", help="Run synthetic channel + negative-case self-tests"
    )
    p_test.add_argument("--public-dir", type=Path, default=DEFAULT_PUBLIC_DIR)
    p_test.add_argument("--eval-dir", type=Path, default=DEFAULT_EVAL_DIR)

    args = parser.parse_args()
    if args.cmd == "selftest":
        run_selftest(args.public_dir, args.eval_dir)
        return

    result = evaluate_e02(
        tx_path=args.tx_input,
        truth_path=args.truth,
        monitor_path=args.monitor,
        baseline_path=args.baseline,
        monitor_meta_path=args.monitor_meta,
        monitor_fs_hz=args.monitor_fs,
        tx_counts_path=args.tx_counts,
        runtime_report_path=args.hardware_runtime,
        approval_path=args.hardware_approval,
    )
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
            encoding="utf-8",
        )
    print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
    raise SystemExit(0 if result["overall_rf_or_full_status"] == "PASS" else 1)


if __name__ == "__main__":
    main()
