from __future__ import annotations

from gnu_radio_artifacts.attempts import attempt_workspace, process_result
from gnu_radio_artifacts.process import launch, finish
from gnu_radio_artifacts.sandbox import isolated_command

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

from gnu_radio_artifact_schema import validate_compile_report
from gnu_radio_environment.snapshots import load_snapshot
from gnu_radio_artifacts import read_object as _json
from gnu_radio_artifacts import report_id
from gnu_radio_artifacts.attempts import attempt_directory, new_attempt, publish_attempt
from gnu_radio_flowgraph_ir.current import require_current_ir
from gnu_radio_flowgraph_ir.paths import absolute_path, project_python, relative_path
from gnu_radio_grc.emitter import GrcEmitter
from gnu_radio_grc.templates import semantic_grc as _semantic_grc
from gnu_radio_grc.templates import template_fingerprint as _template_fingerprint
from gnu_radio_review import ReviewerClearanceResolver
from gnu_radio_validation import (
    file_digest,
    temporary_evidence,
    verified,
)

from .bundle import compile_outputs, embedded_blocks, python_modules

_sha256 = file_digest


def compile_report_id(report):
    # Preserve v1 report identities, including the original ASCII escaping.
    return report_id("compile-report", report, ensure_ascii=True)


@lru_cache(maxsize=32)
def _verify_grc_semantics(ir_json: str, task_id: str, semantic_json: str, templates: str) -> None:
    # Successful validations only are cached. Every caller still resolves current
    # approvals and hashes GRC, compiled Python, logs, and installed templates.
    with temporary_evidence(), tempfile.TemporaryDirectory(prefix="gra-grc-check-") as directory:
        expected = Path(directory) / f"{task_id}.grc"
        ir = json.loads(ir_json)
        outputs = GrcEmitter.recorded_output_parameters(ir, json.loads(semantic_json))
        GrcEmitter(runtime_outputs=bool(outputs)).emit(ir, task_id, expected)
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
            load_snapshot(self.environment, clearance.get("provenance", {}).get("environment_snapshot_id")),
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
    def command(command: list[str], cwd: Path, timeout: int) -> dict[str, Any]:
        temporary = cwd / "process-tmp"
        temporary.mkdir(exist_ok=True)
        environment = {"PATH": "/usr/bin:/bin", "HOME": str(temporary), "TMPDIR": str(temporary),
                       "PYTHONDONTWRITEBYTECODE": "1", "LANG": "C.UTF-8",
                       "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}

        with (cwd / "process-stdout.log").open("w+b") as stdout, (cwd / "process-stderr.log").open("w+b") as stderr:
            process = launch(command, cwd=cwd, env=environment, stdout=stdout, stderr=stderr,
                limits={"file_bytes": GrcCompiler.MAX_ARTIFACT_BYTES, "cpu_seconds": timeout + 2,
                        "address_space_bytes": 2 * 1024**3})
            timed_out = False
            try:
                process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
            finally:
                finish(process)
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
    def compile_command(grc: Path, compiled_dir: Path) -> list[str]:
        grcc = shutil.which("grcc")
        if grcc is None:
            raise RuntimeError("grcc is required for compilation")
        if not grc.is_absolute() or not grc.is_file() or grc.is_symlink():
            raise ValueError("GRC input must be an existing absolute regular file")
        if not compiled_dir.is_absolute() or not compiled_dir.is_dir() or compiled_dir.is_symlink():
            raise ValueError("compiled output must be an existing absolute directory")
        launcher = Path(grcc).resolve()
        command = [project_python(), str(launcher), "-o", str(compiled_dir), str(grc)]
        if embedded_blocks(grc):
            return isolated_command(command, compiled_dir.parent, readonly=(grc, launcher))
        return command

    def run(self, *, retry: bool = False) -> dict[str, Any]:
        context = self._prepare()
        destination = (self.state_dir / "compilations" / context["ir"]["artifact"]["ir_id"]
                       / context["compile_id"])
        stage = destination
        if (stage / "report.json").is_file():
            previous = self.get()
            if not retry or previous["outcome"] == "compiled":
                return previous
        attempt_id, destination = new_attempt(stage)
        with attempt_workspace(destination, prefix=".compile-", state=self.state_dir) as directory:
            staging = Path(directory)
            compiled_dir = staging / "compiled"
            compiled_dir.mkdir()
            result = process_result(self.command,
                self.compile_command(context["grc"], compiled_dir), staging,
                self.timeout_seconds,
            )
            compiled = compiled_dir / f"{self.task_id.replace('-', '_')}.py"
            modules = compile_outputs(context["grc"], compiled, result)
            success = modules is not None
            log = staging / "compile.log"
            log.write_text(result["stdout"] + result["stderr"], encoding="utf-8")
            outcome = ("compile_timed_out" if result["timed_out"] else
                       "compiled" if success else "compile_failed")
            report: dict[str, Any] = {
                "schema_version": "compile-run/v1", "attempt_id": attempt_id,
                "compile_id": context["compile_id"],
                "task_id": self.task_id,
                "flowgraph_ir_id": context["ir"]["artifact"]["ir_id"],
                "review_id": context["clearance"]["review_id"],
                "clearance_id": context["clearance"]["artifact"]["clearance_id"],
                "block_snapshot_id": context["ir"]["provenance"]["block_snapshot_id"],
                "environment_snapshot_id": context["ir"]["provenance"]["environment_snapshot_id"],
                "grc_sha256": context["grc_hash"],
                "grc_path": relative_path(context["grc"]),
                "python_path": relative_path(destination / "compiled" / compiled.name) if success else None,
                "python_sha256": _sha256(compiled) if success else None,
                **({"python_modules": modules} if modules else {}),
                "stage": {
                    **({"failure_kind": result["failure_kind"]} if result.get("failure_kind") else {}),
                    "exit_code": result["exit_code"],
                    "timed_out": result["timed_out"],
                    "log_truncated": result["log_truncated"],
                    "isolation": "bubblewrap: task-scoped files, no network" if embedded_blocks(context["grc"])
                    else "host_direct: no filesystem or network namespace; process time and resource limits only",
                    "log": relative_path(destination / "compile.log"),
                    "log_sha256": _sha256(log),
                },
                "diagnostic_excerpt": (result["stderr"] or result["stdout"])[:8192],
                "outcome": outcome,
                "recorded_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            }
            report["report_id"] = compile_report_id(report)
            validate_compile_report(report)
            (staging / "report.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            if destination.exists():
                raise ValueError(f"refusing to overwrite existing compilation: {destination}")
            os.replace(staging, destination)
        publish_attempt(stage, report)
        return report

    @verified
    def get(self) -> dict[str, Any]:
        context = self._prepare()
        destination = (self.state_dir / "compilations" / context["ir"]["artifact"]["ir_id"]
                       / context["compile_id"])
        report = _json(destination / "report.json")
        destination = attempt_directory(destination, report)
        validate_compile_report(report)
        if report["report_id"] != compile_report_id(report):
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
            report["environment_snapshot_id"], str(absolute_path(report["grc_path"])), report["grc_sha256"],
        )
        if actual != expected:
            raise ValueError("compile report does not match current cleared task")
        log = destination / "compile.log"
        if absolute_path(report["stage"]["log"]) != log or not log.is_file() or _sha256(log) != report["stage"]["log_sha256"]:
            raise ValueError("compile log was modified after recording")
        compiled = destination / "compiled" / f"{self.task_id.replace('-', '_')}.py"
        if report["outcome"] == "compiled":
            if (report["stage"]["exit_code"] != 0 or report["stage"]["timed_out"] or
                absolute_path(report["python_path"]) != compiled or not compiled.is_file() or
                compiled.is_symlink() or _sha256(compiled) != report["python_sha256"] or
                python_modules(context["grc"], compiled) != report.get("python_modules", {})):
                raise ValueError("compiled Python was modified or compile outcome is inconsistent")
        elif report["python_path"] is not None or report["python_sha256"] is not None or report.get("python_modules"):
            raise ValueError("failed compilation cannot claim a Python artifact")
        if (report["outcome"] == "compile_timed_out") != report["stage"]["timed_out"]:
            raise ValueError("compile timeout outcome is inconsistent")
        return report
