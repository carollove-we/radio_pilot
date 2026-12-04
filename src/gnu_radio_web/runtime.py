import asyncio
import os
from dataclasses import dataclass
from functools import partial
from uuid import uuid4

from gnu_radio_artifacts import content_id
from gnu_radio_artifacts.attempts import attempt_directory, execution_lease
from gnu_radio_execution import FinalFlowgraphExecutor
from gnu_radio_execution.records import RunExpired, RunRecord
from gnu_radio_flowgraph_ir.current import (
    require_task_epoch,
    task_state_lock,
)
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
        record = self._latest_report(state, "hardware")
        return dict(
            runtime=record,
            running=active is not None,
            active_run_id=active.run_id if active else None,
            active_run=self._running_state(task_id, active) if active else None,
            **{
                name: HardwareExecution.read(state, name)
                if (state / f"hardware-{name}.json").exists()
                else None
                for name in ("preflight", "approval")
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
            "report": self._latest_report(state, "software"),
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
                # Rejected gates/locks must leave the last run intact. An
                # exception after the record switched is persisted in that record.
                record = RunRecord(tasks.artifacts.state(task_id))
                persisted_this_run = False
                with task_state_lock(record.state):
                    if record.exists:
                        current = record._read()
                        if current["run_id"] == run_id:
                            stderr_path = record.directory / "stderr.log"
                            if stderr_path.is_symlink():
                                raise ValueError("Runner record files must not be symlinks")
                            with stderr_path.open("a") as stream:
                                stream.write(str(error) + "\n")
                            current.update(
                                status="finished",
                                outcome="blocked",
                                process_outcome="runtime_failed",
                                error=str(error),
                            )
                            from gnu_radio_validation import file_digest

                            current["log_sha256"] = {
                                name: file_digest(record.directory / name)
                                for name in ("stdout.log", "stderr.log")
                            }
                            report = record.save(current)
                            persisted_this_run = True
                if persisted_this_run:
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

    @staticmethod
    def _latest_report(state, mode):
        try:
            record = RunRecord(state)
        except FileNotFoundError:
            return None
        if not record.exists:
            return None
        report = record.read()
        if report["mode"] != mode:
            return None
        if report.get("status") != "finished" and not record.owner_alive(report):
            report = {**report, "status": "interrupted"}
        return report

    async def stop_with_logs(self, task_id, run_id):
        run = self.graph_runs.get(task_id)
        if run is not None and run.run_id == run_id:
            run.executor.stop()
            return {"status": "finished", **await self.wait_with_logs(task_id, run)}
        result = await self.get_run(task_id, run_id)
        if result["status"] in {"running", "starting", "awaiting_window_close"}:
            raise WebError(
                "RUN_NOT_OWNED", "This server does not own the active Runner", 409
            )
        return result

    async def wait_for_start(self, task_id, run):
        return await self._active_run(task_id, run, wait_for_start=True)

    async def get_run(self, task_id, run_id=None):
        run = self.graph_runs.get(task_id)
        if run is not None and (run_id is None or run.run_id == run_id):
            return await self._active_run(task_id, run)
        return await asyncio.to_thread(self._stored_run, task_id, run_id)

    async def _active_run(self, task_id, run, *, wait_for_start=False):
        while not run.job.done():
            current = await asyncio.to_thread(self._running_state, task_id, run)
            if current["status"] == "finished":
                break
            if not wait_for_start or current["status"] != "starting":
                return {
                    **current,
                    "logs": await asyncio.to_thread(
                        self._log_tails, task_id, run.mode, run.run_id, True
                    ),
                }
            await asyncio.wait({run.job}, timeout=0.1)
        return {"status": "finished", **await self.wait_with_logs(task_id, run)}

    def _running_state(self, task_id, run):
        record = RunRecord(self.tasks.artifacts.state(task_id))
        report = record.read() if record.exists else {}
        if report.get("run_id") != run.run_id:
            report = {}
        return {
            "status": report.get("status", "starting"),
            "task_id": task_id,
            "mode": run.mode,
            "run_id": run.run_id,
            "lifecycle": report.get("lifecycle"),
        }

    def _stored_run(self, task_id, run_id):
        record = RunRecord(self.tasks.artifacts.state(task_id))
        if not record.exists:
            if run_id is not None:
                raise WebError(
                    "RUN_NOT_FOUND",
                    "No current Runner record belongs to this task",
                    404,
                )
            return {"status": "idle", "task_id": task_id, "run_id": None}
        report = record.read(run_id)
        status = report["status"]
        if status != "finished" and not record.owner_alive(report):
            status = "interrupted"
        return {
            "status": status,
            **self._execution_logs(task_id, report["mode"], report),
        }

    async def wait_with_logs(self, task_id, run: GraphRun):
        report = await asyncio.shield(run.job)
        return await asyncio.to_thread(self._execution_logs, task_id, run.mode, report)

    def _execution_logs(self, task_id, mode, report):
        record = RunRecord(self.tasks.artifacts.state(task_id))
        persisted = report.get("status") is not None
        if persisted:
            record.read(report["run_id"])
        timeout = (report.get("runtime") or {}).get("startup_timeout")
        return {
            "task_id": task_id,
            "run_id": report.get("run_id"),
            "mode": mode,
            "outcome": report["outcome"],
            "process_outcome": report.get("process_outcome", report["outcome"]),
            "lifecycle": report.get("lifecycle"),
            "duration_seconds": report.get("duration_seconds"),
            "output_status": report.get("output_status"),
            "missing_outputs": report.get("missing_outputs", []),
            "incomplete_outputs": report.get("incomplete_outputs", []),
            "outputs": report.get("outputs", []),
            "report_path": "runner/report.json" if persisted else None,
            "record_directory": report.get("record_directory"),
            "error": report.get("error") or report.get("output_error"),
            **({"startup_timeout": timeout} if timeout else {}),
            "logs": self._log_tails(task_id, mode, report["run_id"])
            if persisted
            else {},
        }

    def _log_tails(self, task_id, mode, run_id, pending=False):
        state = self.tasks.artifacts.state(task_id)
        record = RunRecord(state)
        with task_state_lock(state):
            if not record.exists:
                return {}
            current = record._read()
            if current["run_id"] != run_id:
                if pending:
                    return {}
                raise RunExpired()
            logs = {}
            for stream in ("stdout", "stderr"):
                path = record.directory / (stream + ".log")
                if not path.is_file():
                    continue
                with path.open("rb") as handle:
                    size = handle.seek(0, os.SEEK_END)
                    offset = max(0, size - 8_192)
                    handle.seek(offset)
                    logs[stream] = {
                        "path": "runner/" + path.name,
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
