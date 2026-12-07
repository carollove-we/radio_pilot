"""Replay native OpenCode deltas before a message has been committed to SQLite."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

import httpx

from gnu_radio_web.events import Events
from gnu_radio_web.opencode import OpenCode
from gnu_radio_web.repository import Repository
from gnu_radio_web.settings import Settings
from gnu_radio_web.streaming import LiveMessages


def part(kind="reasoning", text="", **extra):
    return {
        "sessionID": "root",
        "messageID": "reply",
        "id": "part",
        "type": kind,
        "text": text,
        "time": {"start": 1000},
        **extra,
    }


class StreamingTests(unittest.TestCase):
    def test_live_reasoning_is_progress_metadata_while_persisted_part_is_empty(self):
        live = LiveMessages()
        live.update(part(), now=1000)
        delta = {
            "sessionID": "root",
            "messageID": "reply",
            "partID": "part",
            "field": "text",
            "delta": "private reasoning",
        }
        self.assertTrue(live.delta(delta, now=2000))
        self.assertFalse(live.delta(delta, now=2100))
        messages = [{"info": {"id": "reply", "role": "assistant"}, "parts": [part()]}]
        merged = live.merge("root", messages)
        self.assertEqual(34, merged[0]["info"]["model_activity"]["received_characters"])
        self.assertEqual(2100, merged[0]["info"]["model_activity"]["updated_at_ms"])
        self.assertNotIn("private reasoning", json.dumps(merged))
        self.assertNotIn("private reasoning", str(live.parts))
        self.assertNotIn("model_activity", messages[0]["info"])

    def test_public_text_streams_and_final_native_message_replaces_live_cache(self):
        live = LiveMessages()
        live.update(part("text"), now=1000)
        for now, text in ((2000, "Hello "), (2300, "world")):
            live.delta(
                {
                    "sessionID": "root",
                    "messageID": "reply",
                    "partID": "part",
                    "field": "text",
                    "delta": text,
                },
                now=now,
            )
        pending = [
            {"info": {"id": "reply", "role": "assistant"}, "parts": [part("text")]}
        ]
        self.assertEqual(
            "Hello world", live.merge("root", pending)[0]["parts"][0]["text"]
        )
        final = [
            {
                "info": {
                    "id": "reply",
                    "role": "assistant",
                    "time": {"completed": 3000},
                },
                "parts": [part("text", "Hello world!")],
            }
        ]
        self.assertEqual(final, live.merge("root", final))
        self.assertEqual({}, live.parts)

    def test_other_session_and_unknown_part_deltas_do_not_patch_a_message(self):
        live = LiveMessages()
        live.update(part("text"))
        self.assertFalse(
            live.delta(
                {
                    "sessionID": "other",
                    "messageID": "reply",
                    "partID": "part",
                    "field": "text",
                    "delta": "foreign",
                }
            )
        )
        self.assertFalse(
            live.delta(
                {
                    "sessionID": "root",
                    "messageID": "reply",
                    "partID": "unknown",
                    "field": "text",
                    "delta": "unknown",
                }
            )
        )


class StreamingBridgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_design_runtime_event_reaches_the_conversation_once(self):
        events = Events()
        events.link_design("conversation", "design")
        async with events.subscribe("conversation") as queue:
            events.publish("design", "runtime_status", running=True)
            event = queue.get_nowait()
            self.assertEqual("runtime_status", event["type"])
            self.assertEqual("conversation", event["task_id"])
            self.assertTrue(event["running"])
            self.assertTrue(queue.empty())

    async def test_monitor_forwards_bounded_progress_to_the_conversation_design(self):
        from gnu_radio_review.task_spec import TaskSpecStore

        with tempfile.TemporaryDirectory() as directory:
            settings = Settings(Path(directory))
            repository = Repository(settings.database)
            task = TaskSpecStore.task_id_for_session("root")
            repository.register(task, "root", "Streaming")
            events = Events()
            events.link_design(task, "design")
            native = [
                {"type": "message.part.updated", "properties": {"part": part()}},
                *[
                    {
                        "type": "message.part.delta",
                        "properties": {
                            "sessionID": "root",
                            "messageID": "reply",
                            "partID": "part",
                            "field": "text",
                            "delta": "secret",
                        },
                    }
                    for _ in range(100)
                ],
            ]

            def respond(request):
                if request.url.path == "/event":
                    return httpx.Response(
                        200,
                        text="".join(
                            "data: " + json.dumps(row) + "\n\n" for row in native
                        ),
                    )
                return httpx.Response(
                    200, json={} if request.url.path == "/session/status" else []
                )

            bridge = OpenCode(settings, events, repository)
            await bridge.client.aclose()
            bridge.client = httpx.AsyncClient(
                base_url="http://host.test", transport=httpx.MockTransport(respond)
            )
            async def refresh(_):
                await asyncio.sleep(0)
            bridge.refresh = refresh
            async with events.subscribe("design") as queue:
                monitor = asyncio.create_task(bridge.monitor())
                try:
                    async def next_progress():
                        # Availability can be published before the first delta.
                        while True:
                            event = await queue.get()
                            if event["type"] == "agent_progress":
                                return event

                    event = await asyncio.wait_for(next_progress(), timeout=2)
                    self.assertEqual("agent_progress", event["type"])
                    self.assertNotIn("secret", json.dumps(event))
                    self.assertLess(queue.qsize(), 3)
                finally:
                    monitor.cancel()
                    await asyncio.gather(monitor, return_exceptions=True)
                    await bridge.close()
