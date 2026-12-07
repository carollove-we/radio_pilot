"""Conversation lifecycle, offline reads and presentation-only state caching."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from gnu_radio_flowgraph_ir.current import task_state_lock
from gnu_radio_review.designs import DesignStore
from gnu_radio_web.app import create_app
from gnu_radio_web.errors import WebError
from gnu_radio_web.history import SavedHistory
from gnu_radio_web.repository import Repository
from gnu_radio_web.settings import Settings

from .test_flowgraph_ir import BLOCK_INDEX, ENVIRONMENT
from .test_web import FakeOpenCode


class SavedHistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings = Settings(Path(self.tmp.name))
        self.history = SavedHistory(self.settings)
        self.history.database.parent.mkdir(parents=True)
        with sqlite3.connect(self.history.database) as db:
            db.executescript(
                "CREATE TABLE session(id TEXT,directory TEXT); CREATE TABLE message(id TEXT PRIMARY KEY,session_id TEXT,time_created INTEGER,data TEXT); CREATE TABLE part(id TEXT,message_id TEXT,session_id TEXT,data TEXT);"
            )
            db.execute(
                "INSERT INTO session VALUES(?,?)", ("ses-test", str(self.settings.root))
            )
            for i in range(5):
                mid = f"msg-{i:03}"
                db.execute(
                    "INSERT INTO message VALUES(?,?,?,?)",
                    (
                        mid,
                        "ses-test",
                        1000,
                        json.dumps({"role": "user", "time": {"created": 1000}}),
                    ),
                )
                for pid, data in [
                    ("text-" + mid, {"type": "text", "text": f"Message {i}"}),
                    (
                        "tool-" + mid,
                        {
                            "type": "tool",
                            "tool": "example",
                            "state": {
                                "status": "completed",
                                "input": {"huge": "x" * 10000},
                                "output": "x" * 10000,
                            },
                        },
                    ),
                ]:
                    db.execute(
                        "INSERT INTO part VALUES(?,?,?,?)",
                        (pid, mid, "ses-test", json.dumps(data)),
                    )

    def test_pages_keep_order_without_gaps_and_project_public_fields(self):
        messages, cursor = [], None
        for expected in (2, 2, 1):
            page, cursor = self.history.page("ses-test", limit=2, before=cursor)
            self.assertEqual(expected, len(page))
            messages = page + messages
        self.assertIsNone(cursor)
        self.assertEqual(
            [f"msg-{i:03}" for i in range(5)], [m["info"]["id"] for m in messages]
        )
        self.assertNotIn("huge", json.dumps(messages))
        self.assertNotIn("output", json.dumps(messages))

    def test_cursor_and_workspace_ownership_are_checked(self):
        for cursor in ("msg-001", "history-?", "history-WzFd"):
            with self.assertRaises(WebError):
                self.history.page("ses-test", limit=2, before=cursor)
        with sqlite3.connect(self.history.database) as db:
            db.execute("UPDATE session SET directory=?", ("/other/workspace",))
        with self.assertRaises(WebError):
            self.history.page("ses-test", limit=2)

    def test_registered_session_survives_a_workspace_move_and_deleted_sessions_are_denied(
        self,
    ):
        with sqlite3.connect(self.history.database) as db:
            db.execute("UPDATE session SET directory=?", ("/old/workspace",))
        repo = Repository(self.settings.database)
        repo.register(
            "task-0000000000000001", "ses-test", "Moved conversation", historical=True
        )
        history = SavedHistory(self.settings, repo)
        self.assertEqual(2, len(history.page("ses-test", limit=2)[0]))
        repo.delete("task-0000000000000001")
        with self.assertRaises(WebError):
            history.page("ses-test", limit=2)


class SessionStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings = Settings(Path(self.tmp.name))
        for path, value in (
            (self.settings.index, BLOCK_INDEX),
            (self.settings.environment, ENVIRONMENT),
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(value))
        self.app = create_app(self.settings, FakeOpenCode)
        self.client = TestClient(self.app)
        self.task = self.client.post(
            "/api/projects", json={"prompt": "Test DSP"}
        ).json()["task_id"]
        self.url = "/api/tasks/" + self.task

    def test_verified_display_is_reused_across_reads_and_restart(self):
        tasks = self.app.state.tasks
        with patch.object(
            tasks.graph, "validate", wraps=tasks.graph.validate
        ) as validate:
            first = self.client.get(self.url).json()
            second = self.client.get(self.url).json()
            self.assertEqual(1, validate.call_count)
            self.assertEqual(first["active_ir"], second["active_ir"])
        restarted = create_app(self.settings, FakeOpenCode)
        with patch.object(
            restarted.state.tasks.graph,
            "validate",
            side_effect=AssertionError("revalidation on read"),
        ):
            response = TestClient(restarted).get(self.url)
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual(first["active_ir"], response.json()["active_ir"])

    def test_changed_evidence_and_catalog_invalidate_display_cache(self):
        tasks = self.app.state.tasks
        self.client.get(self.url)
        path = self.settings.runs / self.task / "flowgraph-ir.json"
        original = path.read_bytes()
        doc = json.loads(original)
        doc["nodes"][0]["block_id"] = "missing_block"
        path.write_text(json.dumps(doc))
        response = self.client.get(self.url)
        self.assertEqual(409, response.status_code, response.text)
        self.assertIn("differs from its ID", response.text)
        path.write_bytes(original)
        self.client.get(self.url)
        self.settings.index.write_text(json.dumps({**BLOCK_INDEX, "blocks": []}))
        with patch.object(
            tasks.graph, "validate", wraps=tasks.graph.validate
        ) as validate:
            response = self.client.get(self.url)
            self.assertEqual(1, validate.call_count)
            self.assertEqual("failed", response.json()["validation"]["semantic"])

    def test_title_archive_restore_delete_work_without_agent(self):
        tasks = self.app.state.tasks
        tasks.bridge.available = False
        self.assertEqual(
            200,
            self.client.patch(
                "/api/projects/" + self.task, json={"title": "Renamed"}
            ).status_code,
        )
        self.assertEqual(
            "Renamed", self.client.get(self.url).json()["project"]["title"]
        )
        self.client.patch("/api/projects/" + self.task, json={"archived": True})
        self.assertEqual(
            [], self.client.get("/api/projects?limit=25").json()["projects"]
        )
        self.assertEqual(
            self.task,
            self.client.get("/api/projects?limit=25&archived=true").json()["projects"][
                0
            ]["task_id"],
        )
        self.client.patch("/api/projects/" + self.task, json={"archived": False})
        self.assertEqual(
            1, len(self.client.get("/api/projects?limit=25").json()["projects"])
        )
        self.assertEqual([], self.client.get(self.url + "/questions").json())
        self.assertEqual("offline", self.client.get(self.url).json()["agent_status"])
        self.assertEqual(
            200, self.client.delete("/api/projects/" + self.task).status_code
        )
        self.assertEqual(404, self.client.get(self.url).status_code)
        self.assertIsNone(tasks.repository.view(self.task))

    def test_conversation_design_has_progress_before_its_first_ir(self):
        tasks = self.app.state.tasks
        # This fixture records a legacy root graph for the cached-read tests.
        # Remove that temporary graph to exercise a conversation's first design.
        state = self.settings.runs / self.task
        for pointer in ("flowgraph-ir.json", "active-ir.json"):
            (state / pointer).unlink(missing_ok=True)
        before = self.client.get(self.url).json()
        self.assertEqual(self.task, before["project"]["task_id"])
        self.assertNotIn("conversation_id", before["project"])
        self.assertIsNone(before["ir"])
        self.assertIsNotNone(before["task_spec"])

        design = DesignStore(state).create(
            "New design",
            [
                {
                    "id": "goal",
                    "text": "Test DSP",
                    "sources": [{"source_kind": "user_message", "source_ref": "msg-0"}],
                }
            ],
            summary="Plan an independent DSP design",
        )
        with task_state_lock(self.settings.runs / design["design_id"]):
            response = self.client.get(self.url)
        self.assertEqual(200, response.status_code, response.text)
        loading = response.json()
        self.assertTrue(loading["snapshot_stale"])
        self.assertEqual(design["design_id"], loading["project"]["task_id"])
        self.assertEqual(self.task, loading["project"]["conversation_id"])
        self.assertIsNone(loading["active_ir"])
        self.assertEqual("pending", loading["stages"]["original_ir"]["status"])

        for phase, expected in (
            ("idle", "pending"),
            ("running", "running"),
            ("stopping", "running"),
            ("stopped", "stopped"),
            ("blocked", "blocked"),
            ("idle", "pending"),
        ):
            with self.subTest(phase=phase):
                tasks.bridge.statuses[self.task] = phase
                response = self.client.get(self.url)
                self.assertEqual(200, response.status_code, response.text)
                state = response.json()
                self.assertEqual(design["design_id"], state["project"]["task_id"])
                self.assertEqual(self.task, state["project"]["conversation_id"])
                self.assertNotIn("designs", state)
                self.assertIsNone(state["ir"])
                self.assertIsNone(state["active_ir"])
                self.assertEqual(expected, state["stages"]["original_ir"]["status"])
                for stage in (
                    "original_review",
                    "experiment",
                    "experiment_review",
                    "simulation",
                    "delivery",
                ):
                    self.assertEqual("pending", state["stages"][stage]["status"])
        tasks.bridge.errors[self.task] = {"message": "Design blocked before IR"}
        self.assertEqual(
            "blocked",
            self.client.get(self.url).json()["stages"]["original_ir"]["status"],
        )
        tasks.bridge.errors.clear()
        self.assertEqual(
            "pending",
            self.client.get(self.url).json()["stages"]["original_ir"]["status"],
        )
