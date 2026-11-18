"""Execute the exact delivered original graph after all DSP gates have passed."""

from gnu_radio_artifacts.attempts import execution_exclusive
from gnu_radio_artifacts.process import launch, finish

import codecs
import os
import re
import stat
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from gnu_radio_artifacts import content_id as _id
from gnu_radio_artifacts import read_object as _json
from gnu_radio_artifacts import utc_now as _now
from gnu_radio_compile.compiler import GrcCompiler
from gnu_radio_dsp_experiment.workflow import DspExperimentWorkflow
from gnu_radio_flowgraph_ir.assets import bound_asset_ids
from gnu_radio_flowgraph_ir.current import (
    require_current_ir,
    require_task_epoch,
    task_state_lock,
    write_pointer,
)
from gnu_radio_flowgraph_ir.paths import absolute_path, project_python, project_root, relative_path
from gnu_radio_grc.emitter import GrcEmitter
from gnu_radio_grc.templates import semantic_grc
from gnu_radio_review.stages import release_ready
from gnu_radio_validation import file_digest as _sha256
from gnu_radio_validation import validated

from .outputs import RunOutputs
from .lifecycle import completion_policy, graph_lifecycle


COMPLETED_OUTCOMES = {"executed", "duration_reached"}


def host_process(command, cwd, timeout, stop, callback=None, *, duration_seconds=None):
    """Supervise a host command, optionally timing a flowgraph from activation."""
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
    started = time.monotonic()
    timeout_at = started + timeout if timeout is not None else float("inf")
    duration_at = float("inf")
    offsets = [0, 0]
    decoders = [codecs.getincrementaldecoder("utf-8")("replace") for _ in range(2)]
    reason = None
    with (
        (cwd / "stdout.log").open("w+b") as out,
        (cwd / "stderr.log").open("w+b") as err,
    ):
        try:
            process = launch(command, cwd=cwd, env=env, stdout=out, stderr=err)
        except (OSError, subprocess.SubprocessError) as error:
            err.write(f"{type(error).__name__}: {error}".encode())
            return {"exit_code": None, "timed_out": False, "stopped": False,
                    "duration_reached": False,
                    "failure_kind": "startup_failed", "elapsed_seconds": time.monotonic() - started,
                    "execution_mode": "host_direct", "python_executable": command[0],
                    "stdout_log": str(cwd / "stdout.log"), "stderr_log": str(cwd / "stderr.log")}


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
                if stop.is_set():
                    reason = "stopped"
                    break
                if duration_seconds is not None and duration_at == float("inf"):
                    try:
                        activation = _json(cwd / "lifecycle.json").get("activation_monotonic")
                    except FileNotFoundError:
                        activation = None
                    if activation is not None:
                        duration_at = activation + duration_seconds
                remaining = min(timeout_at, duration_at) - time.monotonic()
                if remaining <= 0:
                    reason = "duration_reached" if duration_at < timeout_at else "timed_out"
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
        "elapsed_seconds": time.monotonic() - started,
        "execution_mode": "host_direct",
        "python_executable": command[0],
        "stdout_log": str(cwd / "stdout.log"),
        "stderr_log": str(cwd / "stderr.log"),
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
        if runtime["exit_code"] in (0, 130) and lifecycle["stop_called"] and "error" not in lifecycle:
            return "duration_reached"
        return "runtime_failed"
    return "executed" if runtime["exit_code"] == 0 else "runtime_failed"


def can_publish_outputs(outcome, runtime, lifecycle):
    return outcome in COMPLETED_OUTCOMES or bool(
        outcome == "stopped" and runtime and runtime["exit_code"] in (0, 130)
        and lifecycle and lifecycle["started"] and lifecycle["stop_called"]
        and lifecycle["wait_completed"] and "error" not in lifecycle
    )


