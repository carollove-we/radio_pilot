"""Declared file encodings and static fixture-engine compatibility checks."""

import wave

from gnu_radio_flowgraph_ir.file_formats import input_contracts

from .fixture_engine import FORMATS, infer


class FixtureError(ValueError):
    def __init__(self, message, contract):
        super().__init__(message)
        self.details = {
            "code": "FIXTURE_INPUT_INCOMPATIBLE",
            "input_contract": contract,
        }


def contracts(graph, ports):
    result = input_contracts(graph, ports)
    for item in result:
        rate = item.get("sample_rate_hz")
        choices = [
            name
            for name in item["allowed_encodings"]
            if name in FORMATS
            and item.get("channels", 1) == 1
            and (
                name != "wav_pcm16"
                or rate is None
                or (float(rate).is_integer() and rate <= 4294967295)
            )
        ]
        item["allowed_encodings"] = choices
        if not choices and item["status"] == "ready":
            item["status"] = "unsupported_metadata"
        if len(choices) == 1:
            item["default_encoding"] = choices[0]
    return result


def validate(fixtures, graph, ports):
    by_asset = {item["asset_id"]: item for item in contracts(graph, ports)}
    for fixture in fixtures:
        contract = by_asset[fixture["asset_id"]]
        if fixture["sample_format"] not in contract["allowed_encodings"]:
            raise FixtureError(
                f"fixture {fixture['asset_id']} encoding is incompatible; allowed_encodings={contract['allowed_encodings']}",
                contract,
            )
        inferred = infer(fixture)
        rate = contract.get("sample_rate_hz")
        if rate is not None and inferred["sample_rate_hz"] != rate:
            raise FixtureError(
                f"fixture {fixture['asset_id']} sample rate must be {rate} Hz", contract
            )


def verify_file(path, fixture):
    info = infer(fixture)
    if path.stat().st_size != info["output_bytes"]:
        raise ValueError("fixture file size differs from its declaration")
    if fixture["sample_format"] == "wav_pcm16":
        with wave.open(str(path), "rb") as stream:
            if (
                stream.getframerate(),
                stream.getnchannels(),
                stream.getsampwidth(),
                stream.getnframes(),
            ) != (fixture["sample_rate_hz"], 1, 2, info["sample_count"]):
                raise ValueError("WAV fixture header differs from its declaration")
