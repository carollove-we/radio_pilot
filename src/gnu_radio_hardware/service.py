"""Deterministic hardware gates and single-use host execution until completion or operator stop."""

from gnu_radio_artifacts.attempts import execution_exclusive

import hashlib
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

from gnu_radio_artifacts import read_object as _json
from gnu_radio_validation import file_digest as _sha256
from gnu_radio_artifacts import content_id as _id, utc_now as _now
from gnu_radio_execution.executor import (
    FinalFlowgraphExecutor,
    can_publish_outputs,
    execution_outcome,
    host_process,
    with_output_outcome,
)
from gnu_radio_execution.outputs import RunOutputs
from gnu_radio_execution.lifecycle import completion_policy
from gnu_radio_flowgraph_ir.current import (
    CURRENT_POINTERS,
    task_state_lock,
    write_pointer,
)
from gnu_radio_flowgraph_ir.paths import absolute_path, project_python
from gnu_radio_flowgraph_ir.embedded import EPB_ID
from gnu_radio_compile.bundle import module_path
from gnu_radio_validation import validated

from .configuration import requests
from .locks import device_locks
from .probe_worker import CHECKS

TTL = 300


def implementation_id():
    digest = hashlib.sha256()
    for path in sorted(Path(__file__).parent.glob("*.py")):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def seal(report, prefix):
    report["report_id"] = _id(prefix, report)
    return report


def valid(report, prefix):
    if report.get("report_id") != _id(
        prefix, {k: v for k, v in report.items() if k != "report_id"}
    ):
        raise ValueError(f"{prefix} evidence was modified")
    return report


