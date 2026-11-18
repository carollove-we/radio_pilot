from gnu_radio_artifacts.attempts import attempt_directory, execution_lease
import asyncio
import os
import re
from dataclasses import dataclass
from functools import partial
from uuid import uuid4

from gnu_radio_execution import FinalFlowgraphExecutor
from gnu_radio_flowgraph_ir.current import (
    require_task_epoch,
    task_state_lock,
    write_pointer,
)
from gnu_radio_artifacts import content_id, read_object
from gnu_radio_hardware import HardwareExecution

from .errors import WebError


@dataclass(frozen=True)
class GraphRun:
    mode: str
    executor: FinalFlowgraphExecutor | HardwareExecution
    job: asyncio.Task
    run_id: str


class Runtime:
    def __init__(self, tasks):
        self.tasks = tasks
        self.graph_runs: dict[str, GraphRun] = {}
        self.reservations = {}
        self.reservation_locks = {}

    async def reserve(self, task_id, *, final=False, from_planner=False):
        async with self.reservation_locks.setdefault(task_id, asyncio.Lock()):
            await self.hardware_idle(task_id, from_planner=from_planner)
            token = uuid4().hex
            self.reservations[task_id] = token
            self.tasks.runtime_running.add(task_id)
            if final:
                self.tasks.final_running.add(task_id)
            return token

    @staticmethod
    async def validate(check):
        job = asyncio.create_task(asyncio.to_thread(check))
        try:
            return await asyncio.shield(job)
        except asyncio.CancelledError:
            try:
                await asyncio.shield(job)
            finally:
                raise

    def release(self, task_id, token):
        if self.reservations.get(task_id) == token:
            self.reservations.pop(task_id)
            self.tasks.runtime_running.discard(task_id)
            self.tasks.final_running.discard(task_id)

    def hardware(self, task_id, request):
        return HardwareExecution(
            self.tasks.artifacts.state(task_id),
            task_id,
            self.tasks.settings.index,
            self.tasks.settings.environment,
            expected_epoch=request.expected_epoch,
            expected_ir_id=request.base_ir_id,
            expected_experiment_id=request.experiment_id,
            expected_review_id=request.review_id,
            duration_seconds=request.duration_seconds,
            completion_policy=request.completion_policy,
            output_callback=lambda stream, text: self.tasks.events.publish(
                task_id, "hardware_" + stream, text=text
            ),
        )

    async def hardware_idle(self, task_id, *, from_planner=False):
        project = self.tasks.project(task_id)
        if task_id in self.tasks.runtime_running or (
            not from_planner
            and await self.tasks.bridge.busy(task_id, project["session_id"])
        ):
            raise WebError("TASK_BUSY", "Task is already running", 409)

    def hardware_report(self, task_id):
        state = self.tasks.artifacts.state(task_id)
        active = self.graph_runs.get(task_id)
        active = active if active and active.mode == "hardware" else None
        return dict(
            running=active is not None,
            active_run_id=active.run_id if active else None,
            active_run=self._running_state(task_id, active) if active else None,
            **{
                name: HardwareExecution.read(state, name)
                if (state / f"hardware-{name}.json").exists()
                else None
                for name in ("preflight", "approval", "runtime")
            },
        )

    async def preflight(self, task_id, request, *, from_planner=False):
        token = await self.reserve(task_id, final=True, from_planner=from_planner)
        try:
            report = await self.validate(self.hardware(task_id, request).preflight)
            self.tasks.repository.run(
                task_id,
                "hardware_preflight",
                "passed" if report["passed"] else "blocked",
                report,
            )
            self.tasks.events.publish(task_id, "hardware_preflight", report=report)
            return report
        finally:
            self.release(task_id, token)

    async def approve_hardware(self, task_id, request, *, from_planner=False):
        await self.hardware_idle(task_id, from_planner=from_planner)
        approval = await asyncio.to_thread(
            self.hardware(task_id, request).approve,
            request.preflight_id,
            confirmed=request.confirmed,
            transmit_confirmed=request.transmit_confirmed,
        )
        self.tasks.events.publish(task_id, "hardware_approval", approval=approval)
        self.tasks.repository.activity(
            task_id,
            "hardware-approved",
            event_key=approval["approval_id"],
            occurred_at=approval["approved_at"],
        )
        return approval

    async def start_hardware(self, task_id, request, *, spawn, from_planner=False):
        token = await self.reserve(task_id, final=True, from_planner=from_planner)
        try:
            executor = self.hardware(task_id, request)

            def check():
                with task_state_lock(executor.state):
                    executor.check_approval(request.preflight_id, request.approval_id)

            await self.validate(check)
        except BaseException:
            self.release(task_id, token)
            raise
        run_id = executor.RUN_ID_PREFIX + uuid4().hex[:16]
        return self._start_graph(
            task_id,
            token,
            "hardware",
            executor,
            partial(
                executor.run, request.preflight_id, request.approval_id, run_id=run_id
            ),
            spawn,
            run_id=run_id,
        )

    def final_report(self, task_id):
        state = self.tasks.artifacts.state(task_id)
        active = self.graph_runs.get(task_id)
        active = active if active and active.mode == "software" else None
        return {
            "running": active is not None,
            "active_run_id": active.run_id if active else None,
            "active_run": self._running_state(task_id, active) if active else None,
            "report": FinalFlowgraphExecutor.read(state)
            if (state / "execution.json").exists()
            else None,
        }

    def final_executor(self, task_id, request, *, expected_plan=None):
        tasks = self.tasks
        return FinalFlowgraphExecutor(
            tasks.artifacts.state(task_id),
            task_id,
            tasks.settings.index,
            tasks.settings.environment,
            expected_epoch=request.expected_epoch,
            expected_ir_id=request.base_ir_id,
            expected_experiment_id=request.experiment_id,
            expected_review_id=request.review_id,
            duration_seconds=request.duration_seconds,
            completion_policy=request.completion_policy,
            expected_plan=expected_plan,
            output_callback=lambda stream, text: tasks.events.publish(
                task_id, "execution_" + stream, text=text
            ),
        )

    async def start_final(
        self, task_id, request, *, spawn, from_planner=False, expected_plan=None
    ):
        tasks = self.tasks
        token = await self.reserve(task_id, final=True, from_planner=from_planner)
        try:
            executor = self.final_executor(
                task_id, request, expected_plan=expected_plan
            )

            def check():
                with task_state_lock(tasks.artifacts.state(task_id)):
                    executor.prepare()

            await self.validate(check)
        except BaseException:
            self.release(task_id, token)
            raise
        run_id = executor.RUN_ID_PREFIX + uuid4().hex[:16]
        return self._start_graph(
            task_id,
            token,
            "software",
            executor,
            partial(executor.run, run_id=run_id),
            spawn,
            run_id=run_id,
        )

    def _start_graph(
        self, task_id, token, mode, executor, execute, spawn, *, run_id=None
    ):
        tasks = self.tasks
        event = "hardware" if mode == "hardware" else "execution"
        action = "hardware_execute" if mode == "hardware" else "execute_final"

        async def run():
            job = asyncio.create_task(asyncio.to_thread(execute))
            try:
                report = await asyncio.shield(job)
                tasks.repository.run(task_id, action, report["outcome"], report)
                tasks.events.publish(task_id, event + "_result", report=report)
                return report
            except (OSError, ValueError, RuntimeError, WebError) as error:
                report = {
                    "outcome": "blocked",
                    "error": str(error),
                    "run_id": run_id,
                    "task_id": task_id,
                    "mode": mode,
                }
                report["status_id"] = content_id("runner-error", report)
                directory = (
                    tasks.artifacts.state(task_id)
                    / ("hardware-runs" if mode == "hardware" else "executions")
                    / run_id
                )
                write_pointer(directory / "runner-error.json", report)
                tasks.repository.run(task_id, action, "blocked", report)
                tasks.events.publish(
                    task_id, "blocked", error=str(error), run_id=run_id
                )
                return report
            except asyncio.CancelledError:
                executor.stop()
                await asyncio.shield(job)
                raise
            finally:
                self.graph_runs.pop(task_id, None)
                self.release(task_id, token)
                await tasks.refresh(task_id)

        active = GraphRun(mode, executor, spawn(run()), run_id)
        self.graph_runs[task_id] = active
        tasks.events.publish(task_id, event + "_started", run_id=run_id)
        return active

    async def stop_with_logs(self, task_id, run_id):
        run = self.graph_runs.get(task_id)
        if run is not None and run.run_id == run_id:
            run.executor.stop()
            return {"status": "finished", **await self.wait_with_logs(task_id, run)}
        # Never stop a newer run when an older run has already finished.
        return await self.get_run(task_id, run_id)

    async def get_run(self, task_id, run_id=None):
        run = self.graph_runs.get(task_id)
        if run is not None and (run_id is None or run.run_id == run_id):
            if run.job.done():
                return {"status": "finished", **await self.wait_with_logs(task_id, run)}
            return {
                **self._running_state(task_id, run),
                "logs": await asyncio.to_thread(
                    self._log_tails, task_id, run.mode, run.run_id
                ),
            }
        return await asyncio.to_thread(self._stored_run, task_id, run_id)

    def _running_state(self, task_id, run):
        base = (
            self.tasks.artifacts.state(task_id)
            / ("hardware-runs" if run.mode == "hardware" else "executions")
            / run.run_id
        )
        try:
            lifecycle = read_object(base / "lifecycle.json")
        except FileNotFoundError:
            lifecycle = {}
        return {
            "status": (
                "awaiting_window_close"
                if lifecycle.get("wait_completed") and lifecycle.get("window_opened")
                else "running"
                if lifecycle.get("started")
                else "starting"
            ),
            "task_id": task_id,
            "mode": run.mode,
            "run_id": run.run_id,
            "lifecycle": lifecycle,
        }

    def _stored_run(self, task_id, run_id):
        state = self.tasks.artifacts.state(task_id)
        if run_id is None:
            candidates = [
                path
                for directory, pattern in (
                    ("executions", r"execution-[0-9a-f]{16}"),
                    ("hardware-runs", r"hardware-run-[0-9a-f]{16}"),
                )
                for path in (state / directory).glob("*")
                if path.is_dir() and re.fullmatch(pattern, path.name)
            ]
            if not candidates:
                return {"status": "idle", "task_id": task_id, "run_id": None}
            run_id = max(candidates, key=lambda path: path.stat().st_mtime_ns).name
        if not re.fullmatch(r"(execution|hardware-run)-[0-9a-f]{16}", run_id):
            raise ValueError("Invalid run ID")
        mode = "software" if run_id.startswith("execution-") else "hardware"
        directory = (
            state / ("executions" if mode == "software" else "hardware-runs") / run_id
        )
        try:
            report = (
                FinalFlowgraphExecutor.read(state, run_id)
                if mode == "software"
                else HardwareExecution.read(state, "runtime", run_id)
            )
        except FileNotFoundError:
            if (directory / "report.json").is_file():
                raise  # Missing or modified report evidence is not an interrupted run.
            if (directory / "runner-error.json").exists():
                report = read_object(directory / "runner-error.json")
                content = {
                    key: value for key, value in report.items() if key != "status_id"
                }
                if (
                    report.get("status_id") != content_id("runner-error", content)
                    or report.get("task_id") != task_id
                    or report.get("run_id") != run_id
                ):
                    raise ValueError("Runner failure identity or evidence changed")
            elif directory.is_dir():
                return {
                    "status": "interrupted",
                    "task_id": task_id,
                    "mode": mode,
                    "run_id": run_id,
                    "error": "Runner ownership ended without a final report; completion is unverified.",
                    "logs": self._log_tails(task_id, mode, run_id),
                }
            else:
                raise WebError(
                    "RUN_NOT_FOUND",
                    "Run does not belong to this task or no longer exists",
                    404,
                )
        if report.get("run_id") != run_id:
            raise ValueError("Stored report belongs to another run")
        return {"status": "finished", **self._execution_logs(task_id, mode, report)}

    async def wait_with_logs(self, task_id, run: GraphRun):
        report = await asyncio.shield(run.job)
        return await asyncio.to_thread(self._execution_logs, task_id, run.mode, report)

    def _execution_logs(self, task_id, mode, report):
        run_id = report.get("run_id")
        directory = "hardware-runs" if mode == "hardware" else "executions"
        base = f"{directory}/{run_id}"
        return {
            "task_id": task_id,
            "run_id": run_id,
            "mode": mode,
            "outcome": report["outcome"],
            "process_outcome": report.get("process_outcome", report["outcome"]),
            "lifecycle": report.get("lifecycle"),
            "duration_seconds": report.get("duration_seconds"),
            "output_status": report.get("output_status"),
            "missing_outputs": report.get("missing_outputs", []),
            "outputs": report.get("outputs", []),
            "report_path": f"{base}/report.json"
            if report.get("report_id")
            else f"{base}/runner-error.json"
            if report.get("status_id")
            else None,
            "error": report.get("error") or report.get("output_error"),
            "logs": self._log_tails(task_id, mode, run_id),
        }

    def _log_tails(self, task_id, mode, run_id):
        directory = "hardware-runs" if mode == "hardware" else "executions"
        logs = {}
        for stream in ("stdout", "stderr"):
            name = f"{directory}/{run_id}/{stream}.log"
            if not (self.tasks.artifacts.state(task_id) / name).is_file():
                continue
            path = self.tasks.artifacts.path(task_id, name)
            with path.open("rb") as handle:
                size = handle.seek(0, os.SEEK_END)
                offset = max(0, size - 8_192)
                handle.seek(offset)
                logs[stream] = {
                    "path": name,
                    "content": handle.read(8_192).decode("utf-8", errors="replace"),
                    "truncated": offset > 0,
                }
        return logs

    def execute(self, task_id, request):
        tasks = self.tasks
        with (
            execution_lease(tasks.artifacts.state(task_id)),
            task_state_lock(tasks.artifacts.state(task_id)),
        ):
            require_task_epoch(tasks.artifacts.state(task_id), request.expected_epoch)
            workflow = tasks.workflow(
                task_id,
                expected_ir_id=request.base_ir_id,
                expected_experiment_id=request.experiment_id,
                expected_review_id=request.review_id,
                output_callback=lambda stream, text: tasks.events.publish(
                    task_id, "simulation_" + stream, text=text
                ),
            )
            # Verify the current clearance, frozen environment and approved experiment.
            workflow.approved()
            if request.action == "simulate":
                workflow.generate()
                compiled = workflow.compile(retry=request.retry)
                tasks.events.publish(task_id, "compile_result", report=compiled)
                if compiled["outcome"] != "compiled":
                    return compiled
                return workflow.run(retry=request.retry)
            return workflow.finalize(retry=request.retry)

    async def start(self, task_id, request):
        tasks = self.tasks
        token = await self.reserve(task_id)
        try:
            # Validate gates synchronously before accepting a background job.
            def check():
                with task_state_lock(tasks.artifacts.state(task_id)):
                    require_task_epoch(
                        tasks.artifacts.state(task_id), request.expected_epoch
                    )
                    tasks.workflow(
                        task_id,
                        expected_ir_id=request.base_ir_id,
                        expected_experiment_id=request.experiment_id,
                        expected_review_id=request.review_id,
                    ).approved()

            await self.validate(check)
        except BaseException:
            self.release(task_id, token)
            raise
        tasks.runtime_running.add(task_id)
        tasks.events.publish(
            task_id,
            "simulation_started" if request.action == "simulate" else "compile_started",
        )

        async def run():
            job = asyncio.create_task(asyncio.to_thread(self.execute, task_id, request))
            try:
                result = await asyncio.shield(job)
                tasks.repository.run(
                    task_id,
                    request.action,
                    result.get("outcome", result.get("route", "finished")),
                    result,
                )
                tasks.events.publish(
                    task_id,
                    "simulation_result"
                    if request.action == "simulate"
                    else "compile_result",
                    report=result,
                )
                snapshot = await asyncio.to_thread(tasks.snapshot, task_id)
                experiment = (
                    snapshot.get("context", {}).get("experiment")
                    if snapshot.get("context")
                    else None
                )
                if experiment:
                    state = tasks.artifacts.state(task_id)
                    stage = (
                        state
                        / "dsp-experiments"
                        / experiment["artifact"]["experiment_id"]
                        / "simulation"
                    )
                    simulation = snapshot.get("simulation")
                    name = (
                        str(
                            attempt_directory(stage, simulation).relative_to(state)
                            / "runtime.log"
                        )
                        if simulation
                        else "missing-runtime.log"
                    )
                    try:
                        tasks.events.publish(
                            task_id,
                            "simulation_log",
                            log=tasks.artifacts.read(task_id, name)["content"],
                        )
                    except WebError:
                        pass
            except asyncio.CancelledError:
                # The thread still owns the reservation until it has stopped.
                try:
                    await asyncio.shield(job)
                finally:
                    raise
            except (ValueError, OSError, RuntimeError, WebError) as error:
                tasks.repository.run(
                    task_id, request.action, "blocked", {"message": str(error)}
                )
                tasks.events.publish(task_id, "blocked", error=str(error))
            finally:
                self.release(task_id, token)
                await tasks.refresh(task_id)

        return run()
