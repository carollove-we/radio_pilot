#!/usr/bin/env python3
"""Generate and verify frozen E02 TX input data, public manifest, and evaluator truth.

Follows tasks/L3/E02.md and tasks/L3/acceptance.md:
- File: tx-input.cf32, little-endian complex64 (<c8), 1,000,000 samples @ 1 MS/s (8,000,000 bytes)
- [0, 100_000): exact zero samples (100,000 samples, 0.10 s)
- [100_000, 200_000): public aperiodic wideband training (100,000 samples, 0.10 s)
- [200_000, 900_000): waveform scoring payload (700,000 samples, 0.70 s)
- [900_000, 1_000_000): exact zero samples (100,000 samples, 0.10 s)
- Peak complex magnitude <= 0.5 (target discrete peak <= 0.45, 8x continuous peak <= 0.48)
- Non-zero signal occupied baseband range strictly within [+50, +150] kHz
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path

import numpy as np
from scipy.signal import firwin, fftconvolve


ROOT = Path(__file__).resolve().parents[3]
DEFAULT_PUBLIC_DIR = ROOT / "tasks" / "L3" / "data" / "E02"
DEFAULT_EVAL_DIR = ROOT / "tasks" / "L3" / "evaluator" / "E02"

FS_HZ = 1_000_000
TOTAL_SAMPLES = 1_000_000
TRAIN_START = 100_000
TRAIN_END = 200_000
SCORE_START = 200_000
SCORE_END = 900_000

CENTER_OFFSET_HZ = 100_000.0
BAND_LOW_HZ = 50_000.0
BAND_HIGH_HZ = 150_000.0
TX_RF_CENTER_HZ = 430_000_000

SPS = 16  # 62.5 ksym/s at 1 MS/s
RRC_BETA = 0.35
RRC_SPAN_SYMBOLS = 24
TARGET_PEAK = 0.445
PEAK_LIMIT = 0.50


def sha256_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_json(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def shake_bits(domain: bytes, num_bits: int) -> np.ndarray:
    num_bytes = (num_bits + 7) // 8
    raw = hashlib.shake_256(domain).digest(num_bytes)
    bits = np.unpackbits(np.frombuffer(raw, dtype=np.uint8), bitorder="big")
    return bits[:num_bits]


def qpsk_gray_symbols(bits: np.ndarray) -> np.ndarray:
    pairs = bits.reshape(-1, 2)
    # Follows tasks/L3/acceptance.md Gray QPSK mapping:
    # 00 -> (+1+1j)/sqrt(2), 01 -> (-1+1j)/sqrt(2), 11 -> (-1-1j)/sqrt(2), 10 -> (+1-1j)/sqrt(2)
    b0 = pairs[:, 0].astype(np.int8)
    b1 = pairs[:, 1].astype(np.int8)
    real = np.where(b0 == b1, 1.0, -1.0)
    imag = np.where(b0 == 0, 1.0, -1.0)
    return ((real + 1j * imag) / math.sqrt(2.0)).astype(np.complex128)


def qam16_gray_symbols(bits: np.ndarray) -> np.ndarray:
    quads = bits.reshape(-1, 4)

    def pam4(msb: np.ndarray, lsb: np.ndarray) -> np.ndarray:
        # 00 -> +3, 01 -> +1, 11 -> -1, 10 -> -3
        mag = np.where(lsb == 0, 3.0, 1.0)
        sign = np.where(msb == 0, 1.0, -1.0)
        return sign * mag

    re = pam4(quads[:, 0], quads[:, 1])
    im = pam4(quads[:, 2], quads[:, 3])
    # Average symbol energy of 16-QAM with {±1, ±3} is 10.0
    return ((re + 1j * im) / math.sqrt(10.0)).astype(np.complex128)


def rrc_taps(sps: int, beta: float, span_symbols: int) -> np.ndarray:
    n = np.arange(-span_symbols * sps // 2, span_symbols * sps // 2 + 1, dtype=np.float64)
    t = n / float(sps)
    h = np.zeros_like(t)
    for idx, ti in enumerate(t):
        if abs(ti) < 1e-12:
            h[idx] = 1.0 + beta * (4.0 / math.pi - 1.0)
        elif beta > 0 and abs(abs(ti) - 1.0 / (4.0 * beta)) < 1e-12:
            h[idx] = (beta / math.sqrt(2.0)) * (
                (1.0 + 2.0 / math.pi) * math.sin(math.pi / (4.0 * beta))
                + (1.0 - 2.0 / math.pi) * math.cos(math.pi / (4.0 * beta))
            )
        else:
            num = math.sin(math.pi * ti * (1.0 - beta)) + 4.0 * beta * ti * math.cos(
                math.pi * ti * (1.0 + beta)
            )
            den = math.pi * ti * (1.0 - (4.0 * beta * ti) ** 2)
            h[idx] = num / den
    h /= math.sqrt(float(np.sum(h**2)))
    return h


def cosine_edge_taper(length: int, edge_samples: int) -> np.ndarray:
    w = np.ones(length, dtype=np.float64)
    ramp = 0.5 * (1.0 - np.cos(np.pi * np.arange(edge_samples, dtype=np.float64) / edge_samples))
    w[:edge_samples] = ramp
    w[-edge_samples:] = ramp[::-1]
    return w


def lowpass_strict_bandlimit(baseband: np.ndarray, cutoff_hz: float = 45_500.0) -> np.ndarray:
    """Apply symmetric zero-phase Kaiser lowpass so shifted signal stays strictly in [50, 150] kHz."""
    taps = firwin(513, cutoff=cutoff_hz, window=("kaiser", 9.0), fs=FS_HZ)
    filtered = fftconvolve(baseband, taps, mode="same")
    return filtered * cosine_edge_taper(filtered.size, 256)


def synthesize_training_segment() -> np.ndarray:
    """Synthesize [100_000, 200_000): self-contained aperiodic wideband training in [+50, +150] kHz."""
    n_samples = TRAIN_END - TRAIN_START  # 100,000
    total_syms = n_samples // SPS  # 6,250
    guard_syms = 24  # 384 samples each side
    active_syms = total_syms - 2 * guard_syms  # 6,202

    # 1) Main wideband aperiodic QPSK component (62.5 ksym/s, RRC beta=0.35 -> [-42.2, +42.2] kHz)
    qpsk_bits = shake_bits(b"GNU_Agent-L3-E02-train-qpsk-v2", active_syms * 2)
    syms = np.zeros(total_syms, dtype=np.complex128)
    syms[guard_syms : guard_syms + active_syms] = qpsk_gray_symbols(qpsk_bits)

    up = np.zeros(n_samples, dtype=np.complex128)
    up[SPS // 2 :: SPS] = syms * math.sqrt(SPS)
    h_rrc = rrc_taps(SPS, RRC_BETA, RRC_SPAN_SYMBOLS)
    wb_qpsk = fftconvolve(up, h_rrc, mode="same")

    # 2) Band-edge aperiodic BPSK pilots at ±37.5 kHz (becomes +62.5 kHz and +137.5 kHz)
    # Boosts RMS bandwidth to sharpen 0.1s sample-clock-ratio estimation CRLB.
    edge_sps = 160  # 6.25 ksym/s, RRC span -> ±4.2 kHz around ±37.5 kHz (within ±41.7 kHz)
    edge_total = n_samples // edge_sps  # 625
    edge_guard = 4
    edge_active = edge_total - 2 * edge_guard
    edge_bits = shake_bits(b"GNU_Agent-L3-E02-train-edge-v2", edge_active * 2)
    edge_b_low = np.where(edge_bits[:edge_active] == 0, 1.0, -1.0)
    edge_b_high = np.where(edge_bits[edge_active:] == 0, 1.0, -1.0)

    h_edge = rrc_taps(edge_sps, 0.35, 6)
    up_low = np.zeros(n_samples, dtype=np.complex128)
    up_high = np.zeros(n_samples, dtype=np.complex128)
    s_low = np.zeros(edge_total, dtype=np.complex128)
    s_high = np.zeros(edge_total, dtype=np.complex128)
    s_low[edge_guard : edge_guard + edge_active] = edge_b_low
    s_high[edge_guard : edge_guard + edge_active] = edge_b_high
    up_low[edge_sps // 2 :: edge_sps] = s_low * math.sqrt(edge_sps)
    up_high[edge_sps // 2 :: edge_sps] = s_high * math.sqrt(edge_sps)

    t = np.arange(n_samples, dtype=np.float64) / FS_HZ
    edge_low = fftconvolve(up_low, h_edge, mode="same") * np.exp(-2j * np.pi * 37_500.0 * t)
    edge_high = fftconvolve(up_high, h_edge, mode="same") * np.exp(+2j * np.pi * 37_500.0 * t)

    combined = math.sqrt(0.76) * wb_qpsk + math.sqrt(0.12) * edge_low + math.sqrt(0.12) * edge_high
    combined = lowpass_strict_bandlimit(combined, cutoff_hz=45_500.0)

    # Shift to +100 kHz using global sample index n in [100_000, 200_000)
    n_global = np.arange(TRAIN_START, TRAIN_END, dtype=np.float64)
    shifted = combined * np.exp(2j * np.pi * CENTER_OFFSET_HZ * n_global / FS_HZ)
    return shifted


def synthesize_scoring_segment() -> np.ndarray:
    """Synthesize [200_000, 900_000): 700,000 samples of aperiodic QPSK + 16QAM scoring waveform."""
    n_samples = SCORE_END - SCORE_START  # 700,000
    total_syms = n_samples // SPS  # 43,750
    guard_syms = 24  # 384 samples each side
    active_syms = total_syms - 2 * guard_syms  # 43,702

    # Alternate 500-symbol blocks of QPSK and 16-QAM so scoring tests both phase and amplitude linearity
    syms_active = np.zeros(active_syms, dtype=np.complex128)
    qpsk_stream = shake_bits(b"GNU_Agent-L3-E02-score-qpsk-v2", active_syms * 2)
    qam_stream = shake_bits(b"GNU_Agent-L3-E02-score-16qam-v2", active_syms * 4)
    qpsk_all = qpsk_gray_symbols(qpsk_stream)
    qam_all = qam16_gray_symbols(qam_stream)

    block_len = 500
    for start in range(0, active_syms, block_len):
        end = min(start + block_len, active_syms)
        if (start // block_len) % 2 == 0:
            syms_active[start:end] = qpsk_all[start:end]
        else:
            syms_active[start:end] = qam_all[start:end]

    syms = np.zeros(total_syms, dtype=np.complex128)
    syms[guard_syms : guard_syms + active_syms] = syms_active

    up = np.zeros(n_samples, dtype=np.complex128)
    up[SPS // 2 :: SPS] = syms * math.sqrt(SPS)
    h_rrc = rrc_taps(SPS, RRC_BETA, RRC_SPAN_SYMBOLS)
    baseband = fftconvolve(up, h_rrc, mode="same")
    baseband = lowpass_strict_bandlimit(baseband, cutoff_hz=45_500.0)

    n_global = np.arange(SCORE_START, SCORE_END, dtype=np.float64)
    shifted = baseband * np.exp(2j * np.pi * CENTER_OFFSET_HZ * n_global / FS_HZ)
    return shifted


def bandlimited_crest_control(
    segment: np.ndarray, n_start: int, target_rms: float, max_peak: float
) -> np.ndarray:
    """Normalize segment to target_rms while strictly preserving [+50, +150] kHz bandlimit & peak."""
    n_global = np.arange(n_start, n_start + segment.size, dtype=np.float64)
    carrier = np.exp(2j * np.pi * CENTER_OFFSET_HZ * n_global / FS_HZ)
    bb = segment * np.conj(carrier)
    rms = math.sqrt(float(np.mean(np.abs(bb) ** 2)))
    bb = bb * (target_rms / rms)

    # Iterative soft-clip + strict zero-phase lowpass so continuous & discrete peaks stay <= max_peak
    # without introducing any out-of-band regrowth outside [+50, +150] kHz.
    clip_thresh = max_peak * 0.94
    for _ in range(4):
        mag = np.abs(bb)
        over = mag > clip_thresh
        if not np.any(over):
            break
        bb[over] *= clip_thresh / mag[over]
        bb = lowpass_strict_bandlimit(bb, cutoff_hz=45_500.0)

    # Final exact scale check (including 8x FFT oversampled continuous envelope check)
    peak_8x = oversampled_peak(bb * carrier, factor=8)
    if peak_8x > max_peak:
        bb *= max_peak / peak_8x
    return bb * carrier


def oversampled_peak(samples: np.ndarray, factor: int = 8) -> float:
    """Measure continuous-time peak envelope via exact FFT zero-padded interpolation on chunks."""
    chunk = 65_536
    hop = chunk - 2048
    max_val = float(np.max(np.abs(samples)))
    for start in range(0, samples.size, hop):
        seg = samples[start : start + chunk]
        if seg.size < chunk:
            pad = np.zeros(chunk, dtype=np.complex128)
            pad[: seg.size] = seg
            seg = pad
        spec = np.fft.fft(seg)
        up_spec = np.zeros(chunk * factor, dtype=np.complex128)
        half = chunk // 2
        up_spec[:half] = spec[:half]
        up_spec[-half:] = spec[-half:]
        up = np.fft.ifft(up_spec) * factor
        valid = up[512 * factor : (chunk - 512) * factor] if start > 0 else up[: (chunk - 512) * factor]
        max_val = max(max_val, float(np.max(np.abs(valid))))
    return max_val


def welch_psd_l3(samples: np.ndarray, fs: float = FS_HZ) -> tuple[np.ndarray, np.ndarray]:
    """L2/L3 standard complex two-sided Welch PSD: NFFT=4096, periodic Hann, hop=2048, no detrend."""
    nfft = 4096
    hop = 2048
    w = 0.5 - 0.5 * np.cos(2.0 * np.pi * np.arange(nfft, dtype=np.float64) / nfft)
    frames = np.lib.stride_tricks.sliding_window_view(samples, nfft)[::hop]
    fft_frames = np.fft.fft(frames * w, axis=-1)
    s_raw = np.mean(np.abs(fft_frames) ** 2, axis=0) / (fs * np.sum(w**2))
    freqs = np.fft.fftshift(np.fft.fftfreq(nfft, d=1.0 / fs))
    return freqs, np.fft.fftshift(s_raw)


def occupied_band_99(freqs: np.ndarray, psd: np.ndarray) -> tuple[float, float, float]:
    cdf = np.cumsum(psd)
    low_idx, high_idx = np.searchsorted(cdf, cdf[-1] * np.array([0.005, 0.995]))
    f_low = float(freqs[low_idx])
    f_high = float(freqs[high_idx])
    return f_low, f_high, f_high - f_low


def build_dataset() -> tuple[np.ndarray, dict]:
    target_rms = 0.195
    train_seg = bandlimited_crest_control(
        synthesize_training_segment(), TRAIN_START, target_rms=target_rms, max_peak=TARGET_PEAK
    )
    score_seg = bandlimited_crest_control(
        synthesize_scoring_segment(), SCORE_START, target_rms=target_rms, max_peak=TARGET_PEAK
    )

    tx = np.zeros(TOTAL_SAMPLES, dtype=np.complex64)
    tx[TRAIN_START:TRAIN_END] = train_seg.astype(np.complex64)
    tx[SCORE_START:SCORE_END] = score_seg.astype(np.complex64)
    # Enforce bitwise +0.0+0.0j in leading/trailing zero intervals
    tx[:TRAIN_START] = np.complex64(0.0 + 0.0j)
    tx[SCORE_END:] = np.complex64(0.0 + 0.0j)

    active = tx[TRAIN_START:SCORE_END]
    freqs, psd = welch_psd_l3(active.astype(np.complex128), FS_HZ)
    obw_low, obw_high, obw_hz = occupied_band_99(freqs, psd)

    in_band_mask = (freqs >= BAND_LOW_HZ) & (freqs <= BAND_HIGH_HZ)
    out_band_mask = ~in_band_mask
    in_band_power = float(np.sum(psd[in_band_mask]) * (FS_HZ / 4096.0))
    out_band_power = float(np.sum(psd[out_band_mask]) * (FS_HZ / 4096.0))
    out_of_band_ratio_db = 10.0 * math.log10(max(out_band_power, 1e-30) / in_band_power)

    # Check training aperiodic autocorrelation peak-to-sidelobe ratio
    tr = tx[TRAIN_START:TRAIN_END].astype(np.complex128)
    ac = fftconvolve(tr, tr[::-1].conj(), mode="full")
    ac_mag = np.abs(ac) / float(np.sum(np.abs(tr) ** 2))
    center = tr.size - 1
    sidelobe_mask = np.ones(ac_mag.size, dtype=bool)
    sidelobe_mask[center - 64 : center + 65] = False
    max_sidelobe_db = 20.0 * math.log10(max(float(np.max(ac_mag[sidelobe_mask])), 1e-15))

    metrics = {
        "discrete_peak_amplitude": float(np.max(np.abs(tx))),
        "continuous_8x_peak_amplitude": oversampled_peak(active.astype(np.complex128), factor=8),
        "training_rms": float(np.sqrt(np.mean(np.abs(tx[TRAIN_START:TRAIN_END]) ** 2, dtype=np.float64))),
        "scoring_rms": float(np.sqrt(np.mean(np.abs(tx[SCORE_START:SCORE_END]) ** 2, dtype=np.float64))),
        "active_rms": float(np.sqrt(np.mean(np.abs(active) ** 2, dtype=np.float64))),
        "obw_99_low_hz": obw_low,
        "obw_99_high_hz": obw_high,
        "obw_99_width_hz": obw_hz,
        "out_of_band_power_ratio_db": out_of_band_ratio_db,
        "training_autocorr_max_sidelobe_db": max_sidelobe_db,
    }
    return tx, metrics


def generate(public_dir: Path, eval_dir: Path, *, force: bool = False) -> None:
    tx_path = public_dir / "tx-input.cf32"
    manifest_path = public_dir / "public-manifest.json"
    truth_path = eval_dir / "truth.json"
    plan_path = eval_dir / "evaluation-plan.json"

    existing = [p for p in (tx_path, manifest_path, truth_path, plan_path) if p.exists()]
    if existing and not force:
        names = ", ".join(str(p) for p in existing)
        raise FileExistsError(f"Refusing to overwrite existing files without --force: {names}")

    public_dir.mkdir(parents=True, exist_ok=True)
    eval_dir.mkdir(parents=True, exist_ok=True)

    tx, metrics = build_dataset()
    tx.astype("<c8").tofile(tx_path)
    tx_hash = sha256_file(tx_path)
    train_hash = sha256_bytes(tx[TRAIN_START:TRAIN_END].astype("<c8").tobytes())
    score_hash = sha256_bytes(tx[SCORE_START:SCORE_END].astype("<c8").tobytes())

    public_manifest = {
        "schema": "gnu-radio-l3-e02-public-input/v1",
        "suite_version": "l3-transceiver-v2",
        "task": "E02",
        "file": {
            "path": "tx-input.cf32",
            "format": "cf32_le",
            "sample_rate_hz": FS_HZ,
            "sample_count": TOTAL_SAMPLES,
            "bytes": TOTAL_SAMPLES * 8,
            "sha256": tx_hash,
        },
        "tx_requirements": {
            "device_model": "ANTSDR E316",
            "tx_channel": 0,
            "center_frequency_hz": TX_RF_CENTER_HZ,
            "sample_rate_hz": FS_HZ,
            "repeat": False,
            "peak_amplitude_limit": PEAK_LIMIT,
            "occupied_baseband_range_hz": [int(BAND_LOW_HZ), int(BAND_HIGH_HZ)],
        },
        "segments": {
            "leading_zeros": [0, TRAIN_START],
            "public_training": [TRAIN_START, TRAIN_END],
            "scoring_payload": [SCORE_START, SCORE_END],
            "trailing_zeros": [SCORE_END, TOTAL_SAMPLES],
        },
        "public_signal_properties": {
            "discrete_peak_amplitude": round(metrics["discrete_peak_amplitude"], 6),
            "occupied_99_band_hz": [
                round(metrics["obw_99_low_hz"], 2),
                round(metrics["obw_99_high_hz"], 2),
            ],
        },
    }
    write_json(manifest_path, public_manifest)

    truth = {
        "schema": "gnu-radio-l3-e02-truth/v1",
        "suite_version": "l3-transceiver-v2",
        "task": "E02",
        "generator_numpy_version": np.__version__,
        "input_sha256": tx_hash,
        "training_slice_sha256": train_hash,
        "scoring_slice_sha256": score_hash,
        "sample_rate_hz": FS_HZ,
        "sample_count": TOTAL_SAMPLES,
        "rf_center_frequency_hz": TX_RF_CENTER_HZ,
        "segments": {
            "leading_zeros": [0, TRAIN_START],
            "public_training": [TRAIN_START, TRAIN_END],
            "scoring_payload": [SCORE_START, SCORE_END],
            "trailing_zeros": [SCORE_END, TOTAL_SAMPLES],
            "training_fit_interior_guard_samples": 512,
            "scoring_tail_allowance_samples": 512,
        },
        "waveform_design": {
            "center_offset_hz": CENTER_OFFSET_HZ,
            "designated_band_hz": [BAND_LOW_HZ, BAND_HIGH_HZ],
            "symbol_rate_sps": SPS,
            "symbol_rate_hz": FS_HZ // SPS,
            "rrc_rolloff": RRC_BETA,
            "rrc_span_symbols": RRC_SPAN_SYMBOLS,
            "training_domains": [
                "GNU_Agent-L3-E02-train-qpsk-v2",
                "GNU_Agent-L3-E02-train-edge-v2",
            ],
            "scoring_domains": [
                "GNU_Agent-L3-E02-score-qpsk-v2",
                "GNU_Agent-L3-E02-score-16qam-v2",
            ],
            "metrics": metrics,
        },
        "frozen_evaluation_criteria": {
            "pre_tx_min_coverage_s": 1.0,
            "post_eof_min_coverage_s": 1.0,
            "baseline_snr_min_db": 30.0,
            "scoring_nmse_max_db": -20.0,
            "post_eof_window_s": 1.0,
            "post_eof_tail_guard_s": 0.005,
            "post_eof_excess_power_max_db": -30.0,
            "post_eof_noise_floor_margin_min_db": 33.0,
            "clock_ratio_ppm_limit": 100.0,
            "cfo_limit_hz": 25_000.0,
            "repeated_marker_max_corr_ratio": 0.20,
            "reference_bandpass_filter": {
                "type": "symmetric_kaiser_fir",
                "num_taps": 257,
                "kaiser_beta": 8.6,
                "passband_hz": [45_000.0, 155_000.0],
                "group_delay_samples": 128.0,
                "purpose": "Isolate designated non-DC modulation component [50, 150] kHz from 0 Hz LO leakage and wideband out-of-band noise",
            },
            "psd_spec": {
                "nfft": 4096,
                "window": "hann_periodic",
                "hop": 2048,
                "detrend": False,
                "scaling": "density_two_sided",
            },
        },
    }
    write_json(truth_path, truth)

    evaluation_plan = {
        "schema": "gnu-radio-l3-evaluation-plan/v1",
        "suite_version": "l3-transceiver-v2",
        "task_code": "E02",
        "sub_scenarios": ["finite_file_tx_and_independent_rf_monitor"],
        "allowed_repairs": 2,
        "host_and_software": {
            "python": str(ROOT / ".venv" / "bin" / "python"),
            "gnuradio_version": "3.10.9.2",
        },
        "dut_e316": {
            "model": "Analog Devices ANTSDR Rev.C (Z7020-AD9361)",
            "backend": "iio",
            "uri": "ip:ant.local",
            "serial": "db6454314f22452a",
            "tx_channel": 0,
            "rf_port_select": "A",
            "center_frequency_hz": TX_RF_CENTER_HZ,
            "file_sample_rate_hz": FS_HZ,
            "note_on_1msps_iio": "If board FIR is Off ([2083333..30720000] S/s), host 4x interpolation to 4 MS/s or pre-verified 4x AD9361 FIR must preserve exact 1 MS/s baseband timing.",
        },
        "independent_monitor_rtlsdr": {
            "role": "evaluator_independent_rf_receiver (not agent-controlled)",
            "driver": "rtlsdr",
            "hardware": "RTL2832U + R820T",
            "serial": "77771111153705700",
            "rx_channel": 0,
            "center_frequency_hz": TX_RF_CENTER_HZ,
            "sample_rate_hz": FS_HZ,
            "agc_enabled": False,
            "digital_agc": False,
            "offset_tune": False,
            "recommended_manual_tuner_gain_db": 19.7,
            "frequency_correction_ppm": 0,
        },
        "rf_coupling_path_to_freeze_before_tx": {
            "topology": "E316 TX1(ch0) -> inline coax attenuator / directional coupler (50-ohm rated load on thru) -> RTL-SDR RX",
            "recommended_total_attenuation_db": "35 to 45 dB (ensures >=10 dB headroom below R820T compression and >=35 dB in-band SNR)",
            "measured_total_attenuation_db": None,
            "terminated_load_verified": False,
            "pre_run_baseline_file": "baseline.json",
        },
        "frozen_files": {
            "tx_input_path": str(tx_path.relative_to(ROOT)),
            "tx_input_sha256": tx_hash,
            "truth_path": str(truth_path.relative_to(ROOT)),
            "truth_sha256": sha256_file(truth_path),
        },
    }
    write_json(plan_path, evaluation_plan)


def verify(public_dir: Path, eval_dir: Path) -> dict:
    tx_path = public_dir / "tx-input.cf32"
    manifest_path = public_dir / "public-manifest.json"
    truth_path = eval_dir / "truth.json"

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    truth = json.loads(truth_path.read_text(encoding="utf-8"))

    if tx_path.stat().st_size != TOTAL_SAMPLES * 8:
        raise ValueError(f"Expected {TOTAL_SAMPLES * 8} bytes, got {tx_path.stat().st_size}")

    actual_sha = sha256_file(tx_path)
    if actual_sha != manifest["file"]["sha256"] or actual_sha != truth["input_sha256"]:
        raise ValueError("tx-input.cf32 SHA-256 mismatch against manifest or truth")

    tx = np.fromfile(tx_path, dtype="<c8")
    if tx.size != TOTAL_SAMPLES or not np.isfinite(tx).all():
        raise ValueError("tx-input.cf32 contains non-finite samples or wrong count")

    if np.count_nonzero(tx[:TRAIN_START]) != 0:
        raise ValueError("Leading [0, 100000) samples are not strictly zero")
    if np.count_nonzero(tx[SCORE_END:]) != 0:
        raise ValueError("Trailing [900000, 1000000) samples are not strictly zero")

    peak = float(np.max(np.abs(tx)))
    if peak > PEAK_LIMIT or peak <= 0.1:
        raise ValueError(f"Peak amplitude {peak:.6f} violates (0.1, {PEAK_LIMIT}]")

    train_sha = sha256_bytes(tx[TRAIN_START:TRAIN_END].astype("<c8").tobytes())
    score_sha = sha256_bytes(tx[SCORE_START:SCORE_END].astype("<c8").tobytes())
    if train_sha != truth["training_slice_sha256"] or score_sha != truth["scoring_slice_sha256"]:
        raise ValueError("Segment slice SHA-256 mismatch against truth.json")

    freqs, psd = welch_psd_l3(tx[TRAIN_START:SCORE_END].astype(np.complex128), FS_HZ)
    obw_low, obw_high, _ = occupied_band_99(freqs, psd)
    if not (BAND_LOW_HZ <= obw_low < obw_high <= BAND_HIGH_HZ):
        raise ValueError(f"99% OBW [{obw_low:.1f}, {obw_high:.1f}] Hz outside [50, 150] kHz")

    in_mask = (freqs >= BAND_LOW_HZ) & (freqs <= BAND_HIGH_HZ)
    oob_db = 10.0 * math.log10(
        max(float(np.sum(psd[~in_mask])), 1e-30) / float(np.sum(psd[in_mask]))
    )
    if oob_db > -65.0:
        raise ValueError(f"Out-of-band leakage too high: {oob_db:.2f} dB (expected <= -65 dB)")

    summary = {
        "verified": True,
        "tx_input_path": str(tx_path),
        "bytes": tx_path.stat().st_size,
        "sha256": actual_sha,
        "discrete_peak": round(peak, 6),
        "occupied_99_hz": [round(obw_low, 2), round(obw_high, 2)],
        "out_of_band_ratio_db": round(oob_db, 2),
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("generate", "verify"))
    parser.add_argument("--public-dir", type=Path, default=DEFAULT_PUBLIC_DIR)
    parser.add_argument("--eval-dir", type=Path, default=DEFAULT_EVAL_DIR)
    parser.add_argument("--force", action="store_true", help="Overwrite existing generated files")
    args = parser.parse_args()

    if args.action == "generate":
        generate(args.public_dir, args.eval_dir, force=args.force)
    verify(args.public_dir, args.eval_dir)


if __name__ == "__main__":
    main()
