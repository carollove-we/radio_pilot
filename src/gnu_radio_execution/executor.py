"""Execute the exact delivered original graph after all DSP gates have passed."""

import codecs
import os
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from gnu_radio_compile.compiler import GrcCompiler, _json, _sha256
from gnu_radio_dsp_experiment.workflow import DspExperimentWorkflow, _id, _measure, _now
from gnu_radio_flowgraph_ir.current import (
    require_current_ir,
    task_state_lock,
    write_pointer,
)


def host_process(command, cwd, timeout, stop, callback=None):
    """A bounded host process with a cancellable process group and bounded live logs."""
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
    started = time.monotonic()
    offsets = [0, 0]
    decoders = [codecs.getincrementaldecoder("utf-8")("replace") for _ in range(2)]
    reason = None
    with (
        (cwd / "stdout.log").open("w+b") as out,
        (cwd / "stderr.log").open("w+b") as err,
    ):
        process = subprocess.Popen(
            command, cwd=cwd, env=env, stdout=out, stderr=err, start_new_session=True
        )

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
                if stop.is_set() or time.monotonic() - started >= timeout:
                    reason = "stopped" if stop.is_set() else "timed_out"
                    os.killpg(process.pid, signal.SIGTERM)
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait()
                    break
                stop.wait(0.1)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
            publish(final=True)
        out.flush()
        err.flush()
    return {
        "exit_code": process.returncode,
        "timed_out": reason == "timed_out",
        "stopped": reason == "stopped",
        "elapsed_seconds": time.monotonic() - started,
        "execution_mode": "host_direct",
        "python_executable": sys.executable,
        "stdout_log": str(cwd / "stdout.log"),
        "stderr_log": str(cwd / "stderr.log"),
    }


