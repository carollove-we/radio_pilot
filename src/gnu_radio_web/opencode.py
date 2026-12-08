"""HTTP bridge to the sole Agent runtime; never accepts arbitrary tool calls."""

import asyncio
import json
import os
import re
import sqlite3
from urllib.parse import urlsplit

import httpx

from gnu_radio_flowgraph_ir.current import task_state_lock
from gnu_radio_review.planner_stage import advisory_stage_context, stage_context

from .activity import message_activity
from .agent_process import stop_tools, task_tools
from .agents import invocation_messages, public_events, snapshot
from .errors import WebError
from .history import SavedHistory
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
        self.saved_history = SavedHistory(settings, repository)
        self.available = None
        self._state_sync = None

    def _availability(self, available):
        if self.available == available:
            return
        self.available = available
        if self.events and self.repository:
            for project in self.repository.list():
                self.events.publish(
                    project["task_id"], "runtime_status", available=available
                )

    async def request(self, method, path, *, include_headers=False, **kwargs):
        try:
            response = await self.client.request(method, path, **kwargs)
            self._availability(True)
            if response.is_error:
                raise WebError(
                    "OPENCODE_ERROR",
                    f"OpenCode returned HTTP {response.status_code}",
                    502,
                    upstream=response.text[:1000],
                )
            payload = response.json() if response.content else None
            return (payload, response.headers) if include_headers else payload
        except httpx.HTTPError as error:
            self._availability(False)
            raise WebError(
                "OPENCODE_UNAVAILABLE",
                "Cannot connect to OpenCode. Start make opencode.",
                503,
                reason=str(error),
            ) from error

    async def create(self, title=None):
        # Omit title to keep OpenCode's native automatic summarization enabled.
        return await self.request(
            "POST", "/session", json={"title": title} if title else {}
        )

    def sync_title(self, task_id, session):
        title = session.get("title", "")
        if isinstance(title, str) and not re.fullmatch(
            r"(?:New|Child) session - \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z",
            title,
        ):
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

    def _agent_task_id(self, task_id, session_id):
        if self.repository is None:
            return task_id
        return next(
            (
                project["task_id"]
                for project in self.repository.list()
                if project["session_id"] == session_id
            ),
            task_id,
        )

    async def busy(self, task_id, session_id):
        task_id = self._agent_task_id(task_id, session_id)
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
        state = self.settings.runs / task_id
        task_id = self._agent_task_id(task_id, session_id)
        self.stopping.add(task_id)
        self.statuses[task_id] = "stopping"
        self.events.publish(task_id, "agent_stopping")
        try:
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

    async def continue_task(
        self, task_id, session_id, *, review_only=False, message_turn=False
    ):
        async with self.configuration_lock:
            await self._continue_task(
                task_id, session_id, review_only=review_only, message_turn=message_turn
            )

    async def _continue_task(
        self, task_id, session_id, *, review_only=False, message_turn=False
    ):
        model = self.require_configuration()
        if await self.busy(task_id, session_id):
            raise WebError(
                "AGENT_BUSY", "This task already has an active Agent turn", 409
            )
        state = self.settings.runs / task_id

        def context():
            if message_turn and not review_only:
                return advisory_stage_context(state)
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
        task_id = self._agent_task_id(task_id, session_id)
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

    async def _message_page(self, session_id, *, limit, before=None):
        messages, headers = await self.request(
            "GET",
            f"/session/{session_id}/message",
            params={
                "directory": str(self.settings.root),
                "limit": limit,
                **({"before": before} if before else {}),
            },
            include_headers=True,
        )
        # OpenCode owns the opaque cursor. A message ID is not a valid cursor.
        return messages, headers.get("x-next-cursor")

    async def message_page(self, session_id, *, limit=20, before=None):
        if self.saved_history.database.is_file() and urlsplit(
            self.settings.opencode_url
        ).hostname in {"127.0.0.1", "localhost"}:
            try:
                page, cursor = await asyncio.to_thread(
                    self.saved_history.page, session_id, limit=limit, before=before
                )
            except sqlite3.Error as error:
                raise WebError(
                    "SAVED_HISTORY_UNAVAILABLE",
                    "Saved conversation is temporarily unavailable",
                    503,
                ) from error
        else:
            page, cursor = await self._message_page(
                session_id, limit=limit, before=before
            )
        result = self.live_messages.merge(session_id, page)
        for message in result:
            parts = []
            for part in message.get("parts", []):
                if part.get("type") == "text" and not part.get("synthetic"):
                    parts.append(part)
                elif part.get("type") == "tool":
                    state = part.get("state") or {}
                    arguments = state.get("input") or {}
                    parts.append(
                        {
                            "id": part["id"],
                            "type": "tool",
                            "tool": part.get("tool"),
                            "state": {
                                "status": state.get("status"),
                                "time": state.get("time"),
                                "error": str(state["error"])[:4000]
                                if state.get("error")
                                else None,
                                "input": {
                                    key: arguments[key]
                                    for key in ("description", "subagent_type")
                                    if key in arguments
                                },
                                "metadata": {
                                    "sessionId": (state.get("metadata") or {}).get(
                                        "sessionId"
                                    )
                                },
                            },
                        }
                    )
            message["parts"] = parts
        return {
            "messages": result,
            "next_before": cursor,
        }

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
            result = snapshot(
                child,
                self.live_messages.merge(sid, messages),
                status,
                self.settings.runs / task_id,
            )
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
        page, cursor = await self._message_page(session_id, limit=40, before=before)
        selected = invocation_messages(page, since, until)
        # Do not page into an earlier invocation of the same child session.
        earliest = min(
            (
                m.get("info", {}).get("time", {}).get("created", float("inf"))
                for m in page
            ),
            default=0,
        )
        older = cursor if since is None or earliest > since else None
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
                        page, cursor = await self._message_page(
                            session, limit=100, before=before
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
                        if not cursor:
                            break
                        before = cursor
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

    async def _sync_states(self):
        for project in self.repository.list():
            task_id = project["task_id"]
            if self.repository.automatic_title(task_id):
                try:
                    session_info = await self.request(
                        "GET", f"/session/{project['session_id']}"
                    )
                    self.sync_title(task_id, session_info)
                except WebError:
                    pass  # One missing host session must not stop other conversations.
            if self.refresh:
                await self.refresh(project["task_id"])

    async def monitor(self):
        while True:
            try:
                statuses = await self.request("GET", "/session/status", timeout=2)
                for project in self.repository.list():
                    task_id = project["task_id"]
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

                if self._activity_sync is None or self._activity_sync.done():
                    self._activity_sync = asyncio.create_task(self.reconcile_messages())
                if self._state_sync is None or self._state_sync.done():
                    self._state_sync = asyncio.create_task(self._sync_states())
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
                            or (
                                info.get("id")
                                if event.get("type") == "session.updated"
                                else None
                            )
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
                                self.events.publish(
                                    task_id, "agent_progress", session_id=session
                                )
                            continue
                        if (
                            kind == "session.updated"
                            and session == self.repository.get(task_id)["session_id"]
                        ):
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
                                    assignment = json.loads(
                                        part.get("state", {})
                                        .get("input", {})
                                        .get("prompt", "")
                                    )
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
                # A clean SSE EOF can arrive without any suspending I/O (for
                # example after a reconnect). Yield before retrying so clients,
                # background synchronization and cancellation remain responsive.
                await asyncio.sleep(0.1)
            except asyncio.CancelledError:
                raise
            except (httpx.HTTPError, ValueError, WebError, KeyError):
                self._availability(False)
                await asyncio.sleep(3)

    async def close(self):
        if self._activity_sync is not None:
            self._activity_sync.cancel()
            await asyncio.gather(self._activity_sync, return_exceptions=True)
        if self._state_sync is not None:
            self._state_sync.cancel()
            await asyncio.gather(self._state_sync, return_exceptions=True)
        await self.client.aclose()
