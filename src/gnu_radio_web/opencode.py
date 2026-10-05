"""HTTP bridge to the sole Agent runtime; never accepts arbitrary tool calls."""

import asyncio
import json
import os

import httpx

from gnu_radio_flowgraph_ir.current import task_state_lock
from gnu_radio_review.planner_stage import stage_context

from .errors import WebError


class OpenCode:
    def __init__(self, settings, events, repository):
        self.settings, self.events, self.repository = settings, events, repository
        password = os.environ.get("OPENCODE_SERVER_PASSWORD")
        auth = (
            (os.environ.get("OPENCODE_SERVER_USERNAME", "opencode"), password)
            if password
            else None
        )
        self.client = httpx.AsyncClient(
            base_url=settings.opencode_url,
            params={"directory": str(settings.root)},
            timeout=60,
            auth=auth,
            trust_env=False,
        )
        self.statuses = {}
        self.errors = {}
        self.active_tools = {}
        self.refresh = None
        self._parents = {}
        self.configuration_lock = asyncio.Lock()

    async def request(self, method, path, **kwargs):
        try:
            response = await self.client.request(method, path, **kwargs)
            if response.is_error:
                raise WebError(
                    "OPENCODE_ERROR",
                    f"OpenCode returned HTTP {response.status_code}",
                    502,
                    upstream=response.text[:1000],
                )
            return response.json() if response.content else None
        except httpx.HTTPError as error:
            raise WebError(
                "OPENCODE_UNAVAILABLE",
                "Cannot connect to OpenCode. Start make opencode.",
                503,
                reason=str(error),
            ) from error

    async def create(self, title):
        return await self.request("POST", "/session", json={"title": title})

    async def busy(self, task_id, session_id):
        # Query the sole runtime even after a Web service restart or missed SSE event.
        statuses = await self.request("GET", "/session/status")
        running = statuses.get(session_id, {}).get("type") in {"busy", "retry"}
        self.statuses[task_id] = "running" if running else "idle"
        return running

    async def capture(self, session_id, text):
        # noReply runs the existing trusted-task-spec chat hook before any agent execution.
        await self.request(
            "POST",
            f"/session/{session_id}/message",
            json={
                "agent": "gnu-radio-block-planner",
                "noReply": True,
                "parts": [{"type": "text", "text": text}],
            },
        )

    async def continue_task(self, task_id, session_id, *, review_only=False):
        async with self.configuration_lock:
            await self._continue_task(task_id, session_id, review_only=review_only)

    async def _continue_task(self, task_id, session_id, *, review_only=False):
        if await self.busy(task_id, session_id):
            raise WebError(
                "AGENT_BUSY", "This task already has an active Agent turn", 409
            )
        state = self.settings.runs / task_id

        def context():
            with task_state_lock(state):
                return stage_context(state)

        stage = await asyncio.to_thread(context)
        if review_only and stage["active_ir"] is None:
            raise WebError("IR_MISSING", "Record an IR before requesting review", 409)
        scope = (
            "Review the current original flowgraph only. Reuse a matching valid original "
            "review or delegate to the independent dsp-reviewer. If findings require "
            "revision, use the existing review lineage and review the revised IR. "
            "Read the persisted original review and resolve its findings as appropriate. "
            "Stop after the original review / clearance result, including a rejected or "
            "blocked result. Do not delegate to simulation-analyst or start DSP core "
            "selection, experiment design, compilation, simulation or delivery in this turn."
            if review_only
            else "Continue through the remaining required independent reviews, DSP core "
            "experiment, compilation, simulation and delivery, reusing valid persisted evidence."
        )
        intent = (
            "Review the current GNU Radio design"
            if review_only
            else "Start planning"
            if stage["active_ir"] is None
            else "Continue the existing GNU Radio workflow"
        )
        text = (
            f"{intent} "
            f"for task {task_id}. Read the persisted trusted TaskSpec at {state}. "
            f"{stage['instruction']} "
            f"Scope of this requested turn: {scope} "
            "Deliver formal persisted artifacts, not just prose. Stop at a missing prerequisite or rejected gate."
        )
        self.statuses[task_id] = "running"
        self.errors.pop(task_id, None)
        try:
            await self.request(
                "POST",
                f"/session/{session_id}/prompt_async",
                json={
                    "agent": "gnu-radio-block-planner",
                    "parts": [{"type": "text", "synthetic": True, "text": text}],
                },
            )
        except Exception:
            self.statuses[task_id] = "blocked"
            raise
        self.events.publish(task_id, "agent_started")

    async def messages(self, session_id):
        return await self.request(
            "GET",
            f"/session/{session_id}/message",
            params={"directory": str(self.settings.root), "limit": 100},
        )

    async def questions(self, session_id):
        questions = await self.request("GET", "/question")
        return [q for q in questions if q.get("sessionID") == session_id]

    async def answer(self, session_id, request_id, answers):
        question = next(
            (q for q in await self.questions(session_id) if q["id"] == request_id), None
        )
        if question is None:
            raise WebError(
                "QUESTION_MISSING", "Question does not belong to this task", 404
            )
        if len(answers) != len(question["questions"]):
            raise WebError("INVALID_ANSWER", "Answer each question in order")
        return await self.request(
            "POST", f"/question/{request_id}/reply", json={"answers": answers}
        )

    async def root_task(self, session_id):
        projects = self.repository.list()
        mapping = {p["session_id"]: p["task_id"] for p in projects}
        for _ in range(16):
            if session_id in mapping:
                return mapping[session_id]
            if session_id not in self._parents:
                info = await self.request("GET", f"/session/{session_id}")
                self._parents[session_id] = info.get("parentID")
            session_id = self._parents[session_id]
            if not session_id:
                return None
        return None

    async def monitor(self):
        while True:
            try:
                statuses = await self.request("GET", "/session/status")
                for project in self.repository.list():
                    self.statuses[project["task_id"]] = (
                        "running"
                        if statuses.get(project["session_id"], {}).get("type")
                        in {"busy", "retry"}
                        else "idle"
                    )
                    if self.refresh:
                        await self.refresh(project["task_id"])
                async with self.client.stream(
                    "GET", "/event", timeout=None
                ) as response:
                    response.raise_for_status()
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        event = json.loads(line[5:])
                        properties = event.get("properties", {})
                        part = properties.get("part", {})
                        info = properties.get("info", {})
                        session = (
                            properties.get("sessionID")
                            or part.get("sessionID")
                            or info.get("sessionID")
                        )
                        if not session:
                            continue
                        task_id = await self.root_task(session)
                        if not task_id:
                            continue
                        kind = event.get("type", "")
                        if (kind == 'message.updated' and info.get('role') == 'assistant'
                            and info.get('finish') == 'stop' and not info.get('error')
                            and session == self.repository.get(task_id)['session_id']):
                            self.errors.pop(task_id, None)
                        if kind == "session.status":
                            project = self.repository.get(task_id)
                            if session == project["session_id"]:
                                self.statuses[task_id] = (
                                    "running"
                                    if properties["status"]["type"] in {"busy", "retry"}
                                    else "idle"
                                )
                        if kind == "session.error":
                            self.errors[task_id] = properties.get("error", {})
                            self.statuses[task_id] = "blocked"
                            self.events.publish(
                                task_id, "blocked", error=self.errors[task_id]
                            )
                        if kind.startswith("question."):
                            self.events.publish(
                                task_id, "agent_question", question=properties
                            )
                        if (
                            kind == "message.part.updated"
                            and part.get("type") == "text"
                        ):
                            self.events.publish(task_id, "agent_message", part=part)
                        if part.get("type") == "tool":
                            tool = part.get("tool", "")
                            status = part.get("state", {}).get("status")
                            active = self.active_tools.setdefault(task_id, {})
                            if status == "running":
                                active[part["id"]] = tool
                            else:
                                active.pop(part.get("id"), None)
                            for name, stage in (
                                ("experiment_compile", "compile"),
                                ("experiment_run", "simulation"),
                                ("experiment_finalize", "compile"),
                            ):
                                if name in tool and status in {"running", "completed"}:
                                    self.events.publish(
                                        task_id,
                                        stage
                                        + (
                                            "_started"
                                            if status == "running"
                                            else "_result"
                                        ),
                                        tool=tool,
                                    )
                            if "review" in tool:
                                self.events.publish(
                                    task_id,
                                    "review_completed"
                                    if status == "completed"
                                    else "review_started",
                                    tool=tool,
                                )
                            if status == "error":
                                self.events.publish(
                                    task_id,
                                    "tool_error",
                                    tool=tool,
                                    error=part.get("state"),
                                )
                        if self.refresh and (
                            kind in {"session.status", "session.error"}
                            or part.get("type") == "tool"
                        ):
                            await self.refresh(task_id)
            except asyncio.CancelledError:
                raise
            except (httpx.HTTPError, ValueError, WebError, KeyError):
                await asyncio.sleep(3)

    async def close(self):
        await self.client.aclose()
