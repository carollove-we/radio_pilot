from __future__ import annotations

import hashlib
import json
import os
import resource
import shutil
import signal
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from gnu_radio_artifact_schema import validate_compile_report
from gnu_radio_flowgraph_ir.current import require_current_ir
from gnu_radio_grc.emitter import GrcEmitter
from gnu_radio_review import ReviewerClearanceResolver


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


def _semantic_grc(path: Path) -> dict[str, Any]:
    graph = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(graph, dict):
        raise ValueError(f"invalid GRC document: {path}")
    for block in [graph.get("options"), *graph.get("blocks", [])]:
        if isinstance(block, dict) and isinstance(block.get("states"), dict):
            block["states"].pop("coordinate", None)
            block["states"].pop("rotation", None)
    return graph


def _report_id(report: dict[str, Any]) -> str:
    content = {key: value for key, value in report.items() if key != "report_id"}
    digest = hashlib.sha256(
        json.dumps(content, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()[:16]
    return f"compile-report-{digest}"


class GrcCompiler:
    """Compile the exact reviewer-cleared GRC without executing generated Python."""

    VERSION = "grc-compiler/v1"
    MAX_ARTIFACT_BYTES = 64 * 1024 * 1024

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
        with tempfile.TemporaryDirectory(prefix="gra-grc-check-") as directory:
            expected = Path(directory) / f"{self.task_id}.grc"
            GrcEmitter().emit(ir, self.task_id, expected)
            if _semantic_grc(expected) != _semantic_grc(grc):
                raise ValueError("GRC executable content does not match the reviewer-cleared IR")
        grc_hash = _sha256(grc)
        fingerprint = {
            "version": self.VERSION,
            "task_id": self.task_id,
            "clearance_id": clearance["artifact"]["clearance_id"],
            "flowgraph_ir_id": ir_id,
            "grc_sha256": grc_hash,
            "timeout_seconds": self.timeout_seconds,
        }
        compile_id = "compile-" + hashlib.sha256(
            json.dumps(fingerprint, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()[:16]
        return {"clearance": clearance, "ir": ir, "grc": grc,
                "grc_hash": grc_hash, "compile_id": compile_id}

    @staticmethod
    def _command(command: list[str], cwd: Path, timeout: int) -> dict[str, Any]:
        environment = {"PATH": "/usr/bin:/bin", "HOME": "/tmp", "TMPDIR": "/tmp",
                       "PYTHONDONTWRITEBYTECODE": "1", "LANG": "C.UTF-8"}

        def limits() -> None:
            resource.setrlimit(resource.RLIMIT_FSIZE,
                               (GrcCompiler.MAX_ARTIFACT_BYTES, GrcCompiler.MAX_ARTIFACT_BYTES))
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

    @staticmethod
    def _compile_command(grc: Path, compiled_dir: Path) -> list[str]:
        if not shutil.which("bwrap"):
            raise RuntimeError("bubblewrap (bwrap) is required for isolated compilation")
        return [
            "bwrap", "--die-with-parent", "--unshare-net", "--unshare-pid",
            "--ro-bind", "/usr", "/usr", "--ro-bind", "/lib", "/lib",
            "--ro-bind", "/lib64", "/lib64", "--ro-bind", "/etc", "/etc",
            "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
            "--dir", "/input", "--ro-bind", str(grc), "/input/flowgraph.grc",
            "--bind", str(compiled_dir), "/work", "--chdir", "/work",
            "/usr/bin/grcc", "-o", "/work", "/input/flowgraph.grc",
        ]

    def run(self) -> dict[str, Any]:
        context = self._prepare()
        destination = (self.state_dir / "compilations" / context["ir"]["artifact"]["ir_id"]
                       / context["compile_id"])
        if (destination / "report.json").is_file():
            return self.get()
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".compile-", dir=destination.parent) as directory:
            staging = Path(directory)
            compiled_dir = staging / "compiled"
            compiled_dir.mkdir()
            result = self._command(
                self._compile_command(context["grc"], compiled_dir), staging,
                self.timeout_seconds,
            )
            log = staging / "compile.log"
            log.write_text(result["stdout"] + result["stderr"], encoding="utf-8")
            compiled = compiled_dir / f"{self.task_id.replace('-', '_')}.py"
            success = (result["exit_code"] == 0 and not result["timed_out"]
                       and compiled.is_file() and not compiled.is_symlink())
            outcome = ("compile_timed_out" if result["timed_out"] else
                       "compiled" if success else "compile_failed")
            report: dict[str, Any] = {
                "schema_version": "compile-run/v1",
                "compile_id": context["compile_id"],
                "task_id": self.task_id,
                "flowgraph_ir_id": context["ir"]["artifact"]["ir_id"],
                "review_id": context["clearance"]["review_id"],
                "clearance_id": context["clearance"]["artifact"]["clearance_id"],
                "block_snapshot_id": context["ir"]["provenance"]["block_snapshot_id"],
                "environment_snapshot_id": context["ir"]["provenance"]["environment_snapshot_id"],
                "grc_sha256": context["grc_hash"],
                "grc_path": str(context["grc"]),
                "python_path": str(destination / "compiled" / compiled.name) if success else None,
                "python_sha256": _sha256(compiled) if success else None,
                "stage": {
                    "exit_code": result["exit_code"],
                    "timed_out": result["timed_out"],
                    "log_truncated": result["log_truncated"],
                    "isolation": "bubblewrap: read-only system libraries, private output, no network, basic /dev",
                    "log": str(destination / "compile.log"),
                    "log_sha256": _sha256(log),
                },
                "diagnostic_excerpt": (result["stderr"] or result["stdout"])[:8192],
                "outcome": outcome,
                "recorded_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            }
            report["report_id"] = _report_id(report)
            validate_compile_report(report)
            (staging / "report.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            if destination.exists():
                raise ValueError(f"refusing to overwrite existing compilation: {destination}")
            os.replace(staging, destination)
        return report

    def get(self) -> dict[str, Any]:
        context = self._prepare()
        destination = (self.state_dir / "compilations" / context["ir"]["artifact"]["ir_id"]
                       / context["compile_id"])
        report = _json(destination / "report.json")
        validate_compile_report(report)
        if report["report_id"] != _report_id(report):
            raise ValueError("compile report content was modified after recording")
        expected = (
            context["compile_id"], self.task_id, context["ir"]["artifact"]["ir_id"],
            context["clearance"]["review_id"], context["clearance"]["artifact"]["clearance_id"],
            context["ir"]["provenance"]["block_snapshot_id"],
            context["ir"]["provenance"]["environment_snapshot_id"],
            str(context["grc"]), context["grc_hash"],
        )
        actual = (
            report["compile_id"], report["task_id"], report["flowgraph_ir_id"],
            report["review_id"], report["clearance_id"], report["block_snapshot_id"],
            report["environment_snapshot_id"], report["grc_path"], report["grc_sha256"],
        )
        if actual != expected:
            raise ValueError("compile report does not match current cleared task")
        log = destination / "compile.log"
        if report["stage"]["log"] != str(log) or not log.is_file() or _sha256(log) != report["stage"]["log_sha256"]:
            raise ValueError("compile log was modified after recording")
        compiled = destination / "compiled" / f"{self.task_id.replace('-', '_')}.py"
        if report["outcome"] == "compiled":
            if (report["stage"]["exit_code"] != 0 or report["stage"]["timed_out"] or
                report["python_path"] != str(compiled) or not compiled.is_file() or
                compiled.is_symlink() or _sha256(compiled) != report["python_sha256"]):
                raise ValueError("compiled Python was modified or compile outcome is inconsistent")
        elif report["python_path"] is not None or report["python_sha256"] is not None:
            raise ValueError("failed compilation cannot claim a Python artifact")
        if (report["outcome"] == "compile_timed_out") != report["stage"]["timed_out"]:
            raise ValueError("compile timeout outcome is inconsistent")
        return report
