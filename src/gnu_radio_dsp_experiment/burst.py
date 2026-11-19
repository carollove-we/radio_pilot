"""Deterministic complex multitone bursts for positive and negative controls."""

import math
import random
import struct

WAVEFORM = "complex_multitone_burst"
GENERATOR = "analytical-burst/v1"
CONTRACT = {
    "waveform": WAVEFORM,
    "sample_format": "cf32_le",
    "burst": {
        "start_sample": 32768,
        "stop_sample": 65536,
        "tone_count": 9,
        "tone_spacing_hz": 3906.25,
        "noise_std": 0.02,
        "seed": 101,
    },
    "semantics": (
        "The signal exists only on [start_sample, stop_sample). Equal-power tones "
        "are symmetric about signed frequency_hz; their span is "
        "(tone_count-1)*tone_spacing_hz. Independent seeded Gaussian noise with "
        "standard deviation noise_std is present in each I/Q component throughout. "
        "Precommit time, signed center and occupied bandwidth tolerances appropriate "
        "to the detector's FFT bins and hop."
    ),
}


def burst_bytes(spec):
    rate = spec["sample_rate_hz"]
    center = spec["frequency_hz"]
    count = spec["sample_count"]
    config = spec["burst"]
    start, stop = config["start_sample"], config["stop_sample"]
    tones, spacing = config["tone_count"], config["tone_spacing_hz"]
    noise = config["noise_std"]
    if (spec["sample_format"] != "cf32_le" or not 0 <= start < stop <= count
            or not 1 <= count <= 1_000_000 or not 3 <= tones <= 31
            or not math.isfinite(spacing) or spacing <= 0
            or not math.isfinite(noise) or noise < 0):
        raise ValueError("invalid multitone burst window, format or synthesis parameters")
    half_span = (tones - 1) * spacing / 2
    if abs(center) + half_span >= rate / 2:
        raise ValueError("all burst tones must be strictly inside signed Nyquist")
    angular = [math.tau * (center - half_span + k * spacing) / rate for k in range(tones)]
    phases = [spec["phase_rad"] + math.pi * k * (k - 1) / tones for k in range(tones)]
    gain = spec["amplitude"] / math.sqrt(tones)
    rng = random.Random(config["seed"])
    pack = struct.Struct("<ff")
    data = bytearray(count * pack.size)
    for n in range(count):
        re = spec["offset_real"] + (rng.gauss(0, noise) if noise else 0)
        im = spec["offset_imag"] + (rng.gauss(0, noise) if noise else 0)
        if start <= n < stop:
            angles = [step * (n - start) + phase for step, phase in zip(angular, phases)]
            re += gain * sum(math.cos(angle) for angle in angles)
            im += gain * sum(math.sin(angle) for angle in angles)
        try:
            pack.pack_into(data, n * pack.size, re, im)
        except (OverflowError, struct.error) as error:
            raise ValueError("burst fixture samples exceed float32 range") from error
    return bytes(data)
