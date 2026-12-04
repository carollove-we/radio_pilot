"""Format-aware file observations, independent of workflow authorization."""

import wave
from pathlib import Path
from typing import Any

_RAW_OBSERVATION_COMPONENTS = 2_000_000


class InvalidOutputData(ValueError):
    """The output contains a value its format or report cannot represent."""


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
                "measured_frames": len(values),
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


def raw_metrics(path: Path, *, raw_encoding: str | None = None) -> dict[str, Any]:
    """Validate raw samples throughout the file and measure a bounded prefix."""
    suffix = path.suffix.lower()
    if raw_encoding is None:
        if suffix == ".wav":
            return wav_metrics(path)
        raw_encoding = {".f32": "f32_le", ".cf32": "cf32_le"}.get(suffix)
    if raw_encoding not in {"f32_le", "cf32_le"}:
        return {}
    import numpy as np

    prefix = None
    offset = 0
    with path.open("rb") as stream:
        while (
            chunk := np.fromfile(stream, dtype="<f4", count=_RAW_OBSERVATION_COMPONENTS)
        ).size:
            invalid = ~np.isfinite(chunk)
            if invalid.any():
                first = int(invalid.argmax())
                raise InvalidOutputData(
                    f"non-finite {raw_encoding} sample component ({chunk[first]}) "
                    f"at byte offset {offset + first * chunk.itemsize}"
                )
            if prefix is None:
                prefix = chunk
            offset += chunk.nbytes
    if prefix is None:
        return {"frames": 0}
    # Widen before computing a complex magnitude or accumulating a mean.
    values = prefix.astype(np.float64)
    if raw_encoding == "cf32_le":
        values = values[: len(values) - len(values) % 2]
        values = values[::2] + 1j * values[1::2]
    if not len(values):
        return {"frames": 0}
    magnitudes = np.abs(values)
    return {
        "frames": len(values),
        "peak_amplitude": float(magnitudes.max()),
        "rms_amplitude": float(np.sqrt(np.mean(magnitudes**2))),
        "mean_amplitude": float(np.mean(values.real)),
    }


def measure(
    path: Path, *, raw_encoding: str | None = None
) -> tuple[dict[str, Any], str | None]:
    try:
        return raw_metrics(path, raw_encoding=raw_encoding), None
    except InvalidOutputData:
        raise
    except (OSError, ValueError, EOFError, wave.Error) as error:
        return {}, str(error)
