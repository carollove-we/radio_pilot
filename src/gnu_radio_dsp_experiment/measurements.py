"""Frozen, Analyst-authored measurements with a typed JSON result contract.

This module does not choose DSP metrics or interpret particular GNU Radio blocks.
The experiment review approves the supplied measurement method before execution.
"""

# Artifact contract validation consistently reports malformed documents as ValueError.
# ruff: noqa: TRY004

from __future__ import annotations

import hashlib
import json
import math
import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

VALUE_TYPES = frozenset(
    {"number", "integer", "boolean", "string", "array", "object", "null"}
)
MAX_SOURCE_BYTES = 128 * 1024
MAX_RESULT_BYTES = 4 * 1024 * 1024

# The wrapper chooses no measurements: the reviewed source supplies measure().
_WORKER = """import json, runpy, sys
captures = json.load(sys.stdin)
namespace = runpy.run_path(sys.argv[1], run_name="__measurement_program__")
measure = namespace.get("measure")
if not callable(measure):
    raise ValueError("measurement source must define callable measure(captures)")
result = measure(captures)
sys.stdout.write(json.dumps(result, allow_nan=False, ensure_ascii=False))
sys.stdout.write("\\n")
"""


def _json_bytes(value: Any) -> bytes:
    return (
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")


def _digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _valid_json(value: Any) -> bool:
    if value is None or isinstance(value, (bool, str)):
        return True
    if isinstance(value, int):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, list):
        return all(_valid_json(item) for item in value)
    if isinstance(value, dict):
        return all(
            isinstance(key, str) and _valid_json(item) for key, item in value.items()
        )
    return False


def _matches_type(value: Any, value_type: str) -> bool:
    if not isinstance(value_type, str) or not _valid_json(value):
        return False
    if value_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if value_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    return {
        "boolean": isinstance(value, bool),
        "string": isinstance(value, str),
        "array": isinstance(value, list),
        "object": isinstance(value, dict),
        "null": value is None,
    }.get(value_type, False)


def _tolerance(value: Any) -> bool:
    try:
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            and value >= 0
        )
    except OverflowError:
        return False


def _contract(program: dict[str, Any]) -> dict[str, dict[str, str]]:
    outputs = program.get("outputs")
    if not isinstance(outputs, list) or not 1 <= len(outputs) <= 256:
        raise ValueError("measurement outputs must contain 1 to 256 asset contracts")
    result: dict[str, dict[str, str]] = {}
    for output in outputs:
        if not isinstance(output, dict):
            raise ValueError("measurement output contract must be an object")
        asset_id = output.get("asset_id")
        if not isinstance(asset_id, str) or not asset_id or len(asset_id) > 256:
            raise ValueError("measurement asset_id must be a nonempty string")
        if asset_id in result:
            raise ValueError("duplicate measurement asset_id")
        metrics = output.get("metrics")
        if not isinstance(metrics, list) or not 1 <= len(metrics) <= 1000:
            raise ValueError("each measurement output needs 1 to 1000 metrics")
        types: dict[str, str] = {}
        for metric in metrics:
            if not isinstance(metric, dict):
                raise ValueError("measurement metric contract must be an object")
            name, value_type = metric.get("name"), metric.get("value_type")
            if not isinstance(name, str) or not name or len(name) > 256:
                raise ValueError("measurement metric name must be a nonempty string")
            if name in types:
                raise ValueError("duplicate measurement metric name")
            if not isinstance(value_type, str) or value_type not in VALUE_TYPES:
                raise ValueError("unsupported measurement value_type")
            types[name] = value_type
        result[asset_id] = types
    return result


