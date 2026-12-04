"""Observe IR destinations in place; never redirect, copy or publish outputs."""

import json
import math
import stat
import wave

from gnu_radio_dsp_experiment.observations import InvalidOutputData, measure
from gnu_radio_flowgraph_ir.file_formats import encodings
from gnu_radio_flowgraph_ir.paths import absolute_path
from gnu_radio_validation import file_digest

MAX_INLINE_BYTES = 8_192
PREVIEW_BYTES = 2_048
MAX_JSON_SUMMARY_BYTES = 262_144
MAX_JSON_SUMMARY_KEYS = 32
MAX_JSON_SUMMARY_KEY_CHARS = 64
_TEXT_FORMATS = {"csv", "txt", "text", "tsv"}


def _json_summary(value):
    if isinstance(value, dict):
        keys = list(value.keys())
        return {
            "type": "object",
            "key_count": len(keys),
            "keys": [key[:MAX_JSON_SUMMARY_KEY_CHARS] for key in keys[:MAX_JSON_SUMMARY_KEYS]],
        }
    if isinstance(value, list):
        return {"type": "array", "length": len(value)}
    return {"type": type(value).__name__}


def _reject_json_number(token):
    raise InvalidOutputData(f"non-finite JSON number: {token[:64]}")


def _finite_json_float(token):
    value = float(token)
    if not math.isfinite(value):
        _reject_json_number(token)
    return value


def _validate_json_strings(value):
    if isinstance(value, str):
        value.encode("utf-8")
    elif isinstance(value, dict):
        for key, item in value.items():
            _validate_json_strings(key)
            _validate_json_strings(item)
    elif isinstance(value, list):
        for item in value:
            _validate_json_strings(item)


def _read_preview_json(path, size):
    with path.open("rb") as stream:
        raw = stream.read(size + 1)
    if len(raw) != size:
        raise ValueError("output changed before preview")
    parsed = json.loads(raw.decode("utf-8"))
    # Python accepts non-finite numbers and lone surrogates that the Web
    # JSON response cannot serialize. Keep those bytes out of the run report.
    json.dumps(parsed, allow_nan=False, ensure_ascii=False).encode("utf-8")
    return parsed


def _observe_content(path, state, encoding):
    """Return bounded inline content or preview for updated JSON/text outputs."""
    if state["bytes"] == 0:
        return {}
    suffix = path.suffix.lower()
    is_json = "json" in encoding or suffix == ".json"
    text_format = next((fmt for fmt in sorted(encoding) if fmt in _TEXT_FORMATS), None)
    if text_format is None and suffix in {".csv", ".txt", ".tsv"}:
        text_format = suffix.lstrip(".")
    if not is_json and text_format is None:
        return {}
    if is_json:
        if state["bytes"] <= MAX_INLINE_BYTES:
            try:
                parsed = _read_preview_json(path, state["bytes"])
            except (ValueError, RecursionError):
                return {}
            return {
                "content": parsed,
                "content_format": "json",
                "content_truncated": False,
            }
        with path.open("rb") as stream:
            preview = stream.read(PREVIEW_BYTES).decode("utf-8", errors="replace")
        result = {
            "content_format": "json",
            "content_truncated": True,
            "content_preview": preview,
        }
        if state["bytes"] <= MAX_JSON_SUMMARY_BYTES:
            try:
                parsed = _read_preview_json(path, state["bytes"])
            except (ValueError, RecursionError):
                pass
            else:
                result["content_summary"] = _json_summary(parsed)
        return result
    limit = MAX_INLINE_BYTES if state["bytes"] <= MAX_INLINE_BYTES else PREVIEW_BYTES
    with path.open("rb") as stream:
        text = stream.read(limit).decode("utf-8", errors="replace")
    if state["bytes"] <= MAX_INLINE_BYTES:
        return {
            "content": text,
            "content_format": text_format,
            "content_truncated": False,
        }
    return {
        "content_format": text_format,
        "content_truncated": True,
        "content_preview": text,
    }