def with_output_outcome(outcome, evidence):
    if evidence["output_status"] == "publish_failed":
        return "output_publish_failed"
    if outcome in COMPLETED_OUTCOMES and evidence["missing_outputs"]:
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
        self.duration_seconds = None if duration_seconds is None else float(duration_seconds)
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
        if self.expected_plan is not None and self.run_plan(context) != self.expected_plan:
            raise ValueError("runtime files or delivery changed after preflight; request a new confirmation")
        return context

    def run_plan(self, context):
        return {
            "lifecycle": graph_lifecycle(context.get("ir", {}), context.get("index")),
            "completion_policy": completion_policy(context, self.completion_policy),
            "python_executable": context.get("python_executable") or project_python(),
            "compile_report_id": context.get("compiled", {}).get("report_id"),
            "inputs": [{**item, "path": str(absolute_path(item["path"]))} for item in context.get("inputs", [])],
            "outputs": [{**item, "path": str(absolute_path(item["path"]))} for item in context.get("outputs", [])],
            "run_scoped_outputs": sorted(context.get("output_parameters", {})),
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
        delivery = _json(self.workflow.experiment_directory(experiment) / "delivery.json")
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
            **({"python_modules": compiled["python_modules"]} if compiled.get("python_modules") else {}),
            "grc_path": compiled["grc_path"],
            "grc_sha256": compiled["grc_sha256"],
        }
        if not release_ready(delivery, analysis) or any(delivery.get(k) != v for k, v in expected.items()):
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
                    raise ValueError(f"final execution input is missing or unreadable: {path}")
                item.update(bytes=path.stat().st_size, sha256=_sha256(path))
                if asset.get("sha256") and asset["sha256"] != item["sha256"]:
                    raise ValueError(
                        "final execution input hash differs from declared asset"
                    )
                inputs.append(item)
            else:
                if (
                    not path.parent.is_dir() or not os.access(path.parent, os.W_OK | os.X_OK)
                    or (path.exists() and not stat.S_ISREG(path.stat().st_mode))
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
            "output_parameters": GrcEmitter.recorded_output_parameters(
                ir, semantic_grc(absolute_path(compiled["grc_path"]))
            ),
        }

    @execution_exclusive
    def run(self, *, run_id=None):
        with task_state_lock(self.state):
            context = self.prepare()
        run_id = run_id or self.RUN_ID_PREFIX + uuid.uuid4().hex[:16]
        directory = self.state / "executions" / run_id
        directory.mkdir(parents=True, exist_ok=False)
        capture = RunOutputs(directory, context)
        compiled = context["compiled"]
        source = absolute_path(compiled["python_path"])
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
                "devices": [],
                "duration_seconds": self.duration_seconds,
                "completion_policy": completion_policy(context, self.completion_policy),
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
            duration_seconds=self.duration_seconds,
        )
        lifecycle = (
            _json(directory / "lifecycle.json")
            if (directory / "lifecycle.json").is_file()
            else None
        )
        outcome = process_outcome = execution_outcome(runtime, lifecycle)
        for item in context["inputs"]:
            path = absolute_path(item["path"])
            if not path.is_file() or _sha256(path) != item["sha256"]:
                outcome = "input_changed"
        if not source.is_file() or _sha256(source) != compiled["python_sha256"]:
            outcome = "artifact_changed"
        with task_state_lock(self.state):
            try:
                require_current_ir(self.state, compiled["flowgraph_ir_id"])
                require_task_epoch(self.state, self.expected_epoch)
                # Verify the user request and approvals also stayed current while running.
                self.workflow.approved()
            except (ValueError, OSError):
                outcome = "stale_evidence"
            evidence = capture.collect(publish=can_publish_outputs(outcome, runtime, lifecycle))
            report = {
                "schema_version": "final-execution/v1",
                "run_id": run_id,
                "task_id": self.task_id,
                "flowgraph_ir_id": compiled["flowgraph_ir_id"],
                "experiment_id": context["delivery"]["experiment_id"],
                "compile_report_id": compiled["report_id"],
                "python_sha256": compiled["python_sha256"],
                "duration_seconds": self.duration_seconds,
                "inputs": context["inputs"],
                **evidence,
                "runtime": runtime,
                "lifecycle": lifecycle,
                "process_outcome": process_outcome,
                "outcome": with_output_outcome(outcome, evidence),
                "recorded_at": _now(),
            }
            for key in ("stdout_log", "stderr_log"):
                report["runtime"][key + "_sha256"] = _sha256(Path(runtime[key]))
            report["report_id"] = _id("execution-report", report)
            write_pointer(directory / "report.json", report)
            write_pointer(self.state / "execution.json", report)
        return report

    @staticmethod
    def read(state, run_id=None):
        state = Path(state).resolve()
        if run_id is not None:
            if not re.fullmatch(r"execution-[0-9a-f]{16}", run_id):
                raise ValueError("invalid execution ID")
            path = state / "executions" / run_id / "report.json"
        else:
            path = state / "execution.json"
        report = _json(path)
        if (
            not re.fullmatch(r"execution-[0-9a-f]{16}", report.get("run_id", ""))
            or report.get("task_id") != state.name
        ):
            raise ValueError("final execution identity is invalid")
        content = {k: v for k, v in report.items() if k != "report_id"}
        if report["report_id"] != _id("execution-report", content):
            raise ValueError("final execution report was modified")
        directory = state / "executions" / report["run_id"]
        if _json(directory / "report.json") != report:
            raise ValueError("final execution differs from immutable history")
        for key in ("stdout_log", "stderr_log"):
            expected = directory / (
                "stdout.log" if key == "stdout_log" else "stderr.log"
            )
            if (
                report["runtime"][key] != str(expected)
                or _sha256(expected) != report["runtime"][key + "_sha256"]
            ):
                raise ValueError("final execution log was modified")
        for item in report["outputs"]:
            if item.get("exists") and item.get("capture_path"):
                path = absolute_path(item["capture_path"])
                if (
                    path.parent != directory / "outputs" or path.resolve() != path
                    or not path.is_file() or path.stat().st_size != item["bytes"]
                    or _sha256(path) != item["sha256"]
                ):
                    raise ValueError("final execution capture was modified")
        if report.get("screenshot") and (
            report["screenshot"] != str(directory / "screenshot.png")
            or _sha256(directory / "screenshot.png") != report["screenshot_sha256"]
        ):
            raise ValueError("final execution screenshot was modified")
        return report