def validate_measurement_program(plan: dict[str, Any]) -> None:
    """Validate an optional program and its prediction/result type contract."""
    program = plan.get("measurement_program")
    if program is None:
        return
    if not isinstance(program, dict) or program.get("language") != "python":
        raise ValueError("measurement_program requires language='python'")
    source = program.get("source")
    if (
        not isinstance(source, str)
        or not 1 <= len(source.encode("utf-8")) <= MAX_SOURCE_BYTES
    ):
        raise ValueError("measurement source must contain 1 to 131072 UTF-8 bytes")
    try:
        compile(source, "measurement-source.py", "exec")
    except (SyntaxError, ValueError) as error:
        raise ValueError(f"invalid measurement Python source: {error}") from error
    timeout = program.get("timeout_seconds", 10)
    if (
        not isinstance(timeout, (int, float))
        or isinstance(timeout, bool)
        or not 1 <= timeout <= 120
        or not math.isfinite(timeout)
    ):
        raise ValueError("measurement timeout must be between 1 and 120 seconds")
    contract = _contract(program)
    for prediction in plan.get("predictions", []):
        if not isinstance(prediction, dict):
            raise ValueError("measurement prediction must be an object")
        value_type = contract.get(prediction.get("asset_id"), {}).get(
            prediction.get("metric")
        )
        if value_type is None:
            raise ValueError(
                "prediction is absent from the measurement output contract"
            )
        if prediction.get("value_type", value_type) != value_type:
            raise ValueError(
                "prediction value_type differs from the measurement contract"
            )
        if "expected" in prediction:
            if not _matches_type(prediction["expected"], value_type):
                raise ValueError("prediction expected value does not match value_type")
        elif (
            value_type not in {"number", "integer"}
            or not _matches_type(prediction.get("minimum"), "number")
            or not _matches_type(prediction.get("maximum"), "number")
            or prediction["minimum"] > prediction["maximum"]
        ):
            raise ValueError("prediction needs expected or a valid numeric interval")
        if not all(
            _tolerance(prediction.get(name, 0))
            for name in ("abs_tolerance", "rel_tolerance")
        ):
            raise ValueError("prediction tolerances must be finite nonnegative numbers")


def _compare(expected: Any, observed: Any, absolute: float, relative: float) -> bool:
    if isinstance(expected, bool) or expected is None or isinstance(expected, str):
        return type(expected) is type(observed) and expected == observed
    if isinstance(expected, (int, float)):
        if not isinstance(observed, (int, float)) or isinstance(observed, bool):
            return False
        if expected == observed:
            return True
        try:
            return math.isclose(expected, observed, abs_tol=absolute, rel_tol=relative)
        except OverflowError:
            return False
    if isinstance(expected, list):
        return (
            isinstance(observed, list)
            and len(expected) == len(observed)
            and all(
                _compare(left, right, absolute, relative)
                for left, right in zip(expected, observed)
            )
        )
    if isinstance(expected, dict):
        return (
            isinstance(observed, dict)
            and expected.keys() == observed.keys()
            and all(
                _compare(value, observed[key], absolute, relative)
                for key, value in expected.items()
            )
        )
    return False


def prediction_check(prediction: dict[str, Any], observed: Any) -> bool:
    """Compare arbitrary JSON observations, retaining old scalar interval support."""
    if not _valid_json(observed):
        return False
    value_type = prediction.get("value_type")
    if value_type is not None and not _matches_type(observed, value_type):
        return False
    if "expected" not in prediction:
        low, high = prediction.get("minimum"), prediction.get("maximum")
        return (
            _matches_type(observed, "number")
            and _matches_type(low, "number")
            and _matches_type(high, "number")
            and low <= observed <= high
        )
    expected = prediction["expected"]
    if not _valid_json(expected) or (
        value_type is not None and not _matches_type(expected, value_type)
    ):
        return False
    absolute, relative = (
        prediction.get("abs_tolerance", 0),
        prediction.get("rel_tolerance", 0),
    )
    if not _tolerance(absolute) or not _tolerance(relative):
        return False
    return _compare(expected, observed, absolute, relative)


