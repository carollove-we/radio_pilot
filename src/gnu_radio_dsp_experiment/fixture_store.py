"""Materialization receipts for approved declarative fixtures."""

import hashlib
from pathlib import Path

from gnu_radio_artifacts.sandbox import isolated_command
from gnu_radio_flowgraph_ir.paths import project_python
from gnu_radio_validation import file_digest, read_json

from .fixture_engine import GENERATION_TIMEOUT, canonical, fingerprint, infer
from .runtime import ExperimentRunner

run_worker = ExperimentRunner.command


def verify(folder: Path, spec):
    expected = infer(spec)
    receipt = read_json(folder / "manifest.json")
    if (
        receipt.get("engine") != fingerprint()
        or receipt.get("spec_sha256") != hashlib.sha256(canonical(spec)).hexdigest()
    ):
        raise ValueError(
            "fixture materialization differs from its approved spec/engine"
        )
    signal = receipt.get("signal", {})
    if any(
        signal.get(k) != v
        for k, v in expected.items()
        if k not in {"nodes", "references"}
    ):
        raise ValueError(
            "fixture materialization metadata differs from the declaration"
        )
    if receipt.get("nodes") != expected["nodes"] or set(
        receipt.get("references", {})
    ) != set(expected["references"]):
        raise ValueError("fixture reference declarations were modified")
    suffix = {"cf32_le": "cf32", "f32_le": "f32", "wav_pcm16": "wav"}[
        spec["sample_format"]
    ]
    if signal.get("path") != f"signal.{suffix}":
        raise ValueError("fixture signal path differs from its encoding")
    files = [signal]
    for name, reference in receipt["references"].items():
        if reference.get("path") != f"references/{name}.bin" or any(
            reference.get(k) != v for k, v in expected["nodes"][name].items()
        ):
            raise ValueError("fixture reference metadata was modified")
        files.append(reference)
    for record in files:
        path = folder / record["path"]
        if path.is_symlink() or path.resolve() != path.absolute() or not path.is_file():
            raise ValueError("fixture file is missing or symlinked")
        if (
            path.stat().st_size != record["bytes"]
            or file_digest(path) != record["sha256"]
        ):
            raise ValueError("generated DSP fixture missing or modified")
    if signal["bytes"] != expected["output_bytes"]:
        raise ValueError("fixture file size differs from the inferred length")
    return receipt


def materialize(folder: Path, spec):
    infer(spec)
    if folder.resolve() != folder.absolute() or any(
        path.is_symlink() for path in folder.rglob("*")
    ):
        raise ValueError("fixture directory must not contain symlinks")
    if (folder / "manifest.json").exists():
        return verify(folder, spec)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "failure.json").unlink(missing_ok=True)
    (folder / "spec.json").write_bytes(canonical(spec) + b"\n")
    engine_file = Path(__file__).with_name("fixture_engine.py")
    command = isolated_command(
        [project_python(), str(engine_file), "spec.json"],
        folder,
        readonly=(engine_file,),
    )
    result = run_worker(command, folder, GENERATION_TIMEOUT)
    (folder / "stdout.log").write_text(result["stdout"])
    (folder / "stderr.log").write_text(result["stderr"])
    (folder / "generation.json").write_bytes(canonical(result) + b"\n")
    if result["timed_out"] or result["exit_code"] != 0:
        error = ValueError(
            "fixture generation failed: "
            + (result["stderr"] or result["stdout"])[-2000:]
        )
        failure = (
            read_json(folder / "failure.json")
            if (folder / "failure.json").is_file()
            else {}
        )
        error.details = {
            "code": "FIXTURE_GENERATION_FAILED",
            "diagnostic_directory": str(folder),
            "failure_owner": "analyst"
            if failure.get("error") == "FixtureSpecError"
            else "environment",
            "timed_out": result["timed_out"],
        }
        raise error
    try:
        return verify(folder, spec)
    except (OSError, ValueError):
        (folder / "manifest.json").unlink(missing_ok=True)
        raise


def captures(folder: Path, spec):
    receipt = verify(folder, spec)
    asset = spec["asset_id"]
    result = [
        {
            "asset_id": f"fixture:{asset}",
            "path": str(folder / receipt["signal"]["path"]),
            "format": spec["sample_format"],
            "metadata": {
                k: receipt["signal"][k]
                for k in ("sample_rate_hz", "sample_count", "channels")
            },
        }
    ]
    for name, ref in receipt["references"].items():
        result.append(
            {
                "asset_id": f"fixture:{asset}:{name}",
                "path": str(folder / ref["path"]),
                "format": "raw",
                "metadata": {
                    k: v for k, v in ref.items() if k not in {"path", "sha256", "bytes"}
                },
            }
        )
    return result