class FinalFlowgraphExecutor:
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
        timeout_seconds=30,
        gui_duration_seconds=10,
        output_callback=None,
    ):
        if not 1 <= timeout_seconds <= 600:
            raise ValueError("execution timeout must be between 1 and 600 seconds")
        if not 1 <= gui_duration_seconds <= 300:
            raise ValueError("GUI duration must be between 1 and 300 seconds")
        self.workflow = DspExperimentWorkflow(
            state_dir,
            task_id,
            block_index,
            environment,
            expected_ir_id=expected_ir_id,
            expected_experiment_id=expected_experiment_id,
            expected_review_id=expected_review_id,
        )
        self.state = self.workflow.state_dir
        self.task_id = task_id
        self.timeout = timeout_seconds
        self.gui_duration = gui_duration_seconds
        self.callback = output_callback
        self.stop_event = threading.Event()

    def stop(self):
        self.stop_event.set()

    def prepare(self):
        context = self.prepare_delivery()
        if context["hardware"]:
            raise ValueError(
                "hardware requires Hardware Preflight and explicit execution approval"
            )
        return context

    def prepare_delivery(self):
        """Verify shared delivery gates without granting permission to execute hardware."""
        experiment, review = self.workflow._approved()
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
        delivery = _json(self.workflow._stage_dir(experiment) / "delivery.json")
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
            "grc_path": compiled["grc_path"],
            "grc_sha256": compiled["grc_sha256"],
        }
        if any(delivery.get(k) != v for k, v in expected.items()):
            raise ValueError(
                "delivery differs from current verified compilation and experiment"
            )
        ir, _, index, _ = self.workflow._original()
        blocks = {b["id"]: b for b in index["blocks"]}
        hardware = ir["hardware_binding"]["required"] or any(
            blocks[n["block_id"]].get("semantics", {}).get("hardware_related")
            or n["block_id"].startswith(
                ("uhd_", "soapy_", "osmosdr_", "iio_", "audio_")
            )
            for n in ir["nodes"]
        )
        gui = any(n["block_id"].startswith("qtgui_") for n in ir["nodes"])
        if gui and self.gui_duration >= self.timeout:
            raise ValueError("GUI duration must be shorter than execution timeout")
        if (
            gui
            and not hardware
            and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
        ):
            raise ValueError("QtGUI execution requires a host display session")
        used = {
            b["asset_id"]
            for n in ir["nodes"]
            for b in n["parameters"].values()
            if b["kind"] == "asset_ref"
        }
        inputs, outputs = [], []
        for asset in ir["assets"]:
            if asset["id"] not in used:
                continue
            path = Path(os.path.expanduser(asset["path"]))
            if not path.is_absolute() or ".." in path.parts:
                raise ValueError("final execution asset paths must be absolute")
            if path.is_symlink():
                raise ValueError("final execution assets may not be symlinks")
            item = {"asset_id": asset["id"], "path": str(path)}
            if asset["direction"] == "input":
                if not path.is_file():
                    raise ValueError(f"final execution input is missing: {path}")
                item.update(bytes=path.stat().st_size, sha256=_sha256(path))
                if asset.get("sha256") and asset["sha256"] != item["sha256"]:
                    raise ValueError(
                        "final execution input hash differs from declared asset"
                    )
                inputs.append(item)
            else:
                if not path.parent.is_dir() or path.is_dir():
                    raise ValueError(
                        f"final output parent is missing or output is a directory: {path}"
                    )
                outputs.append(item)
        if len({x["path"] for x in inputs + outputs}) != len(inputs + outputs):
            raise ValueError("input and output asset paths must be distinct")
        return {
            "delivery": delivery,
            "compiled": compiled,
            "ir": ir,
            "gui": gui,
            "inputs": inputs,
            "outputs": outputs,
            "hardware": hardware,
        }

    def run(self):
        with task_state_lock(self.state):
            context = self.prepare()
        run_id = "execution-" + uuid.uuid4().hex[:16]
        directory = self.state / "executions" / run_id
        directory.mkdir(parents=True, exist_ok=False)
        compiled = context["compiled"]
        source = Path(compiled["python_path"])
        command = [sys.executable, str(source)]
        if context["gui"]:
            command = [
                sys.executable,
                "-m",
                "gnu_radio_execution.qt_worker",
                "--python",
                str(source),
                "--task-id",
                self.task_id,
                "--duration",
                str(self.gui_duration),
                "--output",
                str(directory),
            ]
        runtime = host_process(
            command, directory, self.timeout, self.stop_event, self.callback
        )
        outcome = (
            "stopped"
            if runtime["stopped"]
            else "timed_out"
            if runtime["timed_out"]
            else "runtime_failed"
            if runtime["exit_code"] != 0
            else "executed"
        )
        outputs = []
        for item in context["outputs"]:
            path = Path(item["path"])
            observation = {**item, "exists": path.is_file()}
            if path.is_file():
                metrics, error = _measure(path)
                observation.update(
                    bytes=path.stat().st_size, sha256=_sha256(path), metrics=metrics
                )
                if error:
                    observation["measurement_error"] = error
            elif outcome == "executed":
                outcome = "output_missing"
            outputs.append(observation)
        window = (
            _json(directory / "window.json")
            if (directory / "window.json").is_file()
            else None
        )
        screenshot = directory / "screenshot.png"
        if (
            context["gui"]
            and outcome == "executed"
            and not (
                window
                and window.get("window_opened")
                and window.get("screenshot_saved")
                and screenshot.is_file()
            )
        ):
            outcome = "display_failed"
        for item in context["inputs"]:
            path = Path(item["path"])
            if not path.is_file() or _sha256(path) != item["sha256"]:
                outcome = "input_changed"
        if not source.is_file() or _sha256(source) != compiled["python_sha256"]:
            outcome = "artifact_changed"
        with task_state_lock(self.state):
            try:
                require_current_ir(self.state, compiled["flowgraph_ir_id"])
                # Verify the user request and approvals also stayed current while running.
                self.workflow._approved()
            except (ValueError, OSError):
                outcome = "stale_evidence"
            report = {
                "schema_version": "final-execution/v1",
                "run_id": run_id,
                "task_id": self.task_id,
                "flowgraph_ir_id": compiled["flowgraph_ir_id"],
                "experiment_id": context["delivery"]["experiment_id"],
                "compile_report_id": compiled["report_id"],
                "python_sha256": compiled["python_sha256"],
                "inputs": context["inputs"],
                "outputs": outputs,
                "runtime": runtime,
                "gui": window,
                "screenshot": str(screenshot) if screenshot.is_file() else None,
                "screenshot_sha256": _sha256(screenshot)
                if screenshot.is_file()
                else None,
                "outcome": outcome,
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
        if report.get("screenshot") and (
            report["screenshot"] != str(directory / "screenshot.png")
            or _sha256(directory / "screenshot.png") != report["screenshot_sha256"]
        ):
            raise ValueError("final execution screenshot was modified")
        return report
