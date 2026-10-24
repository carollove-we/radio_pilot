from gnu_radio_artifacts.attempts import attempt_directory, execution_lease
import asyncio
from uuid import uuid4

from gnu_radio_execution import FinalFlowgraphExecutor
from gnu_radio_flowgraph_ir.current import require_task_epoch, task_state_lock
from gnu_radio_hardware import HardwareExecution

from .errors import WebError


class Runtime:
    def __init__(self, tasks):
        self.tasks = tasks
        self.executors = {}
        self.hardware_executors = {}
        self.reservations = {}
        self.reservation_locks = {}

    async def reserve(self, task_id, *, final=False):
        async with self.reservation_locks.setdefault(task_id, asyncio.Lock()):
            await self.hardware_idle(task_id)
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
            output_callback=lambda stream, text: self.tasks.events.publish(
                task_id, "hardware_" + stream, text=text
            ),
        )

    async def hardware_idle(self, task_id):
        project = self.tasks.project(task_id)
        if task_id in self.tasks.runtime_running or await self.tasks.bridge.busy(
            task_id, project["session_id"]
        ):
            raise WebError("TASK_BUSY", "Task is already running", 409)

    def hardware_report(self, task_id):
        state = self.tasks.artifacts.state(task_id)
        return dict(
            running=task_id in self.hardware_executors,
            **{
                name: HardwareExecution.read(state, name)
                if (state / f"hardware-{name}.json").exists()
                else None
                for name in ("preflight", "approval", "runtime")
            },
        )

    async def preflight(self, task_id, request):
        token = await self.reserve(task_id, final=True)
        try:
            report = await asyncio.to_thread(self.hardware(task_id, request).preflight)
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

    async def approve_hardware(self, task_id, request):
        await self.hardware_idle(task_id)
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

    async def start_hardware(self, task_id, request):
        token = await self.reserve(task_id, final=True)
        try:
            executor = self.hardware(task_id, request)

            def check():
                with task_state_lock(executor.state):
                    executor.check_approval(request.preflight_id, request.approval_id)

            await self.validate(check)
        except BaseException:
            self.release(task_id, token)
            raise
        self.hardware_executors[task_id] = executor
        self.tasks.runtime_running.add(task_id)
        self.tasks.final_running.add(task_id)
        self.tasks.events.publish(task_id, "hardware_started")

        async def run():
            job = asyncio.create_task(
                asyncio.to_thread(
                    executor.run, request.preflight_id, request.approval_id
                )
            )
            try:
                report = await asyncio.shield(job)
                self.tasks.repository.run(
                    task_id, "hardware_execute", report["outcome"], report
                )
                self.tasks.events.publish(task_id, "hardware_result", report=report)
            except (OSError, ValueError, RuntimeError) as error:
                self.tasks.events.publish(task_id, "blocked", error=str(error))
            except asyncio.CancelledError:
                executor.stop()
                await asyncio.shield(job)
                raise
            finally:
                self.hardware_executors.pop(task_id, None)
                self.release(task_id, token)
                await self.tasks.refresh(task_id)

        return run()

    def stop_hardware(self, task_id):
        executor = self.hardware_executors.get(task_id)
        if executor is None:
            raise WebError("EXECUTION_IDLE", "No hardware graph is running", 409)
        executor.stop()
        return {"stopping": True}

    def final_report(self, task_id):
        state = self.tasks.artifacts.state(task_id)
        return {
            "running": task_id in self.executors,
            "report": FinalFlowgraphExecutor.read(state)
            if (state / "execution.json").exists()
            else None,
        }

    async def start_final(self, task_id, request):
        tasks = self.tasks
        token = await self.reserve(task_id, final=True)
        try:
            executor = FinalFlowgraphExecutor(
                tasks.artifacts.state(task_id),
                task_id,
                tasks.settings.index,
                tasks.settings.environment,
                expected_epoch=request.expected_epoch,
                expected_ir_id=request.base_ir_id,
                expected_experiment_id=request.experiment_id,
                expected_review_id=request.review_id,
                output_callback=lambda stream, text: tasks.events.publish(
                    task_id, "execution_" + stream, text=text
                ),
            )

            def check():
                with task_state_lock(tasks.artifacts.state(task_id)):
                    executor.prepare()

            await self.validate(check)
        except BaseException:
            self.release(task_id, token)
            raise
        self.executors[task_id] = executor
        tasks.runtime_running.add(task_id)
        tasks.final_running.add(task_id)
        tasks.events.publish(task_id, "execution_started")

        async def run():
            job = asyncio.create_task(asyncio.to_thread(executor.run))
            try:
                report = await asyncio.shield(job)
                tasks.repository.run(
                    task_id, "execute_final", report["outcome"], report
                )
                tasks.events.publish(task_id, "execution_result", report=report)
            except (OSError, ValueError, RuntimeError, WebError) as error:
                tasks.repository.run(
                    task_id, "execute_final", "blocked", {"message": str(error)}
                )
                tasks.events.publish(task_id, "blocked", error=str(error))
            except asyncio.CancelledError:
                executor.stop()
                await asyncio.shield(job)
                raise
            finally:
                self.executors.pop(task_id, None)
                self.release(task_id, token)
                await tasks.refresh(task_id)

        return run()

    def stop_final(self, task_id):
        executor = self.executors.get(task_id)
        if executor is None:
            raise WebError("EXECUTION_IDLE", "No final graph is running", 409)
        executor.stop()
        return {"stopping": True}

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
