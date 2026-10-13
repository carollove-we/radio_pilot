"""Deterministic hardware gates and single-use, bounded host execution."""

import fcntl
import hashlib
import os
import re
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from gnu_radio_compile.compiler import _json, _sha256
from gnu_radio_dsp_experiment.workflow import _id, _now
from gnu_radio_execution.executor import FinalFlowgraphExecutor, host_process
from gnu_radio_flowgraph_ir.current import (
    CURRENT_POINTERS,
    task_state_lock,
    write_pointer,
)

from .configuration import requests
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
    def __init__(
        self,
        state_dir,
        task_id,
        block_index,
        environment,
        *,
        duration_seconds=10,
        timeout_seconds=30,
        output_callback=None,
        **identities,
    ):
        if (
            not 1 <= duration_seconds <= 300
            or not duration_seconds + 3 <= timeout_seconds <= 600
        ):
            raise ValueError(
                "hardware duration must be 1..300 seconds and timeout at least duration + 3, at most 600"
            )
        self.executor = FinalFlowgraphExecutor(
            state_dir,
            task_id,
            block_index,
            environment,
            timeout_seconds=timeout_seconds,
            gui_duration_seconds=duration_seconds,
            **identities,
        )
        self.state = self.executor.state
        self.task_id = task_id
        self.duration = duration_seconds
        self.timeout = timeout_seconds
        self.stop_event = threading.Event()
        self.callback = output_callback

    def stop(self):
        self.stop_event.set()

    def context(self):
        context = self.executor.prepare_delivery()
        if not context["hardware"]:
            raise ValueError("hardware execution requires an IR-bound hardware graph")
        ir, _, index, environment = self.executor.workflow._original()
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
            "environment_sha256": _sha256(self.executor.workflow.environment),
            "implementation": implementation_id(),
            "python_executable": sys.executable,
            "effective_uid": os.geteuid(),
            "duration_seconds": self.duration,
            "timeout_seconds": self.timeout,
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

    @contextmanager
    def device_locks(self, devices):
        # Locks shared by every task in this runs root, held during probes/run.
        directory = self.state.parent / ".hardware-locks"
        directory.mkdir(exist_ok=True)
        streams = []
        try:
            for key in sorted(
                {d["driver"] + "-" + d["serial_fingerprint"] for d in devices}
            ):
                stream = (directory / (key + ".lock")).open("a+b")
                streams.append(stream)
                try:
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as error:
                    raise ValueError(
                        "hardware device is busy in another task"
                    ) from error
            yield
        finally:
            for stream in streams:
                stream.close()

    def probes(self, context, directory):
        modules = sorted(
            {
                m
                for n in context["ir"]["nodes"]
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
                    sys.executable,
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
        context = self.context()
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

    def run(self, preflight_id, approval_id):
        run_id = "hardware-run-" + uuid.uuid4().hex[:16]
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
                    source.write_bytes(
                        Path(context["compiled"]["python_path"]).read_bytes()
                    )
                    if _sha256(source) != context["compiled"]["python_sha256"]:
                        raise ValueError("approved Python changed")
                write_pointer(
                    directory / "request.json",
                    {
                        "python_path": str(source),
                        "python_sha256": context["compiled"]["python_sha256"],
                        "task_id": self.task_id,
                        "output": str(directory),
                        "gui": context["gui"],
                        "devices": context["devices"],
                        "inputs": context["inputs"],
                        "duration_seconds": self.duration,
                    },
                )
                runtime = host_process(
                    [
                        sys.executable,
                        "-m",
                        "gnu_radio_hardware.worker",
                        "--request",
                        str(directory / "request.json"),
                    ],
                    directory,
                    self.timeout,
                    self.stop_event,
                    self.callback,
                )
                lifecycle = (
                    _json(directory / "lifecycle.json")
                    if (directory / "lifecycle.json").is_file()
                    else None
                )
                outcome = (
                    "stopped"
                    if runtime["stopped"]
                    else "timed_out"
                    if runtime["timed_out"]
                    else "runtime_failed"
                    if runtime["exit_code"] != 0
                    or not lifecycle
                    or not lifecycle["started"]
                    or not lifecycle["wait_completed"]
                    else "executed"
                )
                if (
                    context["gui"]
                    and outcome == "executed"
                    and not (
                        lifecycle["window_opened"] and lifecycle["screenshot_saved"]
                    )
                ):
                    outcome = "display_failed"
        except (OSError, ValueError, RuntimeError) as exception:
            error = str(exception)
            if self.stop_event.is_set():
                outcome = "stopped"
        outputs = []
        for item in context["outputs"]:
            path = Path(item["path"])
            observation = {**item, "exists": path.is_file()}
            if path.is_file():
                observation.update(bytes=path.stat().st_size, sha256=_sha256(path))
            elif outcome == "executed":
                outcome = "output_missing"
            outputs.append(observation)
        with task_state_lock(self.state):
            try:
                if self.context()["binding"] != context["binding"]:
                    outcome = "stale_evidence"
            except (OSError, ValueError):
                outcome = "stale_evidence"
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
                if p.is_file()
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
                    "live_observations": observations,
                    "outcome": outcome,
                    "error": error,
                    "runtime": runtime,
                    "lifecycle": lifecycle,
                    "outputs": outputs,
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
    def read(state, kind):
        state = Path(state).resolve()
        report = valid(_json(state / f"hardware-{kind}.json"), f"hardware-{kind}")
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
