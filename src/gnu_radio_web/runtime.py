from gnu_radio_artifacts.attempts import attempt_directory, execution_lease
import asyncio
import os
from dataclasses import dataclass
from functools import partial
from uuid import uuid4

from gnu_radio_execution import FinalFlowgraphExecutor
from gnu_radio_flowgraph_ir.current import require_task_epoch, task_state_lock
from gnu_radio_hardware import HardwareExecution

from .errors import WebError


@dataclass(frozen=True)
class GraphRun:
    mode: str
    executor: FinalFlowgraphExecutor | HardwareExecution
    job: asyncio.Task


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
            output_callback=lambda stream, text: self.tasks.events.publish(
                task_id, "hardware_" + stream, text=text
            ),
        )

    async def hardware_idle(self, task_id, *, from_planner=False):
        project = self.tasks.project(task_id)
        if task_id in self.tasks.runtime_running or (
            not from_planner and await self.tasks.bridge.busy(task_id, project["session_id"])
        ):
            raise WebError("TASK_BUSY", "Task is already running", 409)

    def hardware_report(self, task_id):
        state = self.tasks.artifacts.state(task_id)
        return dict(
            running=self.graph_running(task_id, "hardware"),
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
        return self._start_graph(
            task_id, token, "hardware", executor,
            partial(executor.run, request.preflight_id, request.approval_id),
            spawn,
        )

    def final_report(self, task_id):
        state = self.tasks.artifacts.state(task_id)
        return {
            "running": self.graph_running(task_id, "software"),
            "report": FinalFlowgraphExecutor.read(state)
            if (state / "execution.json").exists()
            else None,
        }

    def final_executor(self, task_id, request):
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
            output_callback=lambda stream, text: tasks.events.publish(
                task_id, "execution_" + stream, text=text
            ),
        )

    async def start_final(self, task_id, request, *, spawn, from_planner=False):
        tasks = self.tasks
        token = await self.reserve(task_id, final=True, from_planner=from_planner)
        try:
            executor = self.final_executor(task_id, request)

            def check():
                with task_state_lock(tasks.artifacts.state(task_id)):
                    executor.prepare()

            await self.validate(check)
        except BaseException:
            self.release(task_id, token)
            raise
        return self._start_graph(task_id, token, "software", executor, executor.run, spawn)

    def _start_graph(self, task_id, token, mode, executor, execute, spawn):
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
                if mode == "software":
                    tasks.repository.run(task_id, action, "blocked", {"message": str(error)})
                tasks.events.publish(task_id, "blocked", error=str(error))
                return {"outcome": "blocked", "error": str(error)}
            except asyncio.CancelledError:
                executor.stop()
                await asyncio.shield(job)
                raise
            finally:
                self.graph_runs.pop(task_id, None)
                self.release(task_id, token)
                await tasks.refresh(task_id)

        active = GraphRun(mode, executor, spawn(run()))
        self.graph_runs[task_id] = active
        tasks.events.publish(task_id, event + "_started")
        return active

    def graph_running(self, task_id, mode):
        run = self.graph_runs.get(task_id)
        return run is not None and run.mode == mode

    def stop_graph(self, task_id, *, mode=None):
        run = self.graph_runs.get(task_id)
        if run is None or (mode is not None and run.mode != mode):
            raise WebError("EXECUTION_IDLE", "No matching flowgraph is running", 409)
        run.executor.stop()
        return run

    async def stop_with_logs(self, task_id):
        return await self.wait_with_logs(task_id, self.stop_graph(task_id))

    async def wait_with_logs(self, task_id, run: GraphRun):
        report = await asyncio.shield(run.job)
        return await asyncio.to_thread(self._execution_logs, task_id, run.mode, report)

    def _execution_logs(self, task_id, mode, report):
        run_id = report.get("run_id")
        logs = {}
        if report.get("runtime"):
            directory = "hardware-runs" if mode == "hardware" else "executions"
            for stream in ("stdout", "stderr"):
                name = f"{directory}/{run_id}/{stream}.log"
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
        return {
            "task_id": task_id,
            "run_id": run_id,
            "mode": mode,
            "outcome": report["outcome"],
            "error": report.get("error"),
            "logs": logs,
        }

    def execute(self, task_id, request):
        tasks = self.tasks
        with execution_lease(tasks.artifacts.state(task_id)), task_state_lock(tasks.artifacts.state(task_id)):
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
            # Existing context verifies clearance, latest hardware snapshot, exact core,
            # frozen fixtures and independent approvals before invoking deterministic tools.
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
                    require_task_epoch(tasks.artifacts.state(task_id), request.expected_epoch)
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
                    stage = state / "dsp-experiments" / experiment['artifact']['experiment_id'] / "simulation"
                    simulation = snapshot.get("simulation")
                    name = str(attempt_directory(stage, simulation).relative_to(state) / "runtime.log") if simulation else "missing-runtime.log"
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
