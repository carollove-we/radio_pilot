"""Format-aware file observations, independent of workflow authorization."""

import wave
from pathlib import Path
from typing import Any


def wav_metrics(path: Path) -> dict[str, Any]:
    with wave.open(str(path), "rb") as stream:
        channels = stream.getnchannels()
        sample_width = stream.getsampwidth()
        rate = stream.getframerate()
        frames = stream.getnframes()
        compression = stream.getcomptype()
        result: dict[str, Any] = {
            "channels": channels,
            "sample_rate_hz": rate,
            "sample_width_bytes": sample_width,
            "frames": frames,
            "duration_seconds": frames / rate if rate else None,
            "compression": compression,
        }
        if compression != "NONE" or sample_width != 2 or not frames:
            return result
        # GNU Radio depends on NumPy. Measurements are observations, not a DSP verdict.
        import numpy as np

        count = min(frames, 1_000_000)
        samples = np.frombuffer(stream.readframes(count), dtype="<i2")
        if channels > 1:
            samples = samples.reshape(-1, channels)[:, 0]
        values = samples.astype(np.float64) / 32768.0
        result.update(
            {
                "measured_frames": int(len(values)),
                "peak_amplitude": float(np.max(np.abs(values))),
                "rms_amplitude": float(np.sqrt(np.mean(values * values))),
                "mean_amplitude": float(np.mean(values)),
                "clipped_samples": int(np.count_nonzero(np.abs(samples) >= 32767)),
            }
        )
        if len(values) >= 64:
            centered = values - np.mean(values)
            power = np.abs(np.fft.rfft(centered * np.hanning(len(centered))))
            power[0] = 0
            result["dominant_frequency_hz"] = float(
                np.fft.rfftfreq(len(centered), 1 / rate)[int(np.argmax(power))]
            )
        return result


def raw_metrics(path: Path) -> dict[str, Any]:
    """Small, format-labelled observations; these are not an automatic DSP verdict."""
    if path.suffix.lower() == ".wav":
        return wav_metrics(path)
    if path.suffix.lower() not in {".f32", ".cf32"}:
        return {}
    import numpy as np

    values = np.fromfile(path, dtype="<f4", count=2_000_000)
    if path.suffix.lower() == ".cf32":
        if len(values) % 2:
            values = values[:-1]
        values = values[::2] + 1j * values[1::2]
    if not len(values):
        return {"frames": 0}
    magnitudes = np.abs(values)
    return {
        "frames": len(values),
        "peak_amplitude": float(magnitudes.max()),
        "rms_amplitude": float(np.sqrt(np.mean(magnitudes.astype(np.float64) ** 2))),
        "mean_amplitude": float(np.mean(values.real)),
    }


def measure(path: Path) -> tuple[dict[str, Any], str | None]:
    try:
        return raw_metrics(path), None
    except (OSError, ValueError, EOFError, wave.Error) as error:
        return {}, str(error)