class HardwareExecution:
    RUN_ID_PREFIX = "hardware-run-"

    def __init__(
        self,
        state_dir,
        task_id,
        block_index,
        environment,
        *,
        output_callback=None,
        **identities,
    ):
        self.executor = FinalFlowgraphExecutor(
            state_dir,
            task_id,
            block_index,
            environment,
            **identities,
        )
        self.state = self.executor.state
        self.task_id = task_id
        self.stop_event = threading.Event()
        self.callback = output_callback

    def stop(self):
        self.stop_event.set()

    @validated
    def context(self):
        context = self.executor.prepare_delivery()
        if not context["hardware"]:
            raise ValueError("hardware execution requires an IR-bound hardware graph")
        ir, _, index, environment = self.executor.workflow.original()
        devices, errors = requests(ir, index, environment)
        # Bind approval to all current upstream evidence, TaskSpec, installed
        # templates, process identity, runtime implementation and input bytes.
        files = ["flowgraph-ir.json", "active-ir.json", "task-spec.json"] + [
            n for n in CURRENT_POINTERS if not n.startswith("hardware-")
        ]
        dependencies = {
            n: _sha256(self.state / n) if (self.state / n).is_file() else None
            for n in files
        }
        definitions = {
            n["block_id"]: _sha256(
                Path(
                    next(b for b in index["blocks"] if b["id"] == n["block_id"])[
                        "source"
                    ]
                )
            )
            for n in ir["nodes"]
            if n["block_id"] != EPB_ID
        }
        binding = {
            "flowgraph_ir_id": ir["artifact"]["ir_id"],
            "delivery": context["delivery"],
            "devices": devices,
            "hardware_configuration": {
                "nodes": [
                    {
                        "node": n,
                        "catalog_parameters": next(
                            b for b in index["blocks"] if b["id"] == n["block_id"]
                        )["parameters"],
                    }
                    for n in ir["nodes"]
                    if n["id"] in {d["node_id"] for d in devices}
                ],
                "variables": ir["variables"],
            },
            "configuration_errors": errors,
            "inputs": context["inputs"],
            "outputs": context["outputs"],
            "dependencies": dependencies,
            "definitions": definitions,
            "block_index_sha256": _sha256(self.executor.workflow.block_index),
            "environment_sha256": hashlib.sha256(
                json.dumps({k: v for k, v in environment.items() if k != "captured_at"},
                           sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest(),
            "implementation": implementation_id(),
            "python_executable": project_python(),
            "effective_uid": os.geteuid(),
            "completion_policy": completion_policy(context, self.executor.completion_policy),
            "termination": (
                "completion_or_user_stop" if self.executor.duration_seconds is None
                else "completion_user_stop_or_duration"
            ),
            "display": {
                n: os.environ.get(n)
                for n in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "QT_QPA_PLATFORM")
            },
        }
        context.update(
            devices=devices,
            errors=errors,
            binding=binding,
            index=index,
            environment=environment,
        )
        return context

    def device_locks(self, devices):
        return device_locks(self.state, devices)

    def probes(self, context, directory):
        modules = sorted(
            {
                m
                for n in context["ir"]["nodes"]
                if n["block_id"] != EPB_ID
                for m in next(
                    b for b in context["index"]["blocks"] if b["id"] == n["block_id"]
                ).get("modules", [])
            }
        )
        observations = []
        for i, device in enumerate(context["devices"]):
            part = directory / f"probe-{i}"
            part.mkdir()
            request = {
                "device": device,
                "modules": modules,
                "python_path": context["compiled"]["python_path"],
                "gui": context["gui"],
                "inputs": context["inputs"],
                "outputs": context["outputs"],
                "gnuradio_version": context["environment"]["gnuradio_version"],
            }
            write_pointer(part / "request.json", request)
            runtime = host_process(
                [
                    project_python(),
                    "-m",
                    "gnu_radio_hardware.probe_worker",
                    "--request",
                    str(part / "request.json"),
                    "--output",
                    str(part / "result.json"),
                ],
                part,
                15,
                self.stop_event,
            )
            if runtime["exit_code"] == 0 and (part / "result.json").is_file():
                checks = _json(part / "result.json")["checks"]
            else:
                checks = {
                    n: {
                        "status": "unknown",
                        "evidence": "probe failed/stopped/timed out; see logs",
                    }
                    for n in CHECKS
                }
            observations.append(
                {
                    "node_id": device["node_id"],
                    "device_id": device["device_id"],
                    "checks": checks,
                }
            )
        return observations

    def preflight(self):
        preflight_id = "preflight-" + uuid.uuid4().hex[:16]
        directory = self.state / "hardware-preflights" / preflight_id
        with task_state_lock(self.state):
            context = self.context()
            directory.mkdir(parents=True)
            with self.device_locks(context["devices"]):
                observations = (
                    self.probes(context, directory) if not context["errors"] else []
                )
            checks = []
            for name in CHECKS:
                values = [o["checks"][name] for o in observations]
                status = (
                    ("failed" if name == "runtime_environment_ready" else "unknown")
                    if context["errors"]
                    else "failed"
                    if any(v["status"] == "failed" for v in values)
                    else "passed"
                    if values and all(v["status"] == "passed" for v in values)
                    else "unknown"
                )
                checks.append(
                    {
                        "name": name,
                        "status": status,
                        "evidence": values or context["errors"],
                    }
                )
            report = seal(
                {
                    "schema_version": "hardware-preflight/v1",
                    "preflight_id": preflight_id,
                    "task_id": self.task_id,
                    "binding": context["binding"],
                    "duration_seconds": self.executor.duration_seconds,
                    "checks": checks,
                    "observations": observations,
                    "passed": all(c["status"] == "passed" for c in checks),
                    "contains_tx": any(
                        d["direction"] == "tx" for d in context["devices"]
                    ),
                    "recorded_at": _now(),
                    "expires_at": time.time() + TTL,
                    "files": {
                        str(p.relative_to(directory)): _sha256(p)
                        for p in directory.rglob("*")
                        if p.is_file()
                    },
                },
                "hardware-preflight",
            )
            write_pointer(directory / "report.json", report)
            write_pointer(self.state / "hardware-preflight.json", report)
            (self.state / "hardware-approval.json").unlink(missing_ok=True)
            return report

    def checked_preflight(self, preflight_id):
        if not re.fullmatch(r"preflight-[0-9a-f]{16}", preflight_id):
            raise ValueError("invalid hardware preflight ID")
        report = self.read(self.state, "preflight")
        if report["preflight_id"] != preflight_id or not report["passed"]:
            raise ValueError("a current passing Hardware Preflight is required")
        if time.time() >= report["expires_at"]:
            raise ValueError("Hardware Preflight expired; run preflight again")
        if report.get("duration_seconds") != self.executor.duration_seconds:
            raise ValueError("Run duration changed; run Hardware Preflight again")
        context = self.context()
        if time.time() >= report["expires_at"]:
            raise ValueError(
                "Hardware Preflight expired during validation; run preflight again"
            )
        if context["binding"] != report["binding"]:
            raise ValueError(
                "Hardware Preflight is stale; IR, delivery, inputs, environment or run settings changed"
            )
        return report, context

    def approve(self, preflight_id, *, confirmed, transmit_confirmed=False):
        if confirmed is not True:
            raise ValueError("explicit hardware execution confirmation is required")
        with task_state_lock(self.state):
            preflight, _ = self.checked_preflight(preflight_id)
            if preflight["contains_tx"] and transmit_confirmed is not True:
                raise ValueError(
                    "explicit transmit confirmation is required for TX graphs"
                )
            approval = seal(
                {
                    "schema_version": "hardware-approval/v1",
                    "approval_id": "approval-" + uuid.uuid4().hex[:16],
                    "task_id": self.task_id,
                    "preflight_id": preflight_id,
                    "preflight_report_id": preflight["report_id"],
                    "flowgraph_ir_id": preflight["binding"]["flowgraph_ir_id"],
                    "confirmed": True,
                    "transmit_confirmed": transmit_confirmed is True,
                    "approved_at": _now(),
                    "expires_at": preflight["expires_at"],
                    "approved_by_effective_uid": os.geteuid(),
                },
                "hardware-approval",
            )
            write_pointer(
                self.state / "hardware-approvals" / (approval["approval_id"] + ".json"),
                approval,
            )
            write_pointer(self.state / "hardware-approval.json", approval)
            return approval

    def check_approval(self, preflight_id, approval_id):
        preflight, context = self.checked_preflight(preflight_id)
        approval = self.read(self.state, "approval")
        if (
            approval["approval_id"] != approval_id
            or approval["preflight_report_id"] != preflight["report_id"]
        ):
            raise ValueError("approval does not authorize this current preflight")
        if (
            time.time() >= approval["expires_at"]
            or (
                self.state / "hardware-approvals" / (approval_id + ".consumed.json")
            ).exists()
        ):
            raise ValueError("hardware approval expired or was already consumed")
        return preflight, approval, context

    @execution_exclusive
    def run(self, preflight_id, approval_id, *, run_id=None):
        run_id = run_id or self.RUN_ID_PREFIX + uuid.uuid4().hex[:16]
        directory = self.state / "hardware-runs" / run_id
        # Hold device locks throughout live recheck and execution. Task locks are
        # short during the run so status/stop remain responsive.
        with task_state_lock(self.state):
            preflight, approval, context = self.check_approval(
                preflight_id, approval_id
            )
            directory.mkdir(parents=True)
        outcome, error, runtime, lifecycle, observations = (
            "blocked",
            None,
            None,
            None,
            [],
        )
        capture = None
        try:
            with self.device_locks(context["devices"]):
                with task_state_lock(self.state):
                    self.check_approval(preflight_id, approval_id)
                    write_pointer(
                        self.state
                        / "hardware-approvals"
                        / (approval_id + ".consumed.json"),
                        {
                            "approval_id": approval_id,
                            "run_id": run_id,
                            "consumed_at": _now(),
                        },
                    )
                observations = self.probes(context, directory)
                if observations != preflight["observations"]:
                    raise ValueError(
                        "hardware capabilities/access changed after approval; run a new preflight"
                    )
                if self.stop_event.is_set():
                    raise ValueError("stopped before hardware launch")
                with task_state_lock(self.state):
                    if self.context()["binding"] != context["binding"]:
                        raise ValueError(
                            "approved evidence changed during live recheck"
                        )
                    if time.time() >= approval["expires_at"]:
                        raise ValueError(
                            "hardware approval expired during live recheck"
                        )
                    # Snapshot code bytes; worker executes these verified bytes.
                    source = directory / "approved.py"
                    compiled = context["compiled"]
                    entry = absolute_path(compiled["python_path"])
                    source.write_bytes(entry.read_bytes())
                    if _sha256(source) != compiled["python_sha256"]:
                        raise ValueError("approved Python changed")
                    for name, digest in compiled.get("python_modules", {}).items():
                        target = directory / name
                        target.write_bytes(module_path(entry, name).read_bytes())
                        if _sha256(target) != digest:
                            raise ValueError(f"approved Python module changed: {name}")
                capture = RunOutputs(directory, context)
                write_pointer(
                    directory / "request.json",
                    {
                        "python_path": str(source),
                        "python_sha256": context["compiled"]["python_sha256"],
                        "python_modules": context["compiled"].get("python_modules", {}),
                        "task_id": self.task_id,
                        "output": str(directory),
                        "gui": context["gui"],
                        "devices": context["devices"],
                        "inputs": context["inputs"],
                        "duration_seconds": self.executor.duration_seconds,
                        "completion_policy": completion_policy(context, self.executor.completion_policy),
                        "parameters": capture.arguments,
                    },
                )
                runtime = host_process(
                    [
                        context.get("python_executable") or project_python(),
                        "-m",
                        "gnu_radio_execution.worker",
                        "--request",
                        str(directory / "request.json"),
                    ],
                    directory,
                    None,
                    self.stop_event,
                    self.callback,
                    duration_seconds=self.executor.duration_seconds,
                )
                lifecycle = (
                    _json(directory / "lifecycle.json")
                    if (directory / "lifecycle.json").is_file()
                    else None
                )
                outcome = execution_outcome(runtime, lifecycle)
        except (OSError, ValueError, RuntimeError) as exception:
            error = str(exception)
            if self.stop_event.is_set():
                outcome = "stopped"
        process_outcome = outcome
        with task_state_lock(self.state):
            try:
                if self.context()["binding"] != context["binding"]:
                    outcome = "stale_evidence"
            except (OSError, ValueError):
                outcome = "stale_evidence"
            evidence = capture.collect(publish=can_publish_outputs(outcome, runtime, lifecycle)) if capture else {
                "outputs": [], "missing_outputs": [], "output_status": "not_run",
            }
            diagnostics = []
            for name in ("stdout.log", "stderr.log"):
                path = directory / name
                if path.is_file():
                    with path.open("rb") as stream:
                        log = stream.read(1000000).decode("utf-8", errors="replace")
                    diagnostics.extend(
                        line
                        for line in log.splitlines()
                        if re.search(
                            r"overflow|underflow|overrun|underrun|late command|out.of.sequence|disconnect",
                            line,
                            re.IGNORECASE,
                        )
                    )
            files = {
                str(p.relative_to(directory)): _sha256(p)
                for p in directory.rglob("*")
                if p.is_file() and p.resolve() == p
            }
            report = seal(
                {
                    "schema_version": "hardware-runtime/v1",
                    "run_id": run_id,
                    "task_id": self.task_id,
                    "flowgraph_ir_id": context["binding"]["flowgraph_ir_id"],
                    "preflight_id": preflight_id,
                    "approval_id": approval_id,
                    "binding": context["binding"],
                    "duration_seconds": preflight.get("duration_seconds"),
                    "live_observations": observations,
                    "outcome": with_output_outcome(outcome, evidence),
                    "process_outcome": process_outcome,
                    "error": error,
                    "runtime": runtime,
                    "lifecycle": lifecycle,
                    **evidence,
                    "driver_diagnostics": diagnostics[:100],
                    "files": files,
                    "recorded_at": _now(),
                },
                "hardware-runtime",
            )
            write_pointer(directory / "report.json", report)
            write_pointer(self.state / "hardware-runtime.json", report)
        return report

    @staticmethod
    def read(state, kind, run_id=None):
        state = Path(state).resolve()
        if run_id is not None:
            if kind != "runtime" or not re.fullmatch(r"hardware-run-[0-9a-f]{16}", run_id):
                raise ValueError("invalid hardware run ID")
            path = state / "hardware-runs" / run_id / "report.json"
        else:
            path = state / f"hardware-{kind}.json"
        report = valid(_json(path), f"hardware-{kind}")
        if report.get("task_id") != state.name:
            raise ValueError("hardware report task identity differs")
        if kind == "approval":
            identity = report["approval_id"]
            if not re.fullmatch(r"approval-[0-9a-f]{16}", identity):
                raise ValueError("invalid approval ID")
            history = state / "hardware-approvals" / (identity + ".json")
        else:
            identity = (
                report["preflight_id"] if kind == "preflight" else report["run_id"]
            )
            pattern = (
                r"preflight-[0-9a-f]{16}"
                if kind == "preflight"
                else r"hardware-run-[0-9a-f]{16}"
            )
            if not re.fullmatch(pattern, identity):
                raise ValueError("invalid hardware evidence ID")
            directory = (
                state
                / ("hardware-preflights" if kind == "preflight" else "hardware-runs")
                / identity
            )
            history = directory / "report.json"
            if kind in ("preflight", "runtime"):
                for name, digest in report["files"].items():
                    path = directory / name
                    if (
                        path.is_symlink()
                        or not path.resolve().is_relative_to(directory)
                        or _sha256(path) != digest
                    ):
                        raise ValueError("hardware runtime evidence was modified")
        if _json(history) != report:
            raise ValueError("hardware evidence differs from immutable history")
        return report
