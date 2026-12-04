"""Execute the exact delivered original graph after all DSP gates have passed."""

import codecs
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
from pathlib import Path

from gnu_radio_artifacts import read_object as _json
from gnu_radio_artifacts.attempts import execution_exclusive
from gnu_radio_artifacts.process import finish, launch
from gnu_radio_compile.bundle import module_path
from gnu_radio_compile.compiler import GrcCompiler
from gnu_radio_dsp_experiment.workflow import DspExperimentWorkflow
from gnu_radio_flowgraph_ir.assets import bound_asset_ids
from gnu_radio_flowgraph_ir.current import (
    require_current_ir,
    require_task_epoch,
    task_state_lock,
    write_pointer,
)
from gnu_radio_flowgraph_ir.paths import (
    absolute_path,
    project_python,
    project_root,
    relative_path,
)
from gnu_radio_review.stages import release_ready
from gnu_radio_validation import file_digest as _sha256
from gnu_radio_validation import validated

from .lifecycle import completion_policy, graph_lifecycle
from .outputs import RunOutputs, output_contracts
from .records import RunRecord, validate_output_destination

COMPLETED_OUTCOMES = {"executed", "duration_reached"}
STARTUP_TIMEOUTS = {"software": 10, "hardware": 30}


def _worker_lifecycle(directory):
    try:
        return _json(directory / "lifecycle.json")
    except FileNotFoundError:
        return {}


def _published_lifecycle(value):
    return {key: item for key, item in value.items() if key != "startup"}


def _startup_diagnostic(startup, deadline, limit):
    return {
        "phase": startup.get("phase", "worker_launch"),
        "deadline": deadline,
        "limit_seconds": limit,
        "input_validation": startup.get("input_validation", "pending"),
        "graph_construction": startup.get("graph_construction", "pending"),
        "device_readback": startup.get("device_readback", "pending"),
    }


def host_process(
    command,
    cwd,
    timeout,
    stop,
    callback=None,
    *,
    duration_seconds=None,
    log_directory=None,
    lifecycle_callback=None,
    startup_timeout=None,
    input_timeout=None,
    has_devices=False,
):
    """Supervise a host command with independent startup and activation deadlines."""
    env = {
        name: os.environ[name]
        for name in (
            "PATH",
            "HOME",
            "LANG",
            "DISPLAY",
            "WAYLAND_DISPLAY",
            "XAUTHORITY",
            "XDG_RUNTIME_DIR",
            "QT_QPA_PLATFORM",
        )
        if name in os.environ
    }
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["GRA_ROOT"] = str(project_root())
    logs = log_directory or cwd
    started = time.monotonic()
    timeout_at = started + timeout if timeout is not None else float("inf")
    duration_at = float("inf")
    needs_startup = startup_timeout is not None
    offsets = [0, 0]
    decoders = [codecs.getincrementaldecoder("utf-8")("replace") for _ in range(2)]
    reason = None
    startup_diagnostic = None
    with (
        (logs / "stdout.log").open("w+b") as out,
        (logs / "stderr.log").open("w+b") as err,
    ):
        try:
            process = launch(command, cwd=cwd, env=env, stdout=out, stderr=err)
        except (OSError, subprocess.SubprocessError) as error:
            err.write(f"{type(error).__name__}: {error}".encode())
            return {
                "exit_code": None,
                "timed_out": False,
                "stopped": False,
                "duration_reached": False,
                "failure_kind": "startup_failed",
                "elapsed_seconds": time.monotonic() - started,
                "execution_mode": "host_direct",
                "python_executable": command[0],
                "stdout_log": str(logs / "stdout.log"),
                "stderr_log": str(logs / "stderr.log"),
            }

        def publish(final=False):
            if not callback:
                return
            for index, stream in enumerate((out, err)):
                data = os.pread(
                    stream.fileno(), max(0, 100000 - offsets[index]), offsets[index]
                )
                offsets[index] += len(data)
                text = decoders[index].decode(data, final=final)
                if text:
                    callback(("stdout", "stderr")[index], text)

        try:
            while process.poll() is None:
                publish()
                if lifecycle_callback:
                    lifecycle_callback()
                if stop.is_set():
                    reason = "stopped"
                    break
                startup_at = float("inf")
                lifecycle = {}
                if needs_startup or (
                    duration_seconds is not None and duration_at == float("inf")
                ):
                    lifecycle = _worker_lifecycle(cwd)
                    activation = lifecycle.get("activation_monotonic")
                    if duration_seconds is not None and activation is not None:
                        duration_at = activation + duration_seconds
                if lifecycle.get("started"):
                    needs_startup = False
                if needs_startup:
                    startup = {
                        "input_validation": "not_required" if input_timeout is None else "pending",
                        "device_readback": "pending" if has_devices else "not_required",
                        **lifecycle.get("startup", {}),
                    }
                    inputs_verified = startup.get("inputs_verified_monotonic")
                    if input_timeout is not None and inputs_verified is None:
                        deadline, limit = "input_validation", input_timeout
                        startup_at = started + limit
                    else:
                        deadline, limit = "startup", startup_timeout
                        startup_at = (inputs_verified or started) + limit
                remaining = min(timeout_at, duration_at, startup_at) - time.monotonic()
                if remaining <= 0:
                    if needs_startup and startup_at <= min(timeout_at, duration_at):
                        startup_diagnostic = _startup_diagnostic(startup, deadline, limit)
                    elif needs_startup and duration_at < timeout_at:
                        startup_diagnostic = _startup_diagnostic(
                            startup, "duration_before_start", duration_seconds
                        )
                    reason = (
                        "duration_reached"
                        if startup_diagnostic is None and duration_at < timeout_at
                        else "timed_out"
                    )
                    break
                stop.wait(min(remaining, 0.05 if duration_seconds is not None else 0.1))
        finally:
            finish(process)
            publish(final=True)
        out.flush()
        err.flush()
    return {
        "exit_code": process.returncode,
        "timed_out": reason == "timed_out",
        "stopped": reason == "stopped",
        "duration_reached": reason == "duration_reached",
        **({"startup_timeout": startup_diagnostic} if startup_diagnostic else {}),
        "elapsed_seconds": time.monotonic() - started,
        "execution_mode": "host_direct",
        "python_executable": command[0],
        "stdout_log": str(logs / "stdout.log"),
        "stderr_log": str(logs / "stderr.log"),
    }


