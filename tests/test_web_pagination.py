"""Cursor pagination must avoid assembling workflow state or exporting tool bodies."""

import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient

from gnu_radio_web.app import create_app
from gnu_radio_web.events import Events
from gnu_radio_web.opencode import OpenCode
from gnu_radio_web.repository import Repository
from gnu_radio_web.settings import Settings

from .test_web import FakeOpenCode


class WebPaginationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app = create_app(Settings(Path(self.tmp.name)), FakeOpenCode)
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def test_recent_pages_are_small_stable_and_skip_snapshot_work(self):
        tasks = self.app.state.tasks
        for index in range(7):
            tasks.repository.register(
                f"task-{index}", "session", f"Title {index}", historical=True
            )
        tasks.repository.update("task-6", archived=True)
        with (
            patch.object(
                tasks, "conversation_snapshot", side_effect=AssertionError("expensive")
            ),
            patch.object(tasks, "discover", side_effect=AssertionError("full scan")),
        ):
            projects, cursor = [], None
            for _ in range(3):
                response = self.client.get(
                    "/api/projects",
                    params={"limit": 2, **({"before": cursor} if cursor else {})},
                )
                self.assertEqual(200, response.status_code, response.text)
                data = response.json()
                self.assertEqual(2, len(data["projects"]))
                self.assertEqual({"task_id", "title"}, set(data["projects"][0]))
                projects.extend(row["task_id"] for row in data["projects"])
                cursor = data["next_before"]
        self.assertEqual([f"task-{i}" for i in range(5, -1, -1)], projects)
        self.assertIsNone(cursor)

    def test_recent_cursor_survives_insertion_at_the_front(self):
        repo = self.app.state.tasks.repository
        for index in range(3):
            repo.register(f"task-{index}", "s", str(index), historical=True)
        first = repo.recent_page(1)
        repo.register("task-new", "s", "New")
        second = repo.recent_page(2, first["next_before"])
        self.assertEqual(
            ["task-1", "task-0"], [row["task_id"] for row in second["projects"]]
        )
        self.assertIsNone(second["next_before"])

    def test_pagination_rejects_bad_limits_and_cursors(self):
        for parameters in (
            {"limit": 0},
            {"limit": 101},
            {"limit": 5, "before": "?"},
            {"limit": 5, "before": "YWJj"},
            {"limit": 5, "before": "WzFd"},
        ):
            self.assertIn(
                self.client.get("/api/projects", params=parameters).status_code,
                (400, 422),
            )
        self.assertEqual(
            422, self.client.get("/api/tasks/task-x/messages?limit=51").status_code
        )

    def test_message_route_passes_the_cursor_to_the_native_bridge(self):
        task = self.client.post("/api/projects", json={}).json()["task_id"]
        tasks = self.app.state.tasks
        bridge = AsyncMock(return_value={"messages": [], "next_before": None})
        with patch.object(tasks.bridge, "message_page", bridge, create=True):
            response = self.client.get(
                f"/api/tasks/{task}/messages?limit=20&before=msg-020"
            )
        self.assertEqual(200, response.status_code)
        bridge.assert_awaited_once_with(
            tasks.project(task)["session_id"], limit=20, before="msg-020"
        )


class NativeMessagePaginationTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_page_keeps_live_text_and_delegation_but_omits_large_tool_payloads(
        self,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(Path(tmp))
            bridge = OpenCode(settings, Events(), Repository(settings.database))
            self.addAsyncCleanup(bridge.client.aclose)
            records = [
                {
                    "info": {"id": f"msg-{i:03}", "role": "assistant"},
                    "parts": [
                        {"id": f"text-{i}", "type": "text", "text": f"Reply {i}"},
                        {
                            "id": "context",
                            "type": "text",
                            "synthetic": True,
                            "text": "hidden",
                        },
                        {"id": "reasoning", "type": "reasoning", "text": "hidden"},
                        {
                            "id": "tool",
                            "type": "tool",
                            "tool": "task",
                            "state": {
                                "status": "completed",
                                "input": {
                                    "description": "Review",
                                    "subagent_type": "reviewer",
                                    "prompt": "x" * 100_000,
                                },
                                "output": "x" * 100_000,
                                "metadata": {
                                    "sessionId": "child",
                                    "huge": "x" * 100_000,
                                },
                            },
                        },
                        {
                            "id": "null",
                            "type": "tool",
                            "tool": "example",
                            "state": {
                                "status": "pending",
                                "input": None,
                                "metadata": None,
                            },
                        },
                    ],
                }
                for i in range(3)
            ]
            original = copy.deepcopy(records)
            calls = []
            cursor = "opaque-server-cursor=="

            def native(request):
                calls.append(request)
                self.assertEqual("/session/session/message", request.url.path)
                self.assertEqual(str(settings.root), request.url.params["directory"])
                self.assertEqual("2", request.url.params["limit"])
                before = request.url.params.get("before")
                if before is None:
                    return httpx.Response(
                        200, json=records[1:], headers={"X-Next-Cursor": cursor}
                    )
                if before == cursor:
                    return httpx.Response(200, json=records[:1])
                return httpx.Response(400, json={"_tag": "BadRequest"})

            await bridge.client.aclose()
            bridge.client = httpx.AsyncClient(
                base_url=settings.opencode_url, transport=httpx.MockTransport(native)
            )
            self.addAsyncCleanup(bridge.client.aclose)
            result = await bridge.message_page("session", limit=2)
            self.assertEqual(cursor, result["next_before"])
            self.assertEqual(
                ["msg-001", "msg-002"],
                [item["info"]["id"] for item in result["messages"]],
            )
            parts = result["messages"][0]["parts"]
            self.assertEqual(["text", "tool", "tool"], [part["type"] for part in parts])
            self.assertEqual({"sessionId": "child"}, parts[1]["state"]["metadata"])
            self.assertNotIn("prompt", parts[1]["state"]["input"])
            self.assertNotIn("output", parts[1]["state"])
            self.assertEqual(original, records)
            older = await bridge.message_page(
                "session", limit=2, before=result["next_before"]
            )
            self.assertIsNone(older["next_before"])
            self.assertEqual(
                ["msg-000"], [item["info"]["id"] for item in older["messages"]]
            )
            self.assertEqual(2, len(calls))
