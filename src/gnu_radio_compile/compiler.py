from __future__ import annotations

import hashlib
import inspect
import json
import os
import resource
import shutil
import signal
import subprocess
import tempfile
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from gnu_radio_artifact_schema import validate_compile_report
from gnu_radio_flowgraph_ir.current import require_current_ir
from gnu_radio_grc.emitter import GrcEmitter
from gnu_radio_review import ReviewerClearanceResolver
from gnu_radio_validation import (
    depend,
    file_digest,
    read_json,
    read_text,
    temporary_evidence,
    verified,
)


def _sha256(path: Path) -> str:
    return file_digest(path)


def _json(path: Path) -> dict[str, Any]:
    value = read_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"expected JSON object: {path}")
    return value


def _semantic_grc(path: Path) -> dict[str, Any]:
    graph = yaml.safe_load(read_text(path))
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


def _template_fingerprint(index: dict[str, Any]) -> str:
    """Bind cached lowering to the installed template bytes, including implicit blocks."""
    sources = {Path(block["source"]) for block in index["blocks"] if block.get("source")}
    for directory in {path.parent for path in sources}:
        depend(directory)
        sources.update(directory.glob("*.block.yml"))
    digest = hashlib.sha256()
    digest.update(_sha256(Path(inspect.getfile(GrcEmitter))).encode())
    for path in sorted(sources):
        digest.update(str(path).encode())
        digest.update(_sha256(path).encode() if path.is_file() else b"missing")
    return digest.hexdigest()


@lru_cache(maxsize=32)
def _verify_grc_semantics(ir_json: str, task_id: str, semantic_json: str, templates: str) -> None:
    # Successful validations only are cached. Every caller still resolves current
    # approvals and hashes GRC, compiled Python, logs, and installed templates.
    with temporary_evidence(), tempfile.TemporaryDirectory(prefix="gra-grc-check-") as directory:
        expected = Path(directory) / f"{task_id}.grc"
        GrcEmitter().emit(json.loads(ir_json), task_id, expected)
        semantic = json.dumps(_semantic_grc(expected), sort_keys=True, separators=(",", ":"))
        if semantic != semantic_json:
            raise ValueError("GRC executable content does not match the reviewer-cleared IR")


class GrcCompiler:
    """Compile the exact reviewer-cleared GRC without executing generated Python."""

    VERSION = "grc-compiler/v2"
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

    @verified
    def _prepare(self) -> dict[str, Any]:
        clearance = _json(self.state_dir / "reviewer-clearance.json")
        index = _json(self.block_index)
        ir = ReviewerClearanceResolver().resolve_from_history(
            clearance,
            self.state_dir / "flowgraphs",
            self.state_dir / "reviews",
            index,
            _json(self.environment),
        )
        ir_id = ir["artifact"]["ir_id"]
        require_current_ir(self.state_dir, ir_id)
        grc = self.state_dir / "generated" / ir_id / f"{self.task_id}.grc"
        if not grc.is_file() or grc.is_symlink():
            raise ValueError(f"missing exact task GRC: {grc}")
        _verify_grc_semantics(
            json.dumps(ir, sort_keys=True, separators=(",", ":")),
            self.task_id,
            json.dumps(_semantic_grc(grc), sort_keys=True, separators=(",", ":")),
            _template_fingerprint(index),
        )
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
        temporary = cwd / "process-tmp"
        temporary.mkdir(exist_ok=True)
        environment = {"PATH": "/usr/bin:/bin", "HOME": str(temporary), "TMPDIR": str(temporary),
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
        grcc = shutil.which("grcc")
        if grcc is None:
            raise RuntimeError("grcc is required for compilation")
        if not grc.is_absolute() or not grc.is_file() or grc.is_symlink():
            raise ValueError("GRC input must be an existing absolute regular file")
        if not compiled_dir.is_absolute() or not compiled_dir.is_dir() or compiled_dir.is_symlink():
            raise ValueError("compiled output must be an existing absolute directory")
        return [grcc, "-o", str(compiled_dir), str(grc)]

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
                    "isolation": "host_direct: no filesystem or network namespace; process time and resource limits only",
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

    @verified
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