def execution_outcome(runtime, lifecycle):
    if runtime["stopped"]:
        return "stopped"
    if runtime["timed_out"]:
        return "timed_out"
    if not (lifecycle and lifecycle["started"] and lifecycle["wait_completed"]):
        return "runtime_failed"
    if runtime.get("duration_reached"):
        # The supervisor returns 130 when it stops a process tree with SIGTERM.
        if (
            runtime["exit_code"] in (0, 130)
            and lifecycle["stop_called"]
            and "error" not in lifecycle
        ):
            return "duration_reached"
        return "runtime_failed"
    return "executed" if runtime["exit_code"] == 0 else "runtime_failed"


def with_output_outcome(outcome, evidence):
    if outcome in COMPLETED_OUTCOMES:
        if evidence["output_status"] == "incomplete":
            return "output_incomplete"
        if evidence["missing_outputs"]:
            return "output_missing"
    return outcome


class FinalFlowgraphExecutor:
    RUN_ID_PREFIX = "execution-"

    def __init__(
        self,
        state_dir,
        task_id,
        block_index,
        environment,
        *,
        expected_ir_id,
        expected_experiment_id,
        expected_review_id,
        expected_epoch=None,
        duration_seconds=None,
        output_callback=None,
        expected_plan=None,
        completion_policy="auto",
    ):
        if duration_seconds is not None and (
            type(duration_seconds) not in (float, int)
            or not 0 < duration_seconds <= sys.float_info.max
        ):
            raise ValueError("Run duration must be a finite positive number of seconds")
        self.workflow = DspExperimentWorkflow(
            state_dir,
            task_id,
            block_index,
            environment,
            expected_ir_id=expected_ir_id,
            expected_experiment_id=expected_experiment_id,
            expected_review_id=expected_review_id,
        )
        if completion_policy not in {"auto", "eof", "window_close"}:
            raise ValueError("Invalid completion policy")
        self.completion_policy = completion_policy
        self.expected_epoch = expected_epoch
        self.duration_seconds = (
            None if duration_seconds is None else float(duration_seconds)
        )
        self.state = self.workflow.state_dir
        self.task_id = task_id
        self.callback = output_callback
        self.expected_plan = expected_plan
        self.stop_event = threading.Event()

    def stop(self):
        self.stop_event.set()

    def prepare(self):
        context = self.prepare_delivery()
        if context["hardware"]:
            raise ValueError(
                "hardware requires Hardware Preflight and explicit execution approval"
            )
        if (
            self.expected_plan is not None
            and self.run_plan(context) != self.expected_plan
        ):
            raise ValueError(
                "runtime files or delivery changed after preflight; request a new confirmation"
            )
        return context

    def run_plan(self, context):
        return {
            "lifecycle": graph_lifecycle(context.get("ir", {}), context.get("index")),
            "completion_policy": completion_policy(context, self.completion_policy),
            "python_executable": context.get("python_executable") or project_python(),
            "compile_report_id": context.get("compiled", {}).get("report_id"),
            "inputs": [
                {**item, "path": str(absolute_path(item["path"]))}
                for item in context.get("inputs", [])
            ],
            "outputs": [
                {**item, "path": str(absolute_path(item["path"]))}
                for item in output_contracts(context)
            ],
        }

    @validated
    def prepare_delivery(self):
        """Verify shared delivery gates without granting permission to execute hardware."""
        require_task_epoch(self.state, self.expected_epoch)
        experiment, review = self.workflow.approved()
        simulation = self.workflow.run_get()
        if simulation["outcome"] != "passed":
            raise ValueError("final execution requires a passing frozen DSP experiment")
        analysis = self.workflow.analysis_get()
        if analysis["document"]["route"] != "release":
            raise ValueError("final execution requires an Analyst release report")
        compiled = GrcCompiler(
            self.state,
            self.task_id,
            self.workflow.block_index,
            self.workflow.environment,
        ).get()
        delivery = _json(
            self.workflow.experiment_directory(experiment) / "delivery.json"
        )
        expected = {
            "task_id": self.task_id,
            "flowgraph_ir_id": compiled["flowgraph_ir_id"],
            "experiment_id": experiment["artifact"]["experiment_id"],
            "experiment_review_id": review["review_id"],
            "simulation_report_id": simulation["report_id"],
            "compile_report_id": compiled["report_id"],
            "route": "release",
            "compile_outcome": "compiled",
            "python_path": compiled["python_path"],
            "python_sha256": compiled["python_sha256"],
            **(
                {"python_modules": compiled["python_modules"]}
                if compiled.get("python_modules")
                else {}
            ),
            "grc_path": compiled["grc_path"],
            "grc_sha256": compiled["grc_sha256"],
        }
        if not release_ready(delivery, analysis) or any(
            delivery.get(k) != v for k, v in expected.items()
        ):
            raise ValueError(
                "delivery differs from current verified compilation and experiment"
            )
        ir, _, index, _ = self.workflow.original()
        blocks = {b["id"]: b for b in index["blocks"]}
        hardware = ir["hardware_binding"]["required"] or any(
            blocks.get(n["block_id"], {}).get("semantics", {}).get("hardware_related")
            or n["block_id"].startswith(
                ("uhd_", "soapy_", "osmosdr_", "iio_", "audio_")
            )
            for n in ir["nodes"]
        )
        gui = any(n["block_id"].startswith("qtgui_") for n in ir["nodes"])
        if (
            gui
            and not hardware
            and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
        ):
            raise ValueError("QtGUI execution requires a host display session")
        used = bound_asset_ids(ir)
        record_directory = RunRecord(self.state).directory
        inputs, outputs = [], []
        for asset in ir["assets"]:
            if asset["id"] not in used:
                continue
            path = absolute_path(asset["path"])
            if path.resolve() != path:
                raise ValueError("final execution assets may not be symlinks")
            item = {"asset_id": asset["id"], "path": relative_path(path)}
            if asset["direction"] == "input":
                if not path.is_file() or not os.access(path, os.R_OK):
                    raise ValueError(
                        f"final execution input is missing or unreadable: {path}"
                    )
                item.update(bytes=path.stat().st_size, sha256=_sha256(path))
                if asset.get("sha256") and asset["sha256"] != item["sha256"]:
                    raise ValueError(
                        "final execution input hash differs from declared asset"
                    )
                inputs.append(item)
            else:
                validate_output_destination(self.state, record_directory, path)
                if (
                    not path.parent.is_dir()
                    or not os.access(path.parent, os.W_OK | os.X_OK)
                    or (
                        path.exists()
                        and (
                            not stat.S_ISREG(path.stat().st_mode)
                            or not os.access(path, os.W_OK)
                        )
                    )
                ):
                    raise ValueError(
                        f"final output requires a writable parent and regular file destination: {path}"
                    )
                outputs.append(item)
        if len({x["path"] for x in inputs + outputs}) != len(inputs + outputs):
            raise ValueError("input and output asset paths must be distinct")
        return {
            "delivery": delivery,
            "compiled": compiled,
            "ir": ir,
            "index": index,
            "gui": gui,
            "inputs": inputs,
            "outputs": outputs,
            "hardware": hardware,
            "python_executable": project_python(),
        }

    @execution_exclusive
    def run(self, *, run_id=None):
        with task_state_lock(self.state):
            context = self.prepare()
        return self._run_context(
            context,
            run_id=run_id or self.RUN_ID_PREFIX + uuid.uuid4().hex[:16],
            mode="software",
            before_start=self.prepare,
            verify_after=lambda: self.workflow.approved(),
        )

    def _run_context(
        self,
        context,
        *,
        run_id,
        mode,
        before_start,
        verify_after,
        before_launch=None,
        fields=None,
        stop_event=None,
        callback=None,
    ):
        """Shared software/hardware execution. Locks cover cleanup and inspection."""
        record = RunRecord(self.state)
        compiled = context["compiled"]
        ir_id = compiled.get("flowgraph_ir_id") or context["binding"]["flowgraph_ir_id"]
        stop = stop_event if stop_event is not None else self.stop_event
        output = callback if callback is not None else self.callback
        with (
            record.lease(context["outputs"], context["inputs"]),
            tempfile.TemporaryDirectory(prefix="gra-runner-") as temporary,
        ):
            with task_state_lock(self.state):
                before_start()
                capture = RunOutputs(context)
                report = record.start(
                    run_id=run_id,
                    mode=mode,
                    flowgraph_ir_id=ir_id,
                    duration_seconds=self.duration_seconds,
                    inputs=context["inputs"],
                    compile_report_id=compiled.get("report_id"),
                    experiment_id=context.get("delivery", {}).get("experiment_id"),
                    python_sha256=compiled["python_sha256"],
                    python_modules=compiled.get("python_modules", {}),
                    completion_policy=completion_policy(
                        context, self.completion_policy
                    ),
                    outputs_before=capture.before,
                    **(fields or {}),
                )
            # Only these three files persist. Requests, code snapshots, probes
            # and lifecycle transport are temporary and are embedded in report.
            directory = Path(temporary)
            self.workspace = directory
            runtime, lifecycle, error = None, None, None
            outcome = "blocked"
            try:
                record.discard_legacy()
                if before_launch:
                    before_launch(directory, report)
                if stop.is_set():
                    raise ValueError("stopped before flowgraph launch")
                entry = absolute_path(compiled["python_path"])
                source = directory / "approved.py"
                source.write_bytes(entry.read_bytes())
                if _sha256(source) != compiled["python_sha256"]:
                    raise ValueError("approved Python changed")
                for name, digest in compiled.get("python_modules", {}).items():
                    target = directory / name
                    target.write_bytes(module_path(entry, name).read_bytes())
                    if _sha256(target) != digest:
                        raise ValueError(f"approved Python module changed: {name}")
                write_pointer(
                    directory / "request.json",
                    {
                        "python_path": str(source),
                        "python_sha256": compiled["python_sha256"],
                        "python_modules": compiled.get("python_modules", {}),
                        "task_id": self.task_id,
                        "output": str(directory),
                        "gui": context["gui"],
                        "inputs": context["inputs"],
                        "devices": context.get("devices", []),
                        "duration_seconds": self.duration_seconds,
                        "completion_policy": completion_policy(
                            context, self.completion_policy
                        ),
                    },
                )

                def progress():
                    path = directory / "lifecycle.json"
                    if path.is_file():
                        value = _published_lifecycle(_json(path))
                        if value != report.get("lifecycle"):
                            report.update(
                                lifecycle=value,
                                status=(
                                    "awaiting_window_close"
                                    if value.get("wait_completed")
                                    and value.get("window_opened")
                                    else "running"
                                    if value.get("started")
                                    else "starting"
                                ),
                            )
                            with task_state_lock(self.state):
                                record.save(report)

                inputs = context["inputs"]
                input_timeout = (
                    min(300, 10 + sum(item["bytes"] for item in inputs) / (32 * 1024**2))
                    if inputs
                    else None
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
                    stop,
                    output,
                    duration_seconds=self.duration_seconds,
                    log_directory=record.directory,
                    lifecycle_callback=progress,
                    startup_timeout=STARTUP_TIMEOUTS[mode],
                    input_timeout=input_timeout,
                    has_devices=bool(context.get("devices")),
                )
                lifecycle = _published_lifecycle(_worker_lifecycle(directory)) or None
                outcome = execution_outcome(runtime, lifecycle)
                error = (lifecycle or {}).get("error")
                if diagnostic := runtime.get("startup_timeout"):
                    error = (
                        f"Runner timed out in {diagnostic['phase']} "
                        f"({diagnostic['deadline']} limit {diagnostic['limit_seconds']:g} seconds)"
                    )
            except Exception as exception:  # noqa: BLE001 - persist all unexpected startup/supervisor failures
                error = f"{type(exception).__name__}: {exception}"
                outcome = (
                    "stopped"
                    if stop.is_set()
                    else "blocked"
                    if mode == "hardware" and not (directory / "request.json").exists()
                    else "runtime_failed"
                )
                with (record.directory / "stderr.log").open("a") as stream:
                    stream.write(traceback.format_exc())
                lifecycle = _published_lifecycle(_worker_lifecycle(directory)) or None
            process_outcome = outcome
            # Avoid retrying slow input I/O when an interrupted worker never
            # reached activation. The approval gates already checked the inputs.
            interrupted_before_activation = (
                process_outcome in {"stopped", "timed_out"}
                and not (lifecycle or {}).get("activation_monotonic")
            )
            try:
                if not interrupted_before_activation:
                    for item in context["inputs"]:
                        path = absolute_path(item["path"])
                        if not path.is_file() or _sha256(path) != item["sha256"]:
                            outcome = "input_changed"
                entry = absolute_path(compiled["python_path"])
                if not entry.is_file() or _sha256(entry) != compiled["python_sha256"]:
                    outcome = "artifact_changed"
                for name, digest in compiled.get("python_modules", {}).items():
                    path = module_path(entry, name)
                    if not path.is_file() or _sha256(path) != digest:
                        outcome = "artifact_changed"
                with task_state_lock(self.state):
                    require_current_ir(self.state, ir_id)
                    require_task_epoch(self.state, self.expected_epoch)
                    if not interrupted_before_activation:
                        verify_after()
            except (OSError, ValueError):
                outcome = "stale_evidence"
            try:
                evidence = capture.collect()
                clean_stop = (
                    process_outcome == "stopped"
                    and runtime
                    and runtime["exit_code"] in (0, 130)
                    and lifecycle
                    and lifecycle.get("stop_called")
                    and lifecycle.get("wait_completed")
                    and not lifecycle.get("error")
                )
                if process_outcome not in COMPLETED_OUTCOMES and not clean_stop:
                    for item in evidence["outputs"]:
                        if item["status"] == "valid":
                            item.update(
                                status="incomplete",
                                issues=[
                                    "process did not finish cleanly; output completeness is unverified"
                                ],
                            )
                            evidence["incomplete_outputs"].append(item["asset_id"])
                    if evidence["incomplete_outputs"]:
                        evidence["output_status"] = "incomplete"
            except Exception as exception:  # noqa: BLE001 - failed measurements must still produce a report
                evidence = {
                    "outputs": [],
                    "missing_outputs": [],
                    "incomplete_outputs": [],
                    "output_status": "incomplete",
                    "output_error": str(exception),
                }
            # Probe stdout/stderr is diagnostic evidence; retain it before
            # removing its temporary workspace, including on exceptions.
            for path in sorted(directory.glob("probe-*/*.log")):
                with (
                    record.directory
                    / ("stderr.log" if "stderr" in path.name else "stdout.log")
                ).open("ab") as stream:
                    stream.write(
                        ("\n[" + str(path.relative_to(directory)) + "]\n").encode()
                    )
                    stream.write(path.read_bytes())
            diagnostics = []
            for name in ("stdout.log", "stderr.log"):
                with (record.directory / name).open("rb") as stream:
                    diagnostics.extend(
                        line
                        for line in stream.read(1_000_000)
                        .decode("utf-8", "replace")
                        .splitlines()
                        if any(
                            word in line.lower()
                            for word in (
                                "overflow",
                                "underflow",
                                "overrun",
                                "underrun",
                                "late command",
                                "out of sequence",
                                "disconnect",
                            )
                        )
                    )
            with task_state_lock(self.state):
                report.update(
                    status="finished",
                    outcome=with_output_outcome(outcome, evidence),
                    process_outcome=process_outcome,
                    runtime=runtime,
                    lifecycle=lifecycle,
                    error=error,
                    **evidence,
                    driver_diagnostics=diagnostics[:100],
                    log_sha256={
                        name: _sha256(record.directory / name)
                        for name in ("stdout.log", "stderr.log")
                    },
                )
                record.save(report)
            self.workspace = None
            return report

    @staticmethod
    def read(state, run_id=None):
        report = RunRecord(state).read(run_id)
        if report["mode"] != "software":
            raise FileNotFoundError("The latest Runner record is a hardware run")
        return report