def _prediction_metadata(value: Any) -> bool:
    if isinstance(value, dict):
        return any(
            key in {"expected", "predictions"} or _prediction_metadata(item)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(_prediction_metadata(item) for item in value)
    return False


def _captures(captures: Any, workspace: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    if isinstance(captures, list):
        if not all(isinstance(item, dict) for item in captures):
            raise ValueError("capture entries must be objects")
        pairs = [(item.get("asset_id", item.get("id")), item) for item in captures]
    elif isinstance(captures, dict):
        pairs = list(captures.items())
    else:
        raise ValueError("captures must be an asset mapping or list")
    frozen, worker = {}, {}
    for asset_id, capture in pairs:
        if not isinstance(asset_id, str) or not asset_id or asset_id in frozen:
            raise ValueError("capture IDs must be unique nonempty strings")
        if not isinstance(capture, dict) or not isinstance(
            capture.get("path"), (str, Path)
        ):
            raise ValueError("capture requires an actual output file path")
        supplied = Path(capture["path"])
        path = (
            workspace / supplied if not supplied.is_absolute() else supplied
        ).resolve()
        if not path.is_file():
            raise ValueError(f"measurement capture is missing: {asset_id}")
        try:
            logical_path = str(path.relative_to(workspace))
        except ValueError:
            logical_path = str(path)
        metadata = capture.get("metadata", {})
        if (
            not isinstance(metadata, dict)
            or not _valid_json(metadata)
            or _prediction_metadata(metadata)
        ):
            raise ValueError(
                "capture metadata must be JSON observations without predictions"
            )
        capture_format = capture.get(
            "format", capture.get("sample_format", path.suffix.lstrip("."))
        )
        if not isinstance(capture_format, str):
            raise ValueError("capture format must be a string")
        frozen[asset_id] = {
            "path": logical_path,
            "format": capture_format,
            "metadata": metadata,
            "sha256": _file_digest(path),
        }
        worker[asset_id] = {
            "path": str(path),
            "format": capture_format,
            "metadata": metadata,
        }
    return frozen, worker


def _duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("measurement JSON contains duplicate keys")
        result[key] = value
    return result


def _results(value: Any, contract: dict[str, dict[str, str]]) -> dict[str, Any]:
    if not isinstance(value, dict) or value.keys() != contract.keys():
        raise ValueError(
            "measurement result does not contain exactly the declared assets"
        )
    for asset_id, metrics in value.items():
        if not isinstance(metrics, dict) or metrics.keys() != contract[asset_id].keys():
            raise ValueError(
                f"measurement result has missing or undeclared metrics: {asset_id}"
            )
        for name, observation in metrics.items():
            if not _matches_type(observation, contract[asset_id][name]):
                raise ValueError(
                    f"measurement result value_type mismatch or nonfinite value: {asset_id}.{name}"
                )
    return value


def _terminate_group(process: subprocess.Popen) -> None:
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass
    # Also reap descendants left behind after the measurement parent exits.
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()


def measure_program(
    plan: dict[str, Any], captures: Any, workspace: Path
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run a frozen program once; failures return empty metrics plus diagnostic evidence.

    Evidence paths are relative to workspace so a staged simulation directory can
    be renamed after execution. Captures passed to measure() contain no predictions.
    """
    validate_measurement_program(plan)
    program = plan.get("measurement_program")
    if program is None:
        raise ValueError("measure_program requires a measurement_program")
    workspace = Path(workspace).resolve()
    frozen, worker = _captures(captures, workspace)
    contract = _contract(program)
    if not contract.keys() <= frozen.keys():
        raise ValueError("measurement contract refers to an unavailable output capture")
    stdin = _json_bytes(worker)
    if len(stdin) > 1024 * 1024:
        raise ValueError("measurement capture metadata exceeds 1 MiB")
    folder = workspace / "measurement" / uuid.uuid4().hex
    folder.mkdir(parents=True, exist_ok=False)
    source_path, wrapper_path = folder / "source.py", folder / "worker.py"
    source_path.write_text(program["source"], encoding="utf-8")
    wrapper_path.write_text(_WORKER, encoding="utf-8")
    (folder / "captures.json").write_bytes(_json_bytes(frozen))
    out_path, err_path, result_path = (
        folder / "stdout.log",
        folder / "stderr.log",
        folder / "results.json",
    )
    env = {
        name: os.environ[name]
        for name in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR")
        if name in os.environ
    }
    env.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1"})
    started, timed_out, exit_code, error = time.monotonic(), False, None, None
    with out_path.open("wb") as out, err_path.open("wb") as err:
        try:
            process = subprocess.Popen(
                [sys.executable, str(wrapper_path), str(source_path)],
                cwd=workspace,
                env=env,
                stdin=subprocess.PIPE,
                stdout=out,
                stderr=err,
                start_new_session=True,
            )
            try:
                process.communicate(stdin, timeout=program.get("timeout_seconds", 10))
            except subprocess.TimeoutExpired:
                timed_out = True
                error = "measurement program timed out"
            finally:
                _terminate_group(process)
            exit_code = process.returncode
        except OSError as failure:
            error = f"measurement process could not start: {failure}"
    metrics: dict[str, Any] = {}
    if error is None and exit_code != 0:
        with err_path.open("rb") as stream:
            detail = stream.read(2000).decode("utf-8", "replace").strip()
        error = f"measurement program failed with exit code {exit_code}: {detail}"
    if error is None:
        try:
            if out_path.stat().st_size > MAX_RESULT_BYTES:
                raise ValueError("measurement JSON exceeds 4 MiB")
            parsed = json.loads(
                out_path.read_text(encoding="utf-8"), object_pairs_hook=_duplicate_keys
            )
            metrics = _results(parsed, contract)
            if _captures(captures, workspace)[0] != frozen:
                raise ValueError("measurement changed an output capture")
            if source_path.read_text(encoding="utf-8") != program["source"]:
                raise ValueError("measurement changed its frozen source")
        except (OSError, UnicodeError, ValueError, RecursionError) as failure:
            error = f"measurement output rejected: {failure}"
            metrics = {}
    result_path.write_bytes(_json_bytes(metrics))
    evidence = {
        "version": "analyst-measurement/v1",
        "status": "failed" if error else "passed",
        "program_sha256": _digest(_json_bytes(program)),
        "source_sha256": _digest(program["source"].encode("utf-8")),
        "worker_sha256": _digest(_WORKER.encode("utf-8")),
        "captures_sha256": _digest(_json_bytes(frozen)),
        "outputs_sha256": _file_digest(result_path),
        "source_path": str(source_path.relative_to(workspace)),
        "worker_path": str(wrapper_path.relative_to(workspace)),
        "captures_path": str((folder / "captures.json").relative_to(workspace)),
        "outputs_path": str(result_path.relative_to(workspace)),
        "stdout_path": str(out_path.relative_to(workspace)),
        "stderr_path": str(err_path.relative_to(workspace)),
        "stdout_sha256": _file_digest(out_path),
        "stderr_sha256": _file_digest(err_path),
        "python_executable": sys.executable,
        "execution_mode": "host_direct",
        "exit_code": exit_code,
        "timed_out": timed_out,
        "elapsed_seconds": time.monotonic() - started,
    }
    if error:
        evidence["error"] = error
    (folder / "evidence.json").write_bytes(_json_bytes(evidence))
    return metrics, evidence


def verify_measurement_evidence(
    plan: dict[str, Any], captures: Any, workspace: Path, evidence: dict[str, Any]
) -> dict[str, Any]:
    """Check frozen success/failure evidence and observations without rerunning code."""
    validate_measurement_program(plan)
    program = plan.get("measurement_program")
    if program is None:
        raise ValueError("measurement evidence requires a measurement_program")
    workspace = Path(workspace).resolve()
    if evidence.get("version") != "analyst-measurement/v1":
        raise ValueError("unsupported measurement evidence version")
    files: dict[str, Path] = {}
    for name in ("source", "worker", "captures", "outputs", "stdout", "stderr"):
        supplied = evidence.get(f"{name}_path")
        if not isinstance(supplied, str) or Path(supplied).is_absolute():
            raise ValueError("measurement evidence paths must be workspace relative")
        path = (workspace / supplied).resolve()
        if not path.is_relative_to(workspace / "measurement"):
            raise ValueError("measurement evidence path leaves its workspace")
        files[name] = path
        if _file_digest(path) != evidence.get(f"{name}_sha256"):
            raise ValueError(f"measurement {name} evidence was modified")
    if evidence.get("program_sha256") != _digest(_json_bytes(program)):
        raise ValueError("measurement program differs from the approved program")
    if evidence["source_sha256"] != _digest(program["source"].encode("utf-8")):
        raise ValueError("measurement source differs from the approved source")
    if evidence["worker_sha256"] != _digest(_WORKER.encode("utf-8")):
        raise ValueError("measurement worker differs from the trusted wrapper")
    if evidence["captures_sha256"] != _digest(
        _json_bytes(_captures(captures, workspace)[0])
    ):
        raise ValueError("measurement output captures or metadata were modified")
    if files["source"].parent != files["outputs"].parent:
        raise ValueError("measurement evidence combines different runs")
    frozen = json.loads(
        (files["source"].parent / "evidence.json").read_text(encoding="utf-8")
    )
    if frozen != evidence:
        raise ValueError("measurement runtime evidence was modified")
    if (
        evidence.get("python_executable") != sys.executable
        or evidence.get("execution_mode") != "host_direct"
    ):
        raise ValueError(
            "measurement runtime does not match the current Python environment"
        )
    metrics = json.loads(
        files["outputs"].read_text(encoding="utf-8"), object_pairs_hook=_duplicate_keys
    )
    if evidence.get("status") == "failed":
        if not evidence.get("error") or metrics != {}:
            raise ValueError(
                "failed measurement must retain an error and empty observations"
            )
        return {}
    if (
        evidence.get("status") != "passed"
        or evidence.get("exit_code") != 0
        or evidence.get("timed_out")
        or "error" in evidence
    ):
        raise ValueError("measurement runtime evidence is inconsistent")
    return _results(metrics, _contract(program))
