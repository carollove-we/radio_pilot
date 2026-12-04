"""A finite, typed signal construction language. No file-reading or Python op exists.

The compiler checks declarations without synthesizing samples. Only the approved
experiment's generation stage invokes the evaluator in a bounded worker process.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import math
import re
import sys
import wave
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

VERSION = "fixture-engine/v1"
MAX_OUTPUT_BYTES = 64 * 1024**2
MAX_WORKING_BYTES = 512 * 1024**2
MAX_NODES = 128
GENERATION_TIMEOUT = 90
FORMATS = {"cf32_le": 8, "f32_le": 4, "wav_pcm16": 2}
WIDTHS = {"bytes": 1, "bits": 1, "real": 8, "complex": 16, "taps": 8}
DTYPES = {"bytes": "u1", "bits": "u1", "real": "<f8", "complex": "<c16", "taps": "<f8"}
OPERATORS = {
    "constant": "count, value=0 (real or [real,imag]), rate_hz=output rate",
    "tone": "count, frequency_hz, amplitude=1, phase_rad=0, real=false, rate_hz=output rate; signed frequency",
    "noise": "count, std, real=false, rate_hz=output rate; std is per real/IQ component, independent seeded Gaussian",
    "bytes": "hex; literal bytes",
    "random_bytes": "count; seeded uniform bytes",
    "shake_bytes": "text, count; SHAKE-256 of UTF-8 text",
    "bits": "input (bytes), bitorder=big; unpack each byte MSB-first or LSB-first",
    "frames": "input (payload bytes), payload_bytes, preamble_hex, seq_start=0, seq_bytes=2, length_bytes=2, byteorder=big; preamble||seq||length||payload||CRC32-ISO-HDLC(seq||length||payload)",
    "map_symbols": "input (bits), points (power-of-two list of real or [real,imag]), symbol_rate_hz; groups use MSB-first constellation index",
    "values": "values (list of real or [real,imag]), rate_hz=null; literal numeric array or FIR taps",
    "concat": "inputs; concatenate arrays of compatible type and rate",
    "pad": "input, before=0, after=0, block_size=input length; insert exact zeros before/after every block",
    "repeat": "input, times; exact repetition (review periodicity relevance)",
    "slice": "input, start=0, count=remaining; finite array slice",
    "upsample": "input, factor; zero insertion, output length=input length*factor and rate multiplied by factor",
    "rrc": "sps, alpha, num_taps, gain=1; GNU Radio firdes RRC (alpha=0 uses sinc limit) at output rate, odd num_taps; gain is tap sum",
    "fir": "input, taps, mode=full; full convolution, same crops floor((tap_count-1)/2) to input length, valid requires input>=taps",
    "gain": "input, value (real or [real,imag]); explicit multiplication, no automatic normalization",
    "normalize_peak": "input, peak; explicit whole-signal peak normalization, zero input rejected",
    "frequency_shift": "input, frequency_hz, phase_rad=0; multiply by exp(+j*(2*pi*f*n/input_rate+phase))",
    "delay": "input, samples, mode=same; nonnegative fractional delay by linear interpolation and zero extension; full adds ceil(samples) samples",
    "add": "inputs; elementwise sum, equal lengths and rates",
    "multiply": "inputs; elementwise product, equal lengths and rates",
}


class FixtureSpecError(ValueError):
    def __init__(self, message, *, code="FIXTURE_SPEC_INVALID", node_id=None):
        super().__init__(message)
        self.details = {"code": code, **({"node_id": node_id} if node_id else {})}


def canonical(value):
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()


def fingerprint():
    try:
        from gnuradio import gr

        gnuradio_version = gr.version()
    except ImportError:
        gnuradio_version = None
    return {
        "gnuradio": gnuradio_version,
        "version": VERSION,
        "implementation": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "numpy": importlib.metadata.version("numpy"),
        "python": sys.version,
        "byteorder": sys.byteorder,
    }


def contract():
    return {
        "engine": fingerprint(),
        "operators": OPERATORS,
        "max_output_bytes": MAX_OUTPUT_BYTES,
        "max_working_bytes": MAX_WORKING_BYTES,
        "max_nodes": MAX_NODES,
        "generation_timeout_seconds": GENERATION_TIMEOUT,
        "spec": "asset_id, sample_format, sample_rate_hz, nodes=[{id,op,args}], output; optional seed=0, references=[node_id]. Nodes reference earlier nodes only. No Python, expressions, files or implicit normalization.",
        "references": "Generated input is exposed only to measurements as fixture:asset_id; declared reference nodes as fixture:asset_id:node_id. The tested graph receives only the encoded signal file.",
        "random": "NumPy PCG64, independent stream SHA256(seed,node_id); fixed implementation/runtime required for byte replay.",
    }


def _number(value, name, minimum=None, integer=False):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise FixtureSpecError(f"{name} must be a finite number")
    if integer and type(value) is not int:
        raise FixtureSpecError(f"{name} must be an integer")
    if minimum is not None and value < minimum:
        raise FixtureSpecError(f"{name} must be >= {minimum}")
    return value


def _complex(value):
    if isinstance(value, list) and len(value) == 2:
        return complex(_number(value[0], "real"), _number(value[1], "imag"))
    return _number(value, "value")


@dataclass
class Array:
    kind: str
    count: int
    rate_hz: float | None = None
    data: Any = None
    layout: dict | None = None

    def metadata(self):
        return {
            "kind": self.kind,
            "count": self.count,
            "rate_hz": self.rate_hz,
            "dtype": DTYPES[self.kind],
            **({"layout": self.layout} if self.layout else {}),
        }


def _evaluate_node(declaration, nodes, rate, seed, materialize, work):
    if materialize:
        import numpy as np
    identity = declaration.get("id") if isinstance(declaration, dict) else None
    try:
        if (
            not isinstance(identity, str)
            or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", identity)
            or identity in nodes
        ):
            raise FixtureSpecError(
                "node IDs must be unique identifiers (1..64 ASCII characters)"
            )
        if set(declaration) != {"id", "op", "args"} or not isinstance(
            declaration["args"], dict
        ):
            raise FixtureSpecError("node requires exactly id, op, args")
        op, args = declaration["op"], dict(declaration["args"])
        if op not in OPERATORS:
            raise FixtureSpecError(
                f"unsupported fixture operator: {op}", code="FIXTURE_OP_UNSUPPORTED"
            )

        def take(name, *default):
            if name in args:
                return args.pop(name)
            if default:
                return default[0]
            raise FixtureSpecError(f"{op} requires {name}")

        def integer(name, *default, minimum=0):
            return _number(take(name, *default), name, minimum=minimum, integer=True)

        def number(name, *default, minimum=None):
            return _number(take(name, *default), name, minimum=minimum)

        def source(name="input", kinds=None):
            key = take(name)
            if not isinstance(key, str) or key not in nodes:
                raise FixtureSpecError(f"{name} must reference an earlier node")
            value = nodes[key]
            if kinds and value.kind not in kinds:
                raise FixtureSpecError(
                    f"{name} requires {sorted(kinds)}, got {value.kind}"
                )
            return value

        def sources():
            keys = take("inputs")
            if (
                not isinstance(keys, list)
                or not keys
                or any(not isinstance(k, str) or k not in nodes for k in keys)
            ):
                raise FixtureSpecError("inputs must reference earlier nodes")
            return [nodes[k] for k in keys]

        def rng():
            key = int.from_bytes(
                hashlib.sha256(canonical([seed, identity])).digest()[:16], "little"
            )
            return np.random.Generator(np.random.PCG64(key))

        numeric = {"real", "complex"}
        layout, fn = None, None
        if op in {"constant", "tone", "noise"}:
            count, node_rate = integer("count"), number("rate_hz", rate, minimum=1)
            if op == "constant":
                value = _complex(take("value", 0))
                kind = "complex" if isinstance(value, complex) else "real"
                fn = lambda: np.full(
                    count,
                    value,
                    dtype=np.complex128 if kind == "complex" else np.float64,
                )
            else:
                real = take("real", False)
                if type(real) is not bool:
                    raise FixtureSpecError("real must be boolean")
                kind = "real" if real else "complex"
                if op == "tone":
                    freq, amplitude, phase = (
                        number("frequency_hz"),
                        number("amplitude", 1, minimum=0),
                        number("phase_rad", 0),
                    )
                    if abs(freq) >= node_rate / 2:
                        raise FixtureSpecError(
                            "tone frequency must lie strictly within signed Nyquist"
                        )
                    fn = lambda: (
                        amplitude
                        * (
                            np.cos(
                                2 * np.pi * freq * np.arange(count) / node_rate + phase
                            )
                            if real
                            else np.exp(
                                1j
                                * (
                                    2 * np.pi * freq * np.arange(count) / node_rate
                                    + phase
                                )
                            )
                        )
                    )
                else:
                    std = number("std", minimum=0)

                    def fn():
                        gen = rng()
                        result = gen.normal(0, std, count)
                        return (
                            result if real else result + 1j * gen.normal(0, std, count)
                        )
        elif op in {"bytes", "random_bytes", "shake_bytes"}:
            kind, node_rate = "bytes", None
            if op == "bytes":
                text = take("hex")
                if not isinstance(text, str):
                    raise FixtureSpecError("hex must be a string")
                raw = bytes.fromhex(text)
                count, fn = len(raw), lambda: np.frombuffer(raw, dtype=np.uint8).copy()
            else:
                count = integer("count")
                if op == "random_bytes":
                    fn = lambda: np.frombuffer(
                        rng().bytes(count), dtype=np.uint8
                    ).copy()
                else:
                    text = take("text")
                    if not isinstance(text, str):
                        raise FixtureSpecError("shake_bytes text must be UTF-8 text")
                    fn = lambda: np.frombuffer(
                        hashlib.shake_256(text.encode()).digest(count), dtype=np.uint8
                    ).copy()
        elif op == "bits":
            item, order = source(kinds={"bytes"}), take("bitorder", "big")
            if order not in {"big", "little"}:
                raise FixtureSpecError("bitorder must be big or little")
            kind, count, node_rate = "bits", item.count * 8, None
            fn = lambda: np.unpackbits(item.data, bitorder=order)
        elif op == "frames":
            item = source(kinds={"bytes"})
            width, seq = integer("payload_bytes", minimum=1), integer("seq_start", 0)
            sw, lw = (
                integer("seq_bytes", 2, minimum=1),
                integer("length_bytes", 2, minimum=1),
            )
            order, preamble = (
                take("byteorder", "big"),
                bytes.fromhex(take("preamble_hex")),
            )
            if (
                sw > 8
                or lw > 8
                or order not in {"big", "little"}
                or item.count % width
                or not preamble
            ):
                raise FixtureSpecError(
                    "invalid frame widths, preamble, byteorder or incomplete payload"
                )
            frames = item.count // width
            if seq + max(0, frames - 1) >= 256**sw or width >= 256**lw:
                raise FixtureSpecError(
                    "frame sequence/length exceeds its declared field width"
                )
            frame_bytes = len(preamble) + sw + lw + width + 4
            kind, count, node_rate = "bytes", frames * frame_bytes, None
            layout = {
                "frame_count": frames,
                "frame_bytes": frame_bytes,
                "payload_bytes": width,
                "preamble_bytes": len(preamble),
                "seq_bytes": sw,
                "length_bytes": lw,
                "seq_start": seq,
                "byteorder": order,
                "crc": "CRC-32/ISO-HDLC",
                "crc_coverage": "seq||length||payload",
            }

            def fn():
                payload = item.data.tobytes()
                parts = []
                for i in range(frames):
                    body = (
                        (seq + i).to_bytes(sw, order)
                        + width.to_bytes(lw, order)
                        + payload[i * width : (i + 1) * width]
                    )
                    parts.append(
                        preamble
                        + body
                        + (zlib.crc32(body) & 0xFFFFFFFF).to_bytes(4, order)
                    )
                return np.frombuffer(b"".join(parts), dtype=np.uint8).copy()
        elif op == "map_symbols":
            item, points = source(kinds={"bits"}), take("points")
            if (
                not isinstance(points, list)
                or len(points) < 2
                or len(points) > 256
                or len(points) & (len(points) - 1)
            ):
                raise FixtureSpecError(
                    "points must contain 2..256 power-of-two constellation points"
                )
            points = [_complex(p) for p in points]
            bits = int(math.log2(len(points)))
            if item.count % bits:
                raise FixtureSpecError(
                    "bits do not fill complete constellation symbols"
                )
            kind, count = "complex", item.count // bits
            node_rate = number("symbol_rate_hz", minimum=1)
            fn = lambda: np.asarray(points, dtype=np.complex128)[
                item.data.reshape(-1, bits).dot(2 ** np.arange(bits - 1, -1, -1))
            ]
        elif op == "values":
            values = take("values")
            if not isinstance(values, list):
                raise FixtureSpecError("values must be an array")
            values = [_complex(v) for v in values]
            node_rate = take("rate_hz", None)
            if node_rate is not None:
                _number(node_rate, "rate_hz", minimum=1)
            kind, count = (
                ("complex" if any(isinstance(v, complex) for v in values) else "real"),
                len(values),
            )
            fn = lambda: np.asarray(
                values, dtype=np.complex128 if kind == "complex" else np.float64
            )
        elif op in {"concat", "add", "multiply"}:
            items = sources()
            kinds, rates = {v.kind for v in items}, {v.rate_hz for v in items}
            if len(rates) != 1 or (len(kinds) > 1 and not kinds <= numeric):
                raise FixtureSpecError("input kinds and rates must be compatible")
            kind, node_rate = (
                ("complex" if "complex" in kinds else items[0].kind),
                items[0].rate_hz,
            )
            count = sum(v.count for v in items) if op == "concat" else items[0].count
            if op != "concat" and (
                not kinds <= numeric or any(v.count != count for v in items)
            ):
                raise FixtureSpecError(
                    "elementwise operations require equal numeric input lengths"
                )

            def fn():
                if op == "concat":
                    return np.concatenate([v.data for v in items])
                result = items[0].data.copy()
                for v in items[1:]:
                    result = result + v.data if op == "add" else result * v.data
                return result
        elif op in {
            "pad",
            "repeat",
            "slice",
            "upsample",
            "gain",
            "normalize_peak",
            "frequency_shift",
            "delay",
            "fir",
        }:
            item = source()
            kind, count, node_rate = item.kind, item.count, item.rate_hz
            if op == "pad":
                before, after, block = (
                    integer("before", 0),
                    integer("after", 0),
                    integer("block_size", item.count, minimum=1),
                )
                if item.count % block:
                    raise FixtureSpecError("pad input must contain complete blocks")
                count = (block + before + after) * (item.count // block)
                fn = lambda: np.pad(
                    item.data.reshape(-1, block), ((0, 0), (before, after))
                ).reshape(-1)
            elif op == "repeat":
                times = integer("times", minimum=1)
                count, fn = count * times, lambda: np.tile(item.data, times)
            elif op == "slice":
                start = integer("start", 0)
                count = integer("count", item.count - start)
                if start + count > item.count:
                    raise FixtureSpecError("slice exceeds its input")
                fn = lambda: item.data[start : start + count].copy()
            else:
                if kind not in numeric or not node_rate:
                    raise FixtureSpecError(f"{op} requires numeric samples with a rate")
                if op == "upsample":
                    factor = integer("factor", minimum=1)
                    count, node_rate = count * factor, node_rate * factor

                    def fn():
                        result = np.zeros(count, dtype=item.data.dtype)
                        result[::factor] = item.data
                        return result
                elif op == "gain":
                    value = _complex(take("value"))
                    if isinstance(value, complex):
                        kind = "complex"
                    fn = lambda: item.data * value
                elif op == "normalize_peak":
                    peak = number("peak", minimum=0)

                    def fn():
                        maximum = float(np.max(np.abs(item.data)))
                        if maximum <= 0:
                            raise FixtureSpecError("cannot normalize an all-zero input")
                        return item.data * (peak / maximum)
                elif op == "frequency_shift":
                    freq, phase = number("frequency_hz"), number("phase_rad", 0)
                    if abs(freq) >= node_rate / 2:
                        raise FixtureSpecError("frequency_shift exceeds signed Nyquist")
                    kind = "complex"
                    fn = lambda: (
                        item.data
                        * np.exp(
                            1j
                            * (2 * np.pi * freq * np.arange(count) / node_rate + phase)
                        )
                    )
                elif op == "delay":
                    delay, mode = number("samples", minimum=0), take("mode", "same")
                    if mode not in {"same", "full"}:
                        raise FixtureSpecError("delay mode must be same or full")
                    whole = math.floor(delay)
                    fraction = delay - whole
                    count += math.ceil(delay) if mode == "full" else 0

                    def fn():
                        # The two weighted copies interpolate against zero at each end.
                        result = np.zeros(count, dtype=item.data.dtype)
                        size = min(item.count, count - whole)
                        if size <= 0:
                            return result
                        result[whole : whole + size] = item.data[:size]
                        if fraction:
                            result[whole : whole + size] *= 1 - fraction
                            tail = min(size, count - whole - 1)
                            result[whole + 1 : whole + 1 + tail] += (
                                item.data[:tail] * fraction
                            )
                        return result
                else:
                    taps, mode = source("taps", {"taps", "real"}), take("mode", "full")
                    if not taps.count or taps.rate_hz not in {None, node_rate}:
                        raise FixtureSpecError(
                            "FIR needs nonempty taps at the input rate"
                        )
                    if mode not in {"full", "same", "valid"} or (
                        mode == "valid" and item.count < taps.count
                    ):
                        raise FixtureSpecError(
                            "invalid FIR mode or input shorter than taps"
                        )
                    count = (
                        item.count + taps.count - 1
                        if mode == "full"
                        else item.count
                        if mode == "same"
                        else item.count - taps.count + 1
                    )

                    def fn():
                        result = np.convolve(item.data, taps.data, "full")
                        return (
                            result[
                                (taps.count - 1) // 2 : (taps.count - 1) // 2 + count
                            ]
                            if mode == "same"
                            else result[taps.count - 1 : item.count]
                            if mode == "valid"
                            else result
                        )
        elif op == "rrc":
            sps, alpha, count = (
                integer("sps", minimum=1),
                number("alpha", minimum=0),
                integer("num_taps", minimum=3),
            )
            gain = number("gain", 1, minimum=0)
            if alpha > 1 or count % 2 != 1:
                raise FixtureSpecError("RRC alpha must be in [0,1] and num_taps odd")
            kind, node_rate = "taps", rate

            def fn():
                from gnuradio.filter import firdes

                if alpha == 0:
                    taps = np.sinc((np.arange(count) - count // 2) / sps)
                    return taps * (gain / taps.sum())
                return np.asarray(
                    firdes.root_raised_cosine(gain, rate, rate / sps, alpha, count),
                    dtype=np.float64,
                )

        if args:
            raise FixtureSpecError(f"unknown {op} arguments: {', '.join(sorted(args))}")
        if work + count * WIDTHS[kind] > MAX_WORKING_BYTES:
            raise FixtureSpecError(
                "fixture exceeds working-memory budget", code="FIXTURE_RESOURCE_LIMIT"
            )
        data = None
        if materialize:
            with np.errstate(all="raise"):
                data = fn()
            if len(data) != count or not np.all(np.isfinite(data)):
                raise FixtureSpecError(
                    "operator output violates its inferred length or finite-value contract"
                )
        return identity, Array(kind, count, node_rate, data, layout)
    except (
        ValueError,
        TypeError,
        KeyError,
        OverflowError,
        FloatingPointError,
    ) as error:
        if isinstance(error, FixtureSpecError):
            error.details.setdefault("node_id", identity)
            raise
        raise FixtureSpecError(f"{identity}: {error}", node_id=identity) from error


def evaluate(spec, *, materialize=False):
    if not isinstance(spec, dict) or set(spec) - {
        "asset_id",
        "sample_format",
        "sample_rate_hz",
        "seed",
        "nodes",
        "output",
        "references",
    }:
        raise FixtureSpecError(
            "fixture must contain only engine spec fields; legacy waveform fixtures are unsupported"
        )
    if not isinstance(spec.get("asset_id"), str) or not spec["asset_id"]:
        raise FixtureSpecError("fixture asset_id is required")
    encoding = spec.get("sample_format")
    if encoding not in FORMATS:
        raise FixtureSpecError("unsupported fixture sample_format")
    rate = _number(spec.get("sample_rate_hz"), "sample_rate_hz", minimum=1)
    if encoding == "wav_pcm16" and (not float(rate).is_integer() or rate > 4294967295):
        raise FixtureSpecError("WAV sample_rate_hz must be a positive uint32 integer")
    seed = _number(spec.get("seed", 0), "seed", minimum=0, integer=True)
    if seed > 2**32 - 1:
        raise FixtureSpecError("seed must fit uint32")
    declarations = spec.get("nodes")
    if not isinstance(declarations, list) or not 1 <= len(declarations) <= MAX_NODES:
        raise FixtureSpecError(f"fixture needs 1..{MAX_NODES} nodes")
    nodes, work = {}, 0
    for declaration in declarations:
        identity, value = _evaluate_node(
            declaration, nodes, rate, seed, materialize, work
        )
        nodes[identity] = value
        work += value.count * WIDTHS[value.kind]
    output = spec.get("output")
    if not isinstance(output, str) or output not in nodes:
        raise FixtureSpecError("output must name a fixture node")
    result = nodes[output]
    if (
        result.kind not in {"real", "complex"}
        or result.count < 1
        or result.rate_hz != rate
    ):
        raise FixtureSpecError(
            "output must be nonempty numeric samples at sample_rate_hz"
        )
    if encoding != "cf32_le" and result.kind != "real":
        raise FixtureSpecError("real file encoding requires real samples")
    output_bytes = result.count * FORMATS[encoding] + (
        44 if encoding == "wav_pcm16" else 0
    )
    if output_bytes > MAX_OUTPUT_BYTES:
        raise FixtureSpecError(
            "fixture exceeds output-byte budget", code="FIXTURE_RESOURCE_LIMIT"
        )
    references = spec.get("references", [])
    if (
        not isinstance(references, list)
        or any(not isinstance(k, str) or k not in nodes for k in references)
        or len(set(references)) != len(references)
    ):
        raise FixtureSpecError("references must name unique declared nodes")
    if any(
        nodes[name].count * WIDTHS[nodes[name].kind] > MAX_OUTPUT_BYTES
        for name in references
    ):
        raise FixtureSpecError(
            "reference file exceeds output-byte budget", code="FIXTURE_RESOURCE_LIMIT"
        )
    return nodes, {
        "sample_format": encoding,
        "sample_rate_hz": rate,
        "sample_count": result.count,
        "channels": 1,
        "output_bytes": output_bytes,
        "working_bytes": work,
        "nodes": {k: v.metadata() for k, v in nodes.items()},
        "references": references,
    }


def infer(spec):
    return evaluate(spec)[1]


def _write_array(path, data, dtype):
    import numpy as np

    with path.open("wb") as stream:
        for start in range(0, len(data), 65536):
            chunk = np.asarray(data[start : start + 65536], dtype=dtype)
            if not np.all(np.isfinite(chunk)):
                raise FixtureSpecError("encoded fixture contains nonfinite samples")
            stream.write(chunk.tobytes())


def generate(spec, directory):
    """Trusted worker entry point. Its caller provides an isolated writable directory."""
    import numpy as np

    directory = Path(directory)
    nodes, metadata = evaluate(spec, materialize=True)
    encoding = spec["sample_format"]
    signal = nodes[spec["output"]].data
    suffix = {"cf32_le": "cf32", "f32_le": "f32", "wav_pcm16": "wav"}[encoding]
    path = directory / f"signal.{suffix}"
    if encoding == "wav_pcm16":
        with wave.open(str(path), "wb") as writer:
            writer.setnchannels(1)
            writer.setsampwidth(2)
            writer.setframerate(int(spec["sample_rate_hz"]))
            for start in range(0, len(signal), 65536):
                writer.writeframes(
                    np.clip(
                        np.rint(signal[start : start + 65536] * 32768), -32768, 32767
                    )
                    .astype("<i2")
                    .tobytes()
                )
    else:
        _write_array(path, signal, "<c8" if encoding == "cf32_le" else "<f4")

    def record(file):
        digest = hashlib.sha256()
        with file.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return {
            "path": str(file.relative_to(directory)),
            "bytes": file.stat().st_size,
            "sha256": digest.hexdigest(),
        }

    references = {}
    if metadata["references"]:
        (directory / "references").mkdir(exist_ok=True)
    for name in metadata["references"]:
        item = nodes[name]
        ref = directory / "references" / f"{name}.bin"
        _write_array(ref, item.data, DTYPES[item.kind])
        references[name] = {**record(ref), **item.metadata()}
    manifest = {
        "engine": fingerprint(),
        "spec_sha256": hashlib.sha256(canonical(spec)).hexdigest(),
        "signal": {
            **record(path),
            **{k: v for k, v in metadata.items() if k not in {"nodes", "references"}},
        },
        "references": references,
        "nodes": metadata["nodes"],
    }
    (directory / "manifest.json").write_bytes(canonical(manifest) + b"\n")
    return manifest


if __name__ == "__main__":
    try:
        generate(json.loads(Path(sys.argv[1]).read_text()), Path.cwd())
    except Exception as error:
        Path("failure.json").write_bytes(
            canonical({"error": type(error).__name__, "message": str(error)}) + b"\n"
        )
        raise
