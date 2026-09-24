from __future__ import annotations

import hashlib
import json
import os
import resource
import shutil
import signal
import subprocess
import tempfile
import wave
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from gnu_radio_artifact_schema import validate_simulation_report
from gnu_radio_grc.emitter import GrcEmitter
from gnu_radio_review import ReviewerClearanceResolver
import yaml


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"expected JSON object: {path}")
    return value


def _report_id(report: dict[str, Any]) -> str:
    content = {key: value for key, value in report.items() if key != "report_id"}
    digest = hashlib.sha256(
        json.dumps(content, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]
    return f"simulation-report-{digest}"


def _semantic_grc(path: Path) -> dict[str, Any]:
    graph = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(graph, dict):
        raise ValueError(f"invalid GRC document: {path}")
    for block in [graph.get("options"), *graph.get("blocks", [])]:
        if isinstance(block, dict) and isinstance(block.get("states"), dict):
            # GRC's editor may save layout without changing the executable graph.
            block["states"].pop("coordinate", None)
            block["states"].pop("rotation", None)
    return graph


def _wav_metrics(path: Path) -> dict[str, Any]:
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
        result.update({
            "measured_frames": int(len(values)),
            "peak_amplitude": float(np.max(np.abs(values))),
            "rms_amplitude": float(np.sqrt(np.mean(values * values))),
            "mean_amplitude": float(np.mean(values)),
            "clipped_samples": int(np.count_nonzero(np.abs(samples) >= 32767)),
        })
        if len(values) >= 64:
            centered = values - np.mean(values)
            power = np.abs(np.fft.rfft(centered * np.hanning(len(centered))))
            power[0] = 0
            result["dominant_frequency_hz"] = float(
                np.fft.rfftfreq(len(centered), 1 / rate)[int(np.argmax(power))]
            )
        return result


class SimulationRunner:
    """Compile and run one exact clearance/GRC pair without changing either one.

    This first runtime backend supports finite file-to-file graphs whose declared
    outputs are under /tmp. Bubblewrap maps /tmp to a task-private directory,
    so even an existing host output is never overwritten.
    """

    MAX_INPUT_BYTES = 512 * 1024 * 1024
    MAX_OUTPUT_BYTES = 64 * 1024 * 1024
    VERSION = "simulation-runner/v2"

    def __init__(
        self,
        state_dir: Path,
        task_id: str,
        block_index: Path,
        environment: Path,
        timeout_seconds: int = 30,
    ):
        self.state_dir = Path(state_dir).resolve()
        self.task_id = task_id
        self.block_index = Path(block_index)
        self.environment = Path(environment)
        if self.state_dir.name != task_id:
            raise ValueError("state directory name does not match task ID")
        GrcEmitter._graph_id(task_id)
        if not 1 <= timeout_seconds <= 120:
            raise ValueError("timeout must be between 1 and 120 seconds")
        self.timeout_seconds = timeout_seconds

    def _prepare(self) -> dict[str, Any]:
        clearance = _json(self.state_dir / "reviewer-clearance.json")
        ir = ReviewerClearanceResolver().resolve_from_history(
            clearance,
            self.state_dir / "flowgraphs",
            self.state_dir / "reviews",
            _json(self.block_index),
            _json(self.environment),
        )
        ir_id = ir["artifact"]["ir_id"]
        grc = self.state_dir / "generated" / ir_id / f"{self.task_id}.grc"
        if not grc.is_file() or grc.is_symlink():
            raise ValueError(f"missing exact task GRC: {grc}")
        grc_hash = _sha256(grc)
        with tempfile.TemporaryDirectory(prefix="gra-grc-check-") as directory:
            expected = Path(directory) / f"{self.task_id}.grc"
            GrcEmitter().emit(ir, self.task_id, expected)
            if _semantic_grc(expected) != _semantic_grc(grc):
                raise ValueError("GRC executable content does not match the reviewer-cleared IR")

        if ir["hardware_binding"]["required"] or ir["hardware_binding"]["devices"]:
            raise ValueError("simulation runner refuses hardware-bound flowgraphs")
        block_records = {block["id"]: block for block in _json(self.block_index)["blocks"]}
        for node in ir["nodes"]:
            if block_records[node["block_id"]].get("semantics", {}).get("hardware_related"):
                raise ValueError(f"simulation runner refuses hardware block {node['block_id']}")
            for parameter in block_records[node["block_id"]]["parameters"]:
                if parameter.get("dtype") not in ("file_open", "file_save"):
                    continue
                binding = node["parameters"].get(parameter["id"])
                if not binding or binding.get("kind") != "asset_ref":
                    raise ValueError("file parameters must use declared asset references")

        inputs, outputs = [], []
        for asset in ir["assets"]:
            path = Path(asset["path"])
            if not path.is_absolute() or path.is_symlink() or path.resolve() != path:
                raise ValueError(f"asset path must be absolute and non-symlinked: {path}")
            if asset["direction"] == "input":
                if not path.is_file() or path.stat().st_size > self.MAX_INPUT_BYTES:
                    raise ValueError(f"input is missing, non-file, or too large: {path}")
                record = {"id": asset["id"], "path": str(path), "bytes": path.stat().st_size,
                          "sha256": _sha256(path)}
                if "sha256" in asset and asset["sha256"] != record["sha256"]:
                    raise ValueError(f"input hash differs from IR: {asset['id']}")
                inputs.append(record)
            else:
                if path == Path("/tmp") or Path("/tmp") not in path.parents:
                    raise ValueError("this offline runner requires output assets under /tmp")
                outputs.append({"id": asset["id"], "path": str(path)})
        if not inputs or not outputs:
            raise ValueError("this offline runner requires file input and output assets")
        paths = [entry["path"] for entry in inputs + outputs]
        if len(paths) != len(set(paths)):
            raise ValueError("input and output asset paths must be distinct")
        fingerprint = {
            "version": self.VERSION,
            "task_id": self.task_id,
            "clearance_id": clearance["artifact"]["clearance_id"],
            "flowgraph_ir_id": ir_id,
            "grc_sha256": grc_hash,
            "inputs": inputs,
            "outputs": outputs,
            "timeout_seconds": self.timeout_seconds,
        }
        run_id = "simulation-" + hashlib.sha256(
            json.dumps(fingerprint, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()[:16]
        return {"clearance": clearance, "ir": ir, "grc": grc, "inputs": inputs,
                "outputs": outputs, "grc_hash": grc_hash, "run_id": run_id}

    @staticmethod
    def _command(command: list[str], cwd: Path, timeout: int) -> dict[str, Any]:
        environment = {"PATH": "/usr/bin:/bin", "HOME": "/tmp", "TMPDIR": "/tmp",
                       "PYTHONDONTWRITEBYTECODE": "1", "LANG": "C.UTF-8"}
        def limits() -> None:
            resource.setrlimit(resource.RLIMIT_FSIZE,
                               (SimulationRunner.MAX_OUTPUT_BYTES,
                                SimulationRunner.MAX_OUTPUT_BYTES))
            resource.setrlimit(resource.RLIMIT_CPU, (timeout + 2, timeout + 2))
            resource.setrlimit(resource.RLIMIT_AS, (2 * 1024**3, 2 * 1024**3))

        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            process = subprocess.Popen(
                command, cwd=cwd, env=environment, preexec_fn=limits,
                stdout=stdout, stderr=stderr, start_new_session=True,
            )
            timed_out = False
            try:
                process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
            stdout.seek(0)
            stderr.seek(0)
            out = stdout.read(100_001)
            err = stderr.read(100_001)
            return {
                "exit_code": None if timed_out else process.returncode,
                "timed_out": timed_out,
                "stdout": out[:100_000].decode(errors="replace"),
                "stderr": err[:100_000].decode(errors="replace"),
                "log_truncated": len(out) > 100_000 or len(err) > 100_000,
            }

    def _sandbox_command(self, compiled: Path, private_tmp: Path, inputs: list[dict[str, Any]]) -> list[str]:
        if not shutil.which("bwrap"):
            raise RuntimeError("bubblewrap (bwrap) is required for isolated simulation")
        command = self._bubblewrap_base() + [
            "--bind", str(private_tmp), "/tmp", "--dir", "/work",
            "--ro-bind", str(compiled), "/work/flowgraph.py",
        ]
        directories: set[Path] = set()
        for item in inputs:
            path = Path(item["path"])
            if Path("/tmp") in path.parents:
                destination = private_tmp / path.relative_to("/tmp")
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, destination)
                if _sha256(destination) != item["sha256"]:
                    raise ValueError(f"input changed while copying into sandbox: {path}")
                continue
            for parent in path.parents:
                if parent == Path("/") or parent == Path("/work"):
                    break
                if any(parent == root or root in parent.parents for root in
                       (Path("/usr"), Path("/lib"), Path("/lib64"), Path("/etc"))):
                    continue
                directories.add(parent)
        for directory in sorted(directories, key=lambda item: (len(item.parts), str(item))):
            command += ["--dir", str(directory)]
        for item in inputs:
            path = Path(item["path"])
            if Path("/tmp") not in path.parents:
                command += ["--ro-bind", str(path), str(path)]
        command += ["--chdir", "/tmp", "/usr/bin/python3", "/work/flowgraph.py"]
        return command

    @staticmethod
    def _bubblewrap_base() -> list[str]:
        return [
            "bwrap", "--die-with-parent", "--unshare-net", "--unshare-pid",
            "--ro-bind", "/usr", "/usr", "--ro-bind", "/lib", "/lib",
            "--ro-bind", "/lib64", "/lib64", "--ro-bind", "/etc", "/etc",
            "--proc", "/proc", "--dev", "/dev",
        ]

    def _compile_command(self, grc: Path, compiled_dir: Path) -> list[str]:
        if not shutil.which("bwrap"):
            raise RuntimeError("bubblewrap (bwrap) is required for isolated compilation")
        return self._bubblewrap_base() + [
            "--tmpfs", "/tmp", "--dir", "/input",
            "--ro-bind", str(grc), "/input/flowgraph.grc",
            "--bind", str(compiled_dir), "/work", "--chdir", "/work",
            "/usr/bin/grcc", "-o", "/work", "/input/flowgraph.grc",
        ]

    def run(self) -> dict[str, Any]:
        context = self._prepare()
        destination = self.state_dir / "simulations" / context["ir"]["artifact"]["ir_id"] / context["run_id"]
        if (destination / "report.json").is_file():
            return self.get()
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".simulation-", dir=destination.parent) as directory:
            staging = Path(directory)
            compiled_dir = staging / "compiled"
            compiled_dir.mkdir()
            private_tmp = staging / "private-tmp"
            private_tmp.mkdir()
            for output in context["outputs"]:
                (private_tmp / Path(output["path"]).relative_to("/tmp")).parent.mkdir(
                    parents=True, exist_ok=True)
            compile_result = self._command(
                self._compile_command(context["grc"], compiled_dir), staging,
                self.timeout_seconds,
            )
            (staging / "compile.log").write_text(
                compile_result["stdout"] + compile_result["stderr"], encoding="utf-8"
            )
            compiled = compiled_dir / f"{self.task_id.replace('-', '_')}.py"
            execution = None
            outcome = "compile_timed_out" if compile_result["timed_out"] else "compile_failed"
            if compile_result["exit_code"] == 0 and compiled.is_file():
                if any(_sha256(Path(item["path"])) != item["sha256"] for item in context["inputs"]):
                    raise ValueError("input changed during compilation")
                execution = self._command(
                    self._sandbox_command(compiled, private_tmp, context["inputs"]),
                    staging, self.timeout_seconds,
                )
                (staging / "runtime.log").write_text(
                    execution["stdout"] + execution["stderr"], encoding="utf-8"
                )
                outcome = "timed_out" if execution["timed_out"] else (
                    "runtime_failed" if execution["exit_code"] != 0 else "executed"
                )
            observed = []
            for item in context["outputs"]:
                file = private_tmp / Path(item["path"]).relative_to("/tmp")
                if file.is_symlink() or any(
                    parent.is_symlink() for parent in file.parents if parent != private_tmp
                    and private_tmp in parent.parents
                ):
                    raise ValueError(f"simulation output uses a symlink: {item['path']}")
                record: dict[str, Any] = {"asset_id": item["id"], "runtime_path": item["path"],
                                          "artifact": str(destination / "private-tmp" / file.relative_to(private_tmp)),
                                          "exists": file.is_file()}
                if file.is_file():
                    record.update({"bytes": file.stat().st_size, "sha256": _sha256(file)})
                    if file.suffix.lower() == ".wav":
                        try:
                            record["wav"] = _wav_metrics(file)
                        except (wave.Error, EOFError, ValueError) as error:
                            record["measurement_error"] = str(error)
                observed.append(record)
            if outcome == "executed" and not all(item.get("bytes", 0) > 0 for item in observed):
                outcome = "output_missing"
            if outcome == "executed" and any("measurement_error" in item for item in observed):
                outcome = "measurement_failed"
            if any(_sha256(Path(item["path"])) != item["sha256"] for item in context["inputs"]):
                raise ValueError("input changed during execution")
            report = {
                "schema_version": "simulation-run/v1", "run_id": context["run_id"],
                "task_id": self.task_id,
                "flowgraph_ir_id": context["ir"]["artifact"]["ir_id"],
                "review_id": context["clearance"]["review_id"],
                "clearance_id": context["clearance"]["artifact"]["clearance_id"],
                "block_snapshot_id": context["ir"]["provenance"]["block_snapshot_id"],
                "environment_snapshot_id": context["ir"]["provenance"]["environment_snapshot_id"],
                "grc_sha256": context["grc_hash"],
                "grc_path": str(context["grc"]),
                "compiled_python_sha256": _sha256(compiled) if compiled.is_file() else None,
                "inputs": context["inputs"], "outputs": observed,
                "compile": {"exit_code": compile_result["exit_code"],
                            "timed_out": compile_result["timed_out"],
                            "log_truncated": compile_result["log_truncated"],
                            "isolation": "bubblewrap: read-only system libraries, private work/output, no network, basic /dev",
                            "log": str(destination / "compile.log"),
                            "log_sha256": _sha256(staging / "compile.log")},
                "runtime": None if execution is None else {
                    "exit_code": execution["exit_code"], "timed_out": execution["timed_out"],
                    "log_truncated": execution["log_truncated"],
                    "log": str(destination / "runtime.log"),
                    "log_sha256": _sha256(staging / "runtime.log"),
                    "isolation": "bubblewrap: read-only system libraries, declared inputs only, private /tmp, no network, basic /dev",
                },
                "outcome": outcome,
                "dsp_correctness": "not_determined",
                "recorded_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            }
            report["report_id"] = _report_id(report)
            validate_simulation_report(report)
            (staging / "report.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            if destination.exists():
                raise ValueError(f"refusing to overwrite existing simulation run: {destination}")
            os.replace(staging, destination)
        return report

    def get(self) -> dict[str, Any]:
        context = self._prepare()
        destination = self.state_dir / "simulations" / context["ir"]["artifact"]["ir_id"] / context["run_id"]
        report = _json(destination / "report.json")
        validate_simulation_report(report)
        if report.get("report_id") != _report_id(report):
            raise ValueError("simulation report content was modified after recording")
        if (report.get("task_id"), report.get("flowgraph_ir_id"), report.get("grc_sha256"),
            report.get("clearance_id"), report.get("inputs")) != (
                self.task_id, context["ir"]["artifact"]["ir_id"], context["grc_hash"],
                context["clearance"]["artifact"]["clearance_id"], context["inputs"]):
            raise ValueError("simulation report does not match current cleared task")
        if len(report["outputs"]) != len(context["outputs"]):
            raise ValueError("simulation output list does not match cleared IR")
        for item, declared in zip(report["outputs"], context["outputs"]):
            expected = destination / "private-tmp" / Path(declared["path"]).relative_to("/tmp")
            if (item["asset_id"], item["runtime_path"], item["artifact"]) != (
                declared["id"], declared["path"], str(expected)
            ):
                raise ValueError("simulation output identity does not match cleared IR")
            if item["exists"]:
                if expected.is_symlink() or not expected.is_file() or _sha256(expected) != item["sha256"]:
                    raise ValueError("simulation output was modified after recording")
        compiled = destination / "compiled" / f"{self.task_id.replace('-', '_')}.py"
        if report["compiled_python_sha256"] is not None:
            if not compiled.is_file() or _sha256(compiled) != report["compiled_python_sha256"]:
                raise ValueError("compiled Python was modified after recording")
        for name, stage in (("compile", report["compile"]), ("runtime", report["runtime"])):
            expected = destination / f"{name}.log"
            if stage is not None and (
                stage["log"] != str(expected) or not expected.is_file()
                or _sha256(expected) != stage["log_sha256"]
            ):
                raise ValueError("simulation log was modified after recording")
        return report