def _file_state(path):
    if path.resolve() != path:
        raise ValueError(f"run output must not be symlinked: {path}")
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"run output is not a regular, non-symlinked file: {path}")
    digest = file_digest(path)
    after = path.stat()
    if (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns) != (
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
        after.st_ctime_ns,
    ):
        raise ValueError(f"output changed during verification: {path}")
    return {
        "device": info.st_dev,
        "inode": info.st_ino,
        "bytes": info.st_size,
        "mtime_ns": info.st_mtime_ns,
        "ctime_ns": info.st_ctime_ns,
        "sha256": digest,
    }


def output_contracts(context):
    """Expose the declared contract and graph writer mode in confirmation."""
    ir = context.get("ir", {})
    assets = {asset["id"]: asset for asset in ir.get("assets", [])}
    variables = {v["id"]: v["value"] for v in ir.get("variables", [])}
    definitions = {b["id"]: b for b in context.get("index", {}).get("blocks", [])}
    result = []
    for item in context.get("outputs", []):
        asset = assets.get(item["asset_id"], {})
        metadata = asset.get("metadata", {})
        for key in ("min_bytes", "expected_bytes", "expected_frames", "channels"):
            if key in metadata and (
                type(metadata[key]) is not int
                or metadata[key] < (1 if key == "channels" else 0)
            ):
                raise ValueError(
                    f"output {item['asset_id']} {key} must be a nonnegative integer (channels must be positive)"
                )
        if "allow_empty" in metadata and type(metadata["allow_empty"]) is not bool:
            raise ValueError("output allow_empty must be a boolean")
        writers = []
        for node in ir.get("nodes", []):
            if not any(
                b.get("kind") == "asset_ref" and b["asset_id"] == item["asset_id"]
                for b in node.get("parameters", {}).values()
            ):
                continue
            mode = "graph_defined"
            if node["block_id"] in {"blocks_file_sink", "blocks_file_meta_sink"}:
                binding = node.get("parameters", {}).get("append", {})
                value = binding.get("value")
                if binding.get("kind") == "variable_ref":
                    value = variables.get(binding["variable_id"])
                if not binding:
                    value = next(
                        (
                            p.get("default")
                            for p in definitions.get(node["block_id"], {}).get(
                                "parameters", []
                            )
                            if p["id"] == "append"
                        ),
                        False,
                    )
                mode = (
                    "append"
                    if value in (True, "True")
                    else "overwrite"
                    if value in (False, "False")
                    else "graph_defined"
                )
            elif node["block_id"] == "blocks_wavfile_sink":
                mode = "overwrite"
            writers.append({"node_id": node["id"], "mode": mode})
        result.append(
            {
                **item,
                **{key: asset[key] for key in ("format", "metadata") if key in asset},
                "writers": writers,
            }
        )
    return result


