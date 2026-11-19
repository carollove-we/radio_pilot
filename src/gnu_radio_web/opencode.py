"""HTTP bridge to the sole Agent runtime; never accepts arbitrary tool calls."""

import asyncio
import json
import os
import re

import httpx

from gnu_radio_flowgraph_ir.current import task_state_lock
from gnu_radio_review.planner_stage import stage_context

from .activity import message_activity
from .agent_process import stop_tools, task_tools
from .agents import invocation_messages, public_events, snapshot
from .errors import WebError
from .streaming import LiveMessages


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
        self.active_stages = {}
        self.refresh = None
        self._parents = {}
        self.stopped = set()
        self.stopping = set()
        self.configuration_lock = asyncio.Lock()
        self._activity_sync = None
        self._agent_cache = {}
        self.live_messages = LiveMessages()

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

    async def create(self, title=None):
        # Omit title to keep OpenCode's native automatic summarization enabled.
        return await self.request("POST", "/session", json={"title": title} if title else {})

    def sync_title(self, task_id, session):
        title = session.get("title", "")
        if isinstance(title, str) and not re.fullmatch(r"(?:New|Child) session - \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z", title):
            self.repository.sync_title(task_id, title)

    def require_configuration(self):
        path = self.settings.root / "opencode.json"
        if not path.exists():
            return
        config = json.loads(path.read_text())
        provider, separator, model = (config.get("model") or "").partition("/")
        if not separator or model not in config.get("provider", {}).get(
            provider, {}
        ).get("models", {}):
            raise WebError(
                "API_CONFIGURATION_MISSING",
                "Configure a Base URL and model in API settings before starting the Agent",
                409,
            )
        return {"providerID": provider, "modelID": model}

    async def busy(self, task_id, session_id):
        # Query the sole runtime even after a Web service restart or missed SSE event.
        statuses = await self.request("GET", "/session/status")
        running = bool(await self.running_sessions(task_id, session_id, statuses))
        self.statuses[task_id] = (
            "stopping"
            if task_id in self.stopping
            else "running"
            if running
            else "stopped"
            if task_id in self.stopped
            else "idle"
        )
        return running or task_id in self.stopping

    async def running_sessions(self, task_id, session_id, statuses):
        running = []
        for session, status in statuses.items():
            if status.get("type") not in {"busy", "retry"}:
                continue
            if session == session_id or await self.root_task(session) == task_id:
                running.append(session)
        return running

    async def stop(self, task_id, session_id):
        """Abort this project's root and active descendants without deleting history."""
        self.stopping.add(task_id)
        self.statuses[task_id] = "stopping"
        self.events.publish(task_id, "agent_stopping")
        try:
            state = self.settings.runs / task_id
            captured = await asyncio.to_thread(task_tools, self.settings.root, state)
            # Stop the Planner first so it cannot launch another delegation.
            await self.request("POST", f"/session/{session_id}/abort")
            # Also stop orphaned Reviewer / Analyst turns, including after a restart.
            for _ in range(20):
                statuses = await self.request("GET", "/session/status")
                sessions = await self.running_sessions(task_id, session_id, statuses)
                if not sessions:
                    if not await asyncio.to_thread(
                        stop_tools, self.settings.root, state, captured
                    ):
                        raise WebError(
                            "AGENT_STOP_PENDING",
                            "Agent tool process cancellation is still pending; retry Stop",
                            409,
                        )
                    self.stopped.add(task_id)
                    self.errors.pop(task_id, None)
                    self.active_tools.pop(task_id, None)
                    self.active_stages.pop(task_id, None)
                    self.statuses[task_id] = "stopped"
                    self.events.publish(task_id, "agent_stopped")
                    return {"stopped": True, "session_id": session_id}
                await asyncio.gather(
                    *(
                        self.request("POST", f"/session/{session}/abort")
                        for session in sessions
                    )
                )
                await asyncio.sleep(0.1)
            self.statuses[task_id] = "running"
            raise WebError(
                "AGENT_STOP_PENDING",
                "Agent cancellation is still pending; retry Stop",
                409,
            )
        except BaseException:
            # A failed upstream cancellation must leave Stop available for retry.
            self.statuses[task_id] = "running"
            raise
        finally:
            self.stopping.discard(task_id)

    async def capture(self, session_id, text):
        model = self.require_configuration()
        # noReply runs the existing trusted-task-spec chat hook before any agent execution.
        return await self.request(
            "POST",
            f"/session/{session_id}/message",
            json={
                "agent": "gnu-radio-block-planner",
                "noReply": True,
                **({"model": model} if model else {}),
                "parts": [{"type": "text", "text": text}],
            },
        )

    async def continue_task(self, task_id, session_id, *, review_only=False, message_turn=False):
        async with self.configuration_lock:
            await self._continue_task(task_id, session_id, review_only=review_only, message_turn=message_turn)

    async def _continue_task(self, task_id, session_id, *, review_only=False, message_turn=False):
        model = self.require_configuration()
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
            "blocked result. Do not delegate to simulation-analyst or start experiment "
            "design, compilation, simulation or delivery in this turn."
            if review_only
            else "Respond to the latest user request in the conversation. Questions and explanations "
            "can be answered directly; do not start or continue a design workflow unless requested. "
            "For requested design work, use the project workflow skill, current trusted requirements "
            "and valid persisted evidence. Default reviews cover the original design and full experiment."
        )
        if not review_only and not message_turn:
            scope += (
                " The user explicitly requested continuing the existing work. Resume that work "
                "from current evidence; for a blocked task check recovery conditions first. "
                "If no design was requested, continue the conversation without inventing a design goal."
            )
        intent = (
            "Review the current GNU Radio design"
            if review_only
            else "Handle the current conversation"
        )
        text = (
            f"{intent} "
            f"for task {task_id}. Read the persisted trusted TaskSpec at {state}. "
            f"{stage['instruction']} "
            f"Scope of this requested turn: {scope} "
            "Formal design and execution actions require persisted artifacts and backend gates. "
            "A missing flowgraph alone does not block an ordinary conversation."
        )
        self.statuses[task_id] = "running"
        self.stopped.discard(task_id)
        self.errors.pop(task_id, None)
        try:
            await self.request(
                "POST",
                f"/session/{session_id}/prompt_async",
                json={
                    "agent": "gnu-radio-block-planner",
                    **({"model": model} if model else {}),
                    "parts": [{"type": "text", "synthetic": True, "text": text}],
                },
            )
        except Exception:
            self.statuses[task_id] = "blocked"
            raise
        self.events.publish(task_id, "agent_started")

    async def messages(self, session_id):
        messages = await self.request(
            "GET",
            f"/session/{session_id}/message",
            params={"directory": str(self.settings.root), "limit": 100},
        )

        return self.live_messages.merge(session_id, messages)

    async def agents(self, task_id, session_id):
        children, statuses = await asyncio.gather(
            self.request("GET", f"/session/{session_id}/children"),
            self.request("GET", "/session/status"),
        )
        # The project permits one delegation level. Never fetch an unrelated
        # session returned by an inconsistent upstream listing.
        children = [
            s
            for s in children
            if s.get("parentID") == session_id
            and s.get("directory") == str(self.settings.root)
        ]
        children.sort(key=lambda s: s.get("time", {}).get("created", 0), reverse=True)

        async def child_activity(child):
            sid = child["id"]
            status = statuses.get(sid, {})
            stamp = child.get("time", {}).get("updated")
            cached = self._agent_cache.get(sid)
            if (
                cached
                and status.get("type") not in {"busy", "retry"}
                and cached[0] == stamp
            ):
                return cached[1]
            messages = await self.request(
                "GET",
                f"/session/{sid}/message",
                params={"directory": str(self.settings.root), "limit": 12},
            )
            result = snapshot(child, self.live_messages.merge(sid, messages), status, self.settings.runs / task_id)
            if result["status"] not in {"running", "idle"}:
                self._agent_cache[sid] = (stamp, result)
            return result

        return await asyncio.gather(*(child_activity(child) for child in children[:64]))

    async def agent_events(
        self, task_id, root_session, session_id, *, before=None, since=None, until=None
    ):
        child = await self.request("GET", f"/session/{session_id}")
        if child.get("parentID") != root_session or child.get("directory") != str(
            self.settings.root
        ):
            raise WebError(
                "AGENT_NOT_FOUND", "Subagent does not belong to this task", 404
            )
        page = await self.request(
            "GET",
            f"/session/{session_id}/message",
            params={
                "directory": str(self.settings.root),
                "limit": 40,
                **({"before": before} if before else {}),
            },
        )
        selected = invocation_messages(page, since, until)
        # Do not page into an earlier invocation of the same child session.
        earliest = min(
            (
                m.get("info", {}).get("time", {}).get("created", float("inf"))
                for m in page
            ),
            default=0,
        )
        older = (
            min(m["info"]["id"] for m in page)
            if len(page) == 40 and (since is None or earliest > since)
            else None
        )
        return {"events": public_events(selected), "next_before": older}

    async def reconcile_messages(self):
        """Catch up real conversation times missed while the Web service was down."""
        for project in self.repository.list():
            task_id = project["task_id"]
            pending, visited = [project["session_id"]], set()
            try:
                while pending:
                    session = pending.pop()
                    if session in visited:
                        continue
                    visited.add(session)
                    before, seen = None, set()
                    while True:
                        page = await self.request(
                            "GET",
                            f"/session/{session}/message",
                            params={
                                "directory": str(self.settings.root),
                                "limit": 100,
                                **({"before": before} if before else {}),
                            },
                        )
                        infos = [item.get("info", {}) for item in page]
                        infos = [i for i in infos if i.get("id") not in seen]
                        if not infos:
                            break
                        records = [
                            record
                            for info in infos
                            if info.get("sessionID") == session
                            for record in message_activity(info)
                        ]
                        self.repository.reconcile_activity(task_id, records)
                        seen.update(i.get("id") for i in infos)
                        if len(page) < 100:
                            break
                        # Message IDs are time ordered in OpenCode. Do not use the
                        # API list order (or a session's volatile updated time).
                        before = min(i["id"] for i in infos)
                    children = await self.request("GET", f"/session/{session}/children")
                    pending.extend(
                        child["id"]
                        for child in children
                        if child.get("parentID") == session
                    )
            except (WebError, ValueError, KeyError, TypeError):
                # Deleted or unavailable host sessions leave local evidence intact.
                continue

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
                if self._activity_sync is None or self._activity_sync.done():
                    self._activity_sync = asyncio.create_task(self.reconcile_messages())
                for project in self.repository.list():
                    task_id = project["task_id"]
                    if self.repository.automatic_title(task_id):
                        try:
                            session_info = await self.request("GET", f"/session/{project['session_id']}")
                            self.sync_title(task_id, session_info)
                        except WebError:
                            pass  # One missing host session must not stop other conversations.
                    running = await self.running_sessions(
                        task_id, project["session_id"], statuses
                    )
                    self.statuses[task_id] = (
                        "stopping"
                        if task_id in self.stopping
                        else "running"
                        if running
                        else "stopped"
                        if task_id in self.stopped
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
                            or (info.get("id") if event.get("type") == "session.updated" else None)
                        )
                        if not session:
                            continue
                        task_id = await self.root_task(session)
                        if not task_id:
                            continue
                        kind = event.get("type", "")
                        if kind == "message.part.updated":
                            self.live_messages.update(part)
                        if kind == "message.part.delta":
                            if self.live_messages.delta(properties):
                                self.events.publish(task_id, "agent_progress", session_id=session)
                            continue
                        if kind == "session.updated" and session == self.repository.get(task_id)["session_id"]:
                            self.sync_title(task_id, info)
                            if self.refresh:
                                await self.refresh(task_id)
                        if kind in {
                            "message.updated",
                            "session.status",
                            "session.error",
                        } or (
                            kind == "message.part.updated"
                            and part.get("type") in {"text", "tool"}
                        ):
                            self._agent_cache.pop(session, None)
                            if (
                                session != self.repository.get(task_id)["session_id"]
                                or part.get("tool") == "task"
                            ):
                                self.events.publish(
                                    task_id,
                                    "agent_activity",
                                    session_id=session,
                                    delegation=part.get("tool") == "task",
                                )
                        if kind == "message.updated":
                            if info.get("time", {}).get("completed"):
                                self.live_messages.finish(session, info.get("id"))
                            self.repository.reconcile_activity(
                                task_id, message_activity(info)
                            )
                        if (
                            kind == "message.updated"
                            and info.get("role") == "assistant"
                            and info.get("finish") == "stop"
                            and not info.get("error")
                            and session == self.repository.get(task_id)["session_id"]
                        ):
                            self.errors.pop(task_id, None)
                        if kind == "session.status":
                            project = self.repository.get(task_id)
                            await self.busy(task_id, project["session_id"])
                        if kind == "session.error":
                            error = properties.get("error", {})
                            if error.get("name") != "MessageAbortedError":
                                self.errors[task_id] = error
                                self.statuses[task_id] = "blocked"
                                self.events.publish(task_id, "blocked", error=error)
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
                            stages = self.active_stages.setdefault(task_id, {})
                            if tool == "task" and status == "running":
                                try:
                                    assignment = json.loads(part.get("state", {}).get("input", {}).get("prompt", ""))
                                    if isinstance(assignment, dict):
                                        stages[part["id"]] = assignment.get("stage")
                                except (ValueError, TypeError):
                                    pass
                            elif status != "running":
                                stages.pop(part.get("id"), None)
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
        if self._activity_sync is not None:
            self._activity_sync.cancel()
            await asyncio.gather(self._activity_sync, return_exceptions=True)
        await self.client.aclose()
