"""Capabilities and deterministic verification for generated input assets."""

import io
import math
import wave

from gnu_radio_flowgraph_ir.file_formats import input_contracts

from .burst import CONTRACT as BURST_CONTRACT

CAPABILITIES = {
    "f32_le": {"waveforms": ["real_cosine"], "channels": 1},
    "cf32_le": {
        "waveforms": ["real_cosine", "complex_exponential", "complex_multitone_burst"],
        "channels": 1,
    },
    "wav_pcm16": {
        "waveforms": ["real_cosine"],
        "channels": 1,
        "quantization": "round(value*32768), clipped to [-32768,32767], little-endian signed PCM16",
    },
}


class FixtureError(ValueError):
    def __init__(self, message, contract):
        super().__init__(message)
        code = {
            "unsupported_encoding": "FIXTURE_ENCODING_UNSUPPORTED",
            "encoding_unspecified": "FIXTURE_ENCODING_UNSPECIFIED",
            "format_conflict": "FIXTURE_FORMAT_CONFLICT",
            "unsupported_metadata": "FIXTURE_METADATA_UNSUPPORTED",
        }.get(contract["status"], "FIXTURE_INPUT_INCOMPATIBLE")
        self.details = {"code": code, "input_contract": contract}


def contracts(graph, ports):
    result = input_contracts(graph, ports)
    for item in result:
        choices = {name: CAPABILITIES[name] for name in item["allowed_encodings"]}
        channels = item.get("channels", 1)
        rate = item.get("sample_rate_hz")
        choices = {
            name: definition
            for name, definition in choices.items()
            if channels == definition["channels"]
            and (
                name != "wav_pcm16"
                or rate is None
                or (float(rate).is_integer() and rate <= 4294967295)
            )
        }
        item["allowed_encodings"] = list(choices)
        item["generators"] = choices
        if not choices and item["status"] == "ready":
            item["status"] = "unsupported_metadata"
        if len(choices) == 1:
            item["default_encoding"] = next(iter(choices))
        if "cf32_le" in choices:
            item["burst_example"] = BURST_CONTRACT
    return result


def validate(fixtures, graph, ports):
    by_asset = {item["asset_id"]: item for item in contracts(graph, ports)}
    for fixture in fixtures:
        contract = by_asset[fixture["asset_id"]]
        encoding = fixture["sample_format"]
        if encoding != "cf32_le" and fixture["offset_imag"] != 0:
            raise FixtureError(
                "real fixtures cannot represent an imaginary offset", contract
            )
        if encoding not in contract["allowed_encodings"]:
            raise FixtureError(
                f"fixture {fixture['asset_id']} encoding {encoding} is incompatible with its asset and readers; "
                f"allowed_encodings={contract['allowed_encodings']}",
                contract,
            )
        if fixture["waveform"] not in contract["generators"][encoding]["waveforms"]:
            raise FixtureError(
                f"fixture {fixture['asset_id']} waveform requires another encoding",
                contract,
            )
        rate = contract.get("sample_rate_hz")
        if rate is not None and fixture["sample_rate_hz"] != rate:
            raise FixtureError(
                f"fixture {fixture['asset_id']} sample rate must be {rate} Hz", contract
            )
        if (
            encoding == "wav_pcm16"
            and not float(fixture["sample_rate_hz"]).is_integer()
        ):
            raise FixtureError("WAV sample_rate_hz must be an integer", contract)


def wav_bytes(samples, rate):
    if (
        not math.isfinite(rate)
        or not 0 < rate <= 4294967295
        or not float(rate).is_integer()
    ):
        raise ValueError("WAV sample_rate_hz must be a positive integer")
    output = io.BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(int(rate))
        stream.writeframes(samples)
    return output.getvalue()


def verify_file(path, fixture):
    count = fixture["sample_count"]
    if fixture["sample_format"] == "wav_pcm16":
        with wave.open(str(path), "rb") as stream:
            observed = (
                stream.getframerate(),
                stream.getnchannels(),
                stream.getsampwidth(),
                stream.getnframes(),
            )
            if (
                observed != (fixture["sample_rate_hz"], 1, 2, count)
                or len(stream.readframes(count)) != count * 2
            ):
                raise ValueError(
                    "WAV fixture header or PCM payload differs from its contract"
                )
    else:
        width = 8 if fixture["sample_format"] == "cf32_le" else 4
        if path.stat().st_size != count * width:
            raise ValueError(
                "raw fixture length differs from its encoding and sample count"
            )