class RunOutputs:
    def __init__(self, context):
        self.outputs = output_contracts(context)
        self.before = {
            item["asset_id"]: _file_state(absolute_path(item["path"]))
            for item in self.outputs
        }

    def collect(self):
        observed = []
        for item in self.outputs:
            path = absolute_path(item["path"])
            before = self.before[item["asset_id"]]
            value = {
                **item,
                "before": before,
                "exists": False,
                "updated": False,
                "status": "missing",
            }
            try:
                state = _file_state(path)
                if state is not None:
                    value.update(
                        exists=True,
                        bytes=state["bytes"],
                        sha256=state["sha256"],
                        updated=state != before,
                    )
                    encoding = encodings(item.get("format")) or set()
                    raw_encoding = next(
                        (name for name in ("cf32_le", "f32_le") if name in encoding),
                        None,
                    )
                    metrics, error = measure(path, raw_encoding=raw_encoding)
                    width = {"cf32_le": 8, "f32_le": 4}.get(raw_encoding)
                    if width:
                        metrics["measured_frames"] = metrics.get("frames", 0)
                        metrics["frames"] = state["bytes"] // (
                            width * item.get("metadata", {}).get("channels", 1)
                        )
                    value["metrics"] = metrics
                    if error:
                        value["measurement_error"] = error
                    value["status"] = "unchanged" if state == before else "valid"
                    if state != before:
                        reasons = self._incomplete(item, path, state, metrics, error)
                        if reasons:
                            value.update(status="incomplete", issues=reasons)
                        value.update(_observe_content(path, state, encoding))
                    after = path.stat()
                    if (
                        after.st_ino,
                        after.st_size,
                        after.st_mtime_ns,
                        after.st_ctime_ns,
                    ) != (
                        state["inode"],
                        state["bytes"],
                        state["mtime_ns"],
                        state["ctime_ns"],
                    ):
                        raise ValueError("output changed during measurement")
            except (OSError, ValueError) as error:
                value.update(status="invalid", error=str(error))
            observed.append(value)
        statuses = {item["status"] for item in observed}
        status = (
            "none"
            if not observed
            else "valid"
            if statuses == {"valid"}
            else "incomplete"
            if statuses & {"incomplete", "invalid"}
            else "missing"
        )
        return {
            "outputs": observed,
            "output_status": status,
            "missing_outputs": [
                item["asset_id"]
                for item in observed
                if item["status"] in {"missing", "unchanged"}
            ],
            "incomplete_outputs": [
                item["asset_id"]
                for item in observed
                if item["status"] in {"incomplete", "invalid"}
            ],
        }

    @staticmethod
    def _incomplete(item, path, state, metrics, measurement_error):
        metadata = item.get("metadata", {})
        reasons = []
        allow_empty = metadata.get(
            "allow_empty",
            metadata.get("expected_bytes") == 0 or metadata.get("expected_frames") == 0,
        )
        if (state["bytes"] == 0 or metrics.get("frames") == 0) and not allow_empty:
            reasons.append("empty output is not allowed by the output contract")
        if measurement_error:
            reasons.append("file measurement failed: " + measurement_error)
        for key, actual in (
            ("expected_bytes", state["bytes"]),
            ("expected_frames", metrics.get("frames")),
        ):
            if key in metadata and actual != metadata[key]:
                reasons.append(f"{key}: expected {metadata[key]}, observed {actual}")
        if state["bytes"] < metadata.get("min_bytes", 0):
            reasons.append("file is shorter than min_bytes")
        encoding = encodings(item.get("format")) or set()
        width = 8 if "cf32_le" in encoding else 4 if "f32_le" in encoding else None
        if width and state["bytes"] % (width * metadata.get("channels", 1)):
            reasons.append("partial raw sample/frame at end of file")
        if "json" in encoding or path.suffix.lower() == ".json":
            try:
                with path.open(encoding="utf-8") as stream:
                    value = json.load(
                        stream,
                        parse_constant=_reject_json_number,
                        parse_float=_finite_json_float,
                    )
                _validate_json_strings(value)
            except InvalidOutputData:
                raise
            except UnicodeEncodeError as error:
                raise InvalidOutputData(
                    "JSON contains an unpaired Unicode surrogate"
                ) from error
            except (ValueError, RecursionError) as error:
                reasons.append("invalid JSON: " + str(error))
        if any(name.startswith("wav_") for name in encoding):
            try:
                with wave.open(str(path), "rb") as stream:
                    expected = (
                        stream.getnframes()
                        * stream.getnchannels()
                        * stream.getsampwidth()
                    )
                    size = 0
                    while block := stream.readframes(65536):
                        size += len(block)
                    if size != expected:
                        reasons.append("WAV payload is shorter than its header")
                    for key, actual in (
                        ("sample_rate_hz", stream.getframerate()),
                        ("channels", stream.getnchannels()),
                    ):
                        if key in metadata and metadata[key] != actual:
                            reasons.append(key + " differs from the output contract")
            except (OSError, ValueError, EOFError, wave.Error) as error:
                reasons.append("invalid WAV: " + str(error))
        return reasons
