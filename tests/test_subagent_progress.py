import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from gnu_radio_review.reader import page_reader
from gnu_radio_review.task_spec import TaskSpecStore
from gnu_radio_web.agents import invocation_messages, public_events, snapshot
from gnu_radio_web.errors import WebError
from gnu_radio_web.opencode import OpenCode
from gnu_radio_web.settings import Settings

from .review_evidence import read_all


class ChildProgressTests(unittest.IsolatedAsyncioTestCase):
    async def test_child_timeline_is_owned_and_paginated_within_the_handoff(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge = OpenCode(Settings(Path(directory)), None, None)
            self.addAsyncCleanup(bridge.close)
            child = {"id": "child", "parentID": "root", "directory": directory}
            page = [
                {
                    "info": {
                        "id": f"msg-{i:03}",
                        "role": "assistant",
                        "time": {"created": i},
                    },
                    "parts": [{"id": f"text-{i}", "type": "text", "text": str(i)}],
                }
                for i in range(1000, 1040)
            ]
            bridge.request = AsyncMock(side_effect=[child, (page, {"x-next-cursor": "opaque-child-next"})])
            result = await bridge.agent_events(
                "task-test", "root", "child", since=990, until=1020
            )
            self.assertEqual("opaque-child-next", result["next_before"])
            self.assertEqual(21, len(result["events"]))
            self.assertEqual("1020", result["events"][-1]["text"])
            bridge.request = AsyncMock(side_effect=[child, (page, {"x-next-cursor": "opaque-child-next"})])
            result = await bridge.agent_events(
                "task-test", "root", "child", since=1010, until=1020, before="msg-next"
            )
            self.assertIsNone(result["next_before"])
            self.assertEqual("1010", result["events"][0]["text"])
            self.assertEqual(
                "msg-next", bridge.request.call_args.kwargs["params"]["before"]
            )
            bridge.request = AsyncMock(return_value={**child, "parentID": "other-root"})
            with self.assertRaises(WebError):
                await bridge.agent_events("task-test", "root", "child")
            self.assertEqual(1, bridge.request.await_count)

    async def test_public_timeline_keeps_order_and_does_not_mix_resumed_invocations(
        self,
    ):
        messages = [
            {
                "info": {"id": "old", "role": "assistant", "time": {"created": 100}},
                "parts": [{"type": "text", "text": "Prior invocation"}],
            },
            {
                "info": {"id": "new", "role": "assistant", "time": {"created": 200}},
                "parts": [
                    {"id": "hidden", "type": "reasoning", "text": "PRIVATE REASONING"},
                    {"id": "before", "type": "text", "text": "Reading evidence"},
                    {
                        "id": "tool",
                        "type": "tool",
                        "tool": "gnu-radio-context_read",
                        "state": {
                            "status": "error",
                            "error": "Read failed",
                            "input": "PRIVATE INPUT",
                            "output": "PRIVATE OUTPUT",
                        },
                    },
                    {"id": "after", "type": "text", "text": "Recovering the read"},
                ],
            },
        ]
        events = public_events(invocation_messages(messages, 150, 250))
        self.assertEqual(["before", "tool", "after"], [e["id"] for e in events])
        self.assertEqual("Read failed", events[1]["error"])
        self.assertNotIn("PRIVATE", json.dumps(events))
        self.assertNotIn("Prior invocation", json.dumps(events))
        self.assertEqual([], public_events(invocation_messages(messages, 251, None)))

    async def test_project_owned_children_only_cached_after_completion(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = Settings(Path(directory))
            bridge = OpenCode(settings, None, None)
            self.addAsyncCleanup(bridge.close)
            child = {
                "id": "child",
                "parentID": "root",
                "directory": directory,
                "title": "Review experiment",
                "time": {"created": 1, "updated": 2},
            }
            message = {
                "info": {
                    "id": "msg",
                    "role": "assistant",
                    "agent": "dsp-reviewer",
                    "finish": "stop",
                },
                "parts": [
                    {"type": "reasoning", "text": "PRIVATE REASONING"},
                    {
                        "type": "tool",
                        "tool": "gnu-radio-context_read",
                        "state": {
                            "status": "completed",
                            "input": {"secret": "PRIVATE INPUT"},
                            "output": "PRIVATE OUTPUT",
                        },
                    },
                    {"type": "text", "text": "Review saved"},
                ],
            }
            statuses = {}

            async def request(method, path, **kwargs):
                if path.endswith("/children"):
                    return [
                        child,
                        {**child, "id": "other", "parentID": "other-root"},
                        {**child, "id": "other-directory", "directory": "/unrelated"},
                    ]
                if path == "/session/status":
                    return statuses
                self.assertEqual("/session/child/message", path)
                self.assertEqual(12, kwargs["params"]["limit"])
                return [message]

            bridge.request = AsyncMock(side_effect=request)
            result = await bridge.agents("task-test", "root")
            self.assertEqual(1, len(result))
            self.assertEqual("completed", result[0]["status"])
            self.assertNotIn("PRIVATE", json.dumps(result))
            bridge.request.reset_mock()
            await bridge.agents("task-test", "root")
            self.assertEqual(2, bridge.request.await_count)
            statuses["child"] = {"type": "busy"}
            result = await bridge.agents("task-test", "root")
            self.assertEqual("running", result[0]["status"])
            self.assertEqual(5, bridge.request.await_count)

    async def test_real_read_coverage_and_interruption_are_visible_without_reasoning(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / TaskSpecStore.task_id_for_session("root")
            TaskSpecStore().record(state, "root", [{"message_id": "prompt", "text": "x" * 20000}])
            with patch("gnu_radio_review.evidence.output_budget", return_value=4096):
                reader = page_reader(state, "task", state / "index.json", state / "environment.json")
                reader.read("child", "simulation-analyst")
            item = {
                "info": {
                    "role": "assistant",
                    "agent": "simulation-analyst",
                    "finish": "length",
                },
                "parts": [
                    {"type": "reasoning", "text": "PRIVATE"},
                    {
                        "type": "tool",
                        "tool": "submit",
                        "state": {"status": "error", "error": "Invalid arguments"},
                    },
                ],
            }
            result = snapshot({"id": "child"}, [item], {}, state)
            self.assertEqual("interrupted", result["status"])
            self.assertIn("output limit", result["error"])
            self.assertGreater(result["evidence"][0]["read_bytes"], 0)
            self.assertFalse(result["evidence"][0]["complete"])
            with patch("gnu_radio_review.evidence.output_budget", return_value=4096):
                read_all(reader, "child", "simulation-analyst")
                before = {p: p.read_bytes() for p in state.rglob("*") if p.is_file()}
                complete = snapshot({"id": "child"}, [item], {}, state)["evidence"][0]
                self.assertTrue(complete["complete"])
                self.assertEqual(complete["total_bytes"], complete["read_bytes"])
                self.assertEqual(before, {p: p.read_bytes() for p in state.rglob("*") if p.is_file()})
            self.assertNotIn("PRIVATE", json.dumps(result))
            item["info"]["error"] = {"name": "MessageAbortedError"}
            self.assertEqual(
                "stopped", snapshot({"id": "child"}, [item], {}, state)["status"]
            )
            item["info"].pop("error")
            item["info"]["finish"] = "tool-calls"
            self.assertEqual(
                "idle", snapshot({"id": "child"}, [item], {}, state)["status"]
            )
