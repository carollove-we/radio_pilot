import asyncio
from urllib.parse import urlsplit

from fastapi import APIRouter, Query, Response, WebSocket, WebSocketDisconnect

from gnu_radio_review.designs import DesignStore, conversation_state

from .credentials import Credentials
from .errors import WebError
from .llm_usage import usage_summary
from .models import (
    ApiConnection,
    CreateProject,
    Execute,
    FinalExecute,
    GraphOperations,
    HardwareApproval,
    HardwarePreflight,
    HardwareRun,
    Layout,
    Message,
    PlannerRunRequest,
    ProjectEdit,
    QuestionReply,
    RunStop,
)
from .planner_run import PlannerRun, WaitingRun
from .tasks import TEMPLATES

ALLOWED_ORIGINS = {
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:8000",
    "http://127.0.0.1:8000",
    "http://localhost:8010",
    "http://127.0.0.1:8010",
}


def allowed_origin(origin, host):
    if not origin or origin in ALLOWED_ORIGINS:
        return True
    parsed = urlsplit(origin)
    return (
        parsed.scheme in {"http", "https"}
        and parsed.hostname in {"localhost", "127.0.0.1"}
        and parsed.netloc == host
    )


def routes(tasks, runtime, spawn):
    router = APIRouter(prefix="/api")
    credentials = Credentials(tasks.bridge, tasks.settings.root)
    planner_run = PlannerRun(runtime, spawn)

    @router.get("/settings/connection")
    async def connection_status(response: Response):
        response.headers["Cache-Control"] = "no-store"
        return await credentials.status()

    @router.put("/settings/connection")
    async def save_connection(request: ApiConnection, response: Response):
        response.headers["Cache-Control"] = "no-store"
        return await credentials.configure(request)

    @router.delete("/settings/connection")
    async def clear_connection(response: Response):
        response.headers["Cache-Control"] = "no-store"
        return await credentials.clear()

    @router.get("/health")
    async def health():
        return {
            "status": "ok",
            "runtime_mode": "host_direct",
            "agent_runtime": "OpenCode",
        }

    @router.get("/templates")
    async def templates():
        return TEMPLATES

    @router.get("/registry")
    async def registry(q: str = "", category: str = ""):
        index = tasks.graph.catalog()
        blocks = index["blocks"]
        categories = sorted({b.get("category", "") for b in blocks})
        query = q.casefold()
        matched = [
            b
            for b in blocks
            if (not category or b.get("category") == category)
            and (
                not query
                or query
                in " ".join(
                    str(b.get(k, ""))
                    for k in ("id", "label", "category", "documentation")
                ).casefold()
            )
        ]
        return {
            "snapshot_id": index["snapshot_id"],
            "categories": categories,
            "blocks": matched,
            "total": len(blocks),
        }

    @router.get("/projects")
    async def projects(
        limit: int | None = Query(None, ge=1, le=100),
        before: str | None = Query(None, min_length=1, max_length=512),
        archived: bool = False,
    ):
        if limit is not None:
            return await asyncio.to_thread(
                tasks.repository.recent_page, limit, before, archived
            )
        tasks.discover()
        result = []
        for project in tasks.repository.list():
            try:
                snapshot = await asyncio.to_thread(
                    tasks.conversation_snapshot, project["task_id"]
                )
                result.append(
                    {
                        **project,
                        "status": snapshot["status"],
                        "simulation": snapshot["stages"]["simulation"]["status"],
                        "delivery": snapshot["stages"]["delivery"]["status"],
                    }
                )
            except (ValueError, OSError, WebError) as error:
                result.append(
                    {
                        **project,
                        "status": "blocked",
                        "simulation": "blocked",
                        "delivery": "pending",
                        "error": str(error),
                    }
                )
        return result

    @router.post("/projects", status_code=201)
    async def create(request: CreateProject):
        return await tasks.create(request)

    @router.patch("/projects/{task_id}")
    async def edit(task_id: str, request: ProjectEdit):
        tasks.project(task_id)
        tasks.repository.update(task_id, **request.model_dump())
        return tasks.project(task_id)

    @router.delete("/projects/{task_id}")
    async def delete(task_id: str):
        tasks.project(task_id)
        tasks.repository.delete(task_id)
        return {"deleted": "metadata", "artifacts_preserved": True}

    @router.get("/tasks/{task_id}")
    async def state(task_id: str):
        return await asyncio.to_thread(tasks.conversation_snapshot, task_id)

    @router.post("/tasks/{task_id}/validate")
    async def validate(task_id: str):
        tasks.project(task_id)
        return await asyncio.to_thread(tasks.graph.validate_current, task_id)

    @router.post("/tasks/{task_id}/operations")
    async def operations(task_id: str, request: GraphOperations):
        tasks.project(task_id)
        result = await asyncio.to_thread(tasks.graph.mutate, task_id, request)
        tasks.events.publish(task_id, "ir_updated", **result)
        await tasks.refresh(task_id)
        return result

    @router.get("/tasks/{task_id}/layout")
    async def get_layout(task_id: str, ir_id: str):
        tasks.project(task_id)
        return tasks.repository.layout(task_id, ir_id)

    @router.put("/tasks/{task_id}/layout")
    async def layout(task_id: str, request: Layout):
        tasks.project(task_id)
        tasks.repository.save_layout(task_id, request)
        return {"saved": True, "semantic_change": False}

    @router.get("/tasks/{task_id}/artifacts")
    async def artifacts(task_id: str):
        tasks.project(task_id)
        return tasks.artifacts.list(task_id)

    @router.get("/tasks/{task_id}/artifact")
    async def artifact(task_id: str, path: str):
        tasks.project(task_id)
        return tasks.artifacts.read(task_id, path)

    @router.get("/tasks/{task_id}/llm-usage")
    async def llm_usage(task_id: str):
        project = tasks.project(task_id)
        return await asyncio.to_thread(
            usage_summary,
            tasks.settings.root,
            project.get("conversation_id", task_id),
            project["session_id"],
        )

    @router.get("/tasks/{task_id}/messages")
    async def messages(
        task_id: str,
        limit: int | None = Query(None, ge=1, le=50),
        before: str | None = Query(None, min_length=1, max_length=256),
    ):
        session = tasks.project(task_id)["session_id"]
        if limit is not None:
            return await tasks.bridge.message_page(session, limit=limit, before=before)
        return await tasks.bridge.messages(session)

    @router.get("/tasks/{task_id}/agents")
    async def agents(task_id: str):
        return await tasks.bridge.agents(task_id, tasks.project(task_id)["session_id"])

    @router.get("/tasks/{task_id}/agents/{session_id}")
    async def agent_events(
        task_id: str,
        session_id: str,
        before: str | None = None,
        since: int | None = None,
        until: int | None = None,
    ):
        return await tasks.bridge.agent_events(
            task_id,
            tasks.project(task_id)["session_id"],
            session_id,
            before=before,
            since=since,
            until=until,
        )

    @router.post("/tasks/{task_id}/messages", status_code=202)
    async def message(task_id: str, request: Message):
        await tasks.message(task_id, request.text)
        return {"accepted": True}

    @router.get("/tasks/{task_id}/designs")
    async def designs(task_id: str):
        tasks.project(task_id)
        return DesignStore(conversation_state(tasks.artifacts.state(task_id))).catalog()

    @router.post("/tasks/{task_id}/designs/select")
    async def select_design(task_id: str, request: dict):
        project = tasks.project(task_id)
        if await tasks.bridge.busy(task_id, project["session_id"]):
            raise WebError(
                "TASK_BUSY",
                "Wait for the current Agent turn before switching designs",
                409,
            )
        store = DesignStore(conversation_state(tasks.artifacts.state(task_id)))
        return store.select(
            request["design_id"], request.get("expected_active_design_id")
        )

    @router.post("/tasks/{task_id}/continue", status_code=202)
    async def continue_task(task_id: str):
        await tasks.continue_task(task_id)
        return {"accepted": True}

    @router.post("/tasks/{task_id}/agent/stop")
    async def stop_agent(task_id: str):
        result = await tasks.stop_agent(task_id)
        spawn(tasks.refresh(task_id))
        return result

    @router.post("/tasks/{task_id}/review", status_code=202)
    async def review(task_id: str):
        await tasks.continue_task(task_id, review_only=True)
        return {"accepted": True, "scope": "original_review"}

    @router.get("/tasks/{task_id}/questions")
    async def questions(task_id: str):
        session = tasks.project(task_id)["session_id"]
        if getattr(tasks.bridge, "available", True) is False:
            return []
        try:
            return planner_run.present_questions(
                session, await tasks.bridge.questions(session)
            )
        except WebError as error:
            if error.code == "OPENCODE_UNAVAILABLE":
                return []
            raise

    @router.post("/tasks/{task_id}/questions/{request_id}")
    async def answer(task_id: str, request_id: str, request: QuestionReply):
        result = await tasks.bridge.answer(
            tasks.project(task_id)["session_id"], request_id, request.answers
        )
        tasks.repository.activity(
            task_id, "question-answered", event_key=f"question:{request_id}"
        )
        return result

    @router.post("/tasks/{task_id}/execute", status_code=202)
    async def execute(task_id: str, request: Execute):
        async with tasks.locks.setdefault(task_id, asyncio.Lock()):
            job = await runtime.start(task_id, request)
            spawn(job)
        return {"accepted": True}

    @router.get("/tasks/{task_id}/runs")
    async def runs(task_id: str):
        tasks.project(task_id)
        return tasks.repository.history(task_id)

    @router.get("/tasks/{task_id}/hardware")
    async def hardware_report(task_id: str):
        tasks.project(task_id)
        return await asyncio.to_thread(runtime.hardware_report, task_id)

    @router.post("/tasks/{task_id}/agent/run")
    async def run_from_planner(task_id: str, request: PlannerRunRequest):
        if request.action in {"stop", "get"}:
            return await planner_run.handle(task_id, request)
        async with tasks.locks.setdefault(task_id, asyncio.Lock()):
            result = await planner_run.handle(task_id, request)
        if isinstance(result, WaitingRun):
            if result.wait_policy == "background":
                return {
                    "wait_policy": "background",
                    **await runtime.wait_for_start(task_id, result.run),
                }
            return {
                "status": "finished",
                **await runtime.wait_with_logs(task_id, result.run),
            }
        return result

    @router.post("/tasks/{task_id}/hardware/preflight")
    async def hardware_preflight(task_id: str, request: HardwarePreflight):
        async with tasks.locks.setdefault(task_id, asyncio.Lock()):
            return await runtime.preflight(task_id, request)

    @router.post("/tasks/{task_id}/hardware/approval")
    async def hardware_approval(task_id: str, request: HardwareApproval):
        async with tasks.locks.setdefault(task_id, asyncio.Lock()):
            return await runtime.approve_hardware(task_id, request)

    @router.post("/tasks/{task_id}/hardware/execution", status_code=202)
    async def hardware_execution(task_id: str, request: HardwareRun):
        async with tasks.locks.setdefault(task_id, asyncio.Lock()):
            await runtime.start_hardware(task_id, request, spawn=spawn)
        return {"accepted": True}

    @router.post("/tasks/{task_id}/hardware/execution/stop")
    async def hardware_stop(task_id: str, request: RunStop):
        tasks.project(task_id)
        if not request.run_id.startswith("hardware-run-"):
            raise ValueError("Hardware Stop requires a hardware run ID")
        return await runtime.stop_with_logs(task_id, request.run_id)

    @router.get("/tasks/{task_id}/execution")
    async def final_execution(task_id: str):
        tasks.project(task_id)
        return await asyncio.to_thread(runtime.final_report, task_id)

    @router.post("/tasks/{task_id}/execution", status_code=202)
    async def start_final(task_id: str, request: FinalExecute):
        async with tasks.locks.setdefault(task_id, asyncio.Lock()):
            await runtime.start_final(task_id, request, spawn=spawn)
        return {"accepted": True}

    @router.post("/tasks/{task_id}/execution/stop")
    async def stop_final(task_id: str, request: RunStop):
        tasks.project(task_id)
        if not request.run_id.startswith("execution-"):
            raise ValueError("Execution Stop requires a software run ID")
        return await runtime.stop_with_logs(task_id, request.run_id)

    @router.websocket("/tasks/{task_id}/events")
    async def events(websocket: WebSocket, task_id: str):
        if not allowed_origin(
            websocket.headers.get("origin"), websocket.headers.get("host")
        ):
            await websocket.close(code=1008)
            return
        try:
            tasks.project(task_id)
        except WebError:
            await websocket.close(code=1008)
            return
        await websocket.accept()
        async with tasks.events.subscribe(task_id) as queue:
            try:
                await websocket.send_json({"type": "connected", "task_id": task_id})
                while True:
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=20)
                    except asyncio.TimeoutError:
                        event = {"type": "heartbeat"}
                    await websocket.send_json(event)
            except (WebSocketDisconnect, RuntimeError):
                pass

    return router
