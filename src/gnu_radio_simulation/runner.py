from __future__ import annotations

import hashlib
import codecs
import json
import os
import resource
import shutil
import signal
import subprocess
import sys
import time
import tempfile
import wave
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from gnu_radio_artifact_schema import validate_simulation_report
from gnu_radio_compile import GrcCompiler
from gnu_radio_flowgraph_ir.current import require_current_ir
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
    """Run one independently compiled clearance/GRC pair without changing it.

    This first runtime backend supports finite file-to-file graphs whose declared
    outputs are under /tmp. Bubblewrap maps /tmp to a task-private directory,
    so even an existing host output is never overwritten.
    """

    MAX_INPUT_BYTES = 512 * 1024 * 1024
    MAX_OUTPUT_BYTES = 64 * 1024 * 1024
    VERSION = "simulation-runner/v3"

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
        require_current_ir(self.state_dir, ir_id)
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
    def _command(command: list[str], cwd: Path, timeout: int, *,
                 host_direct: bool = False, output_callback=None) -> dict[str, Any]:
        environment = {"PATH": "/usr/bin:/bin", "HOME": "/tmp", "TMPDIR": "/tmp",
                       "PYTHONDONTWRITEBYTECODE": "1", "LANG": "C.UTF-8"}
        if host_direct:
            temporary = cwd / "process-tmp"
            temporary.mkdir(exist_ok=True)
            environment.update({"HOME": str(temporary), "TMPDIR": str(temporary)})
            for name in ("DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "QT_QPA_PLATFORM"):
                if os.environ.get(name):
                    environment[name] = os.environ[name]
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
            offsets = [0, 0]
            decoders = [codecs.getincrementaldecoder("utf-8")("replace") for _ in range(2)]
            def publish_output(final=False):
                if output_callback is None:
                    return
                for index, (name, stream) in enumerate((("stdout", stdout), ("stderr", stderr))):
                    chunk = os.pread(stream.fileno(), max(0, 100_000 - offsets[index]), offsets[index])
                    offsets[index] += len(chunk)
                    text = decoders[index].decode(chunk, final=final)
                    if text:
                        output_callback(name, text)
            try:
                if output_callback is None:
                    process.wait(timeout=timeout)
                else:
                    deadline = time.monotonic() + timeout
                    while process.poll() is None:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise subprocess.TimeoutExpired(command, timeout)
                        try:
                            process.wait(timeout=min(0.2, remaining))
                        except subprocess.TimeoutExpired:
                            publish_output()
            except subprocess.TimeoutExpired:
                timed_out = True
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
            publish_output(final=True)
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

    @staticmethod
    def _host_command(compiled: Path) -> list[str]:
        if not compiled.is_absolute() or not compiled.is_file() or compiled.is_symlink():
            raise ValueError("compiled flowgraph must be an absolute regular file")
        return [sys.executable, str(compiled)]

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

    def _compiler(self) -> GrcCompiler:
        return GrcCompiler(
            self.state_dir, self.task_id, self.block_index, self.environment,
            self.timeout_seconds,
        )

    def run(self) -> dict[str, Any]:
        context = self._prepare()
        compilation = self._compiler().get()
        if compilation["outcome"] != "compiled":
            raise ValueError(f"compilation is not successful: {compilation['outcome']}")
        compiled = Path(compilation["python_path"])
        destination = self.state_dir / "simulations" / context["ir"]["artifact"]["ir_id"] / context["run_id"]
        if (destination / "report.json").is_file():
            return self.get()
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".simulation-", dir=destination.parent) as directory:
            staging = Path(directory)
            private_tmp = staging / "private-tmp"
            private_tmp.mkdir()
            for output in context["outputs"]:
                (private_tmp / Path(output["path"]).relative_to("/tmp")).parent.mkdir(
                    parents=True, exist_ok=True)
            if any(_sha256(Path(item["path"])) != item["sha256"] for item in context["inputs"]):
                raise ValueError("input changed before execution")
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
                "compile_report_id": compilation["report_id"],
                "compiled_python_sha256": compilation["python_sha256"],
                "inputs": context["inputs"], "outputs": observed,
                "compile": compilation["stage"],
                "runtime": {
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
        compilation = self._compiler().get()
        if (compilation["outcome"] != "compiled" or
            compilation["report_id"] != report["compile_report_id"] or
            compilation["python_sha256"] != report["compiled_python_sha256"] or
            compilation["stage"] != report["compile"]):
            raise ValueError("simulation compilation evidence does not match")
        runtime_log = destination / "runtime.log"
        if (report["runtime"]["log"] != str(runtime_log) or
            not runtime_log.is_file() or
            _sha256(runtime_log) != report["runtime"]["log_sha256"]):
            raise ValueError("simulation log was modified after recording")
        return report
