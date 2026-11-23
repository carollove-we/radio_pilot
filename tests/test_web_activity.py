import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from gnu_radio_web.events import Events
from gnu_radio_web.opencode import OpenCode
from gnu_radio_web.repository import Repository
from gnu_radio_web.settings import Settings
from gnu_radio_web.tasks import Tasks

TASK = "task-0123456789abcdef"
OLD = "2026-01-01T00:00:00.000000+00:00"
NEW = "2026-01-02T00:00:00.000000+00:00"


class ActivityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "metadata.sqlite3"
        self.repo = Repository(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def legacy_project(self):
        self.repo.register(TASK, "ses-root", "Old", historical=True)
        with self.repo.connect() as db:
            db.execute("UPDATE projects SET updated_at=?", (NEW,))

    def test_legacy_backfill_uses_original_time_once_and_deduplicates(self):
        self.legacy_project()
        self.repo.reconcile_activity(TASK, [("report-1", OLD)])
        self.assertEqual(OLD, self.repo.get(TASK)["updated_at"])
        restarted = Repository(self.path)
        # Re-emitting a stable ID with a newer observation time cannot replace it.
        restarted.reconcile_activity(TASK, [("report-1", NEW)])
        self.assertEqual(OLD, restarted.get(TASK)["updated_at"])
        restarted.reconcile_activity(TASK, [("offline-report-2", NEW)])
        self.assertEqual(NEW, restarted.get(TASK)["updated_at"])
        Repository(self.path).reconcile_activity(TASK, [])
        self.assertEqual(NEW, self.repo.get(TASK)["updated_at"])

    def test_unknown_history_is_not_invented_and_new_projects_keep_creation(self):
        self.legacy_project()
        self.repo.reconcile_activity(TASK, [])
        self.assertEqual("", self.repo.get(TASK)["updated_at"])
        other = "task-1111111111111111"
        with patch("gnu_radio_web.repository.now", return_value=NEW):
            self.repo.register(other, "ses-new", "New")
        self.repo.reconcile_activity(other, [("old-result", OLD)])
        self.assertEqual(NEW, self.repo.get(other)["updated_at"])

    def test_baseline_keeps_an_already_correct_source_time(self):
        self.legacy_project()
        self.repo.reconcile_activity(TASK, [("report", NEW)])
        self.assertEqual(NEW, self.repo.get(TASK)["updated_at"])

    def test_reads_layout_and_noop_edits_do_not_touch_time(self):
        self.legacy_project()
        self.repo.reconcile_activity(TASK, [("report", OLD)])
        self.repo.get(TASK)
        self.repo.list()
        self.repo.history(TASK)
        self.repo.update(TASK)
        self.repo.update(TASK, title="Old", archived=False)
        self.repo.save_layout(
            TASK, SimpleNamespace(ir_id="ir", positions={}, workspace={"zoom": 2})
        )
        self.assertEqual(OLD, self.repo.get(TASK)["updated_at"])
        with patch("gnu_radio_web.repository.now", return_value=NEW):
            self.repo.update(TASK, title="Renamed")
        self.assertEqual(NEW, self.repo.get(TASK)["updated_at"])

    def test_history_backfill_and_new_failed_attempts_are_activity(self):
        self.legacy_project()
        with self.repo.connect() as db:
            db.execute(
                "INSERT INTO run_history(task_id,action,status,detail,created_at) VALUES(?,?,?,?,?)",
                (TASK, "hardware_preflight", "blocked", "{}", OLD),
            )
        self.repo.reconcile_activity(TASK, [])
        self.assertEqual(OLD, self.repo.get(TASK)["updated_at"])
        with patch("gnu_radio_web.repository.now", return_value=NEW):
            self.repo.run(TASK, "execute", "failed", {"error": "blocked"})
        self.assertEqual(NEW, self.repo.get(TASK)["updated_at"])
        self.assertEqual(2, len(self.repo.history(TASK)))

    def test_untrusted_times_and_deleted_project_cannot_enter_ledger(self):
        self.legacy_project()
        self.repo.reconcile_activity(TASK, [("ok", OLD)])
        self.repo.reconcile_activity(
            TASK,
            [
                ("bad", "not a date"),
                ("naive", "2026-01-03T00:00:00"),
                ("future", "2999-01-01T00:00:00Z"),
            ],
        )
        self.assertEqual(OLD, self.repo.get(TASK)["updated_at"])
        self.repo.delete(TASK)
        self.repo.reconcile_activity(TASK, [("later", NEW)])
        with self.repo.connect() as db:
            self.assertEqual(
                0, db.execute("SELECT COUNT(*) FROM project_activity").fetchone()[0]
            )

    def test_state_refresh_and_new_tasks_instance_do_not_write_activity(self):
        self.legacy_project()
        self.repo.reconcile_activity(TASK, [("report", OLD)])
        snapshot = {
            "project": self.repo.get(TASK),
            "active_ir": None,
            "stages": {},
            "status": "pending",
            "agent_running": False,
            "agent_status": "idle",
            "runtime_running": False,
            "flowgraph_running": False,
            "hardware": {"status": "pending", "issues": []},
            "integrity_error": None,
        }
        snapshot["stages"] = {
            k: {"status": "pending"}
            for k in ("dsp_core", "experiment", "simulation", "delivery")
        }
        for status in ("idle", "running", "idle"):
            tasks = Tasks(
                Settings(Path(self.tmp.name)), self.repo, None, None, None, Events()
            )
            snapshot["agent_status"] = status
            with patch.object(tasks, "conversation_snapshot", return_value=snapshot):
                asyncio.run(tasks.refresh(TASK))
            self.assertEqual(OLD, self.repo.get(TASK)["updated_at"])


class MessageRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_pagination_and_child_messages_recover_without_retiming(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = Repository(root / "metadata.sqlite3")
            repo.register(TASK, "ses-root", "Old", historical=True)
            bridge = OpenCode(Settings(root), Events(), repo)
            calls = []

            def info(session, number, timestamp):
                return {
                    "info": {
                        "id": f"msg-{number:04d}",
                        "sessionID": session,
                        "role": "assistant",
                        "time": {"created": timestamp, "completed": timestamp + 1},
                    }
                }

            async def request(method, path, **kwargs):
                calls.append((path, kwargs))
                if path == "/session/ses-root/children":
                    return [{"id": "ses-child", "parentID": "ses-root"}]
                if path == "/session/ses-child/children":
                    return []
                if path == "/session/ses-child/message":
                    return [info("ses-child", 200, 1767312000000)], {}
                if kwargs.get("params", {}).get("before"):
                    self.assertEqual("opaque-root-next", kwargs["params"]["before"])
                    return [info("ses-root", 0, 1767225600000)], {}
                return [info("ses-root", n, 1767225600000 + n) for n in range(1, 101)], {"x-next-cursor": "opaque-root-next"}

            bridge.request = request
            try:
                await bridge.reconcile_messages()
                timestamp = repo.get(TASK)["updated_at"]
                self.assertEqual("2026-01-02T00:00:00.001000+00:00", timestamp)
                self.assertTrue(
                    any(
                        k.get("params", {}).get("before") == "opaque-root-next"
                        for _, k in calls
                    )
                )
                await bridge.reconcile_messages()
                self.assertEqual(timestamp, repo.get(TASK)["updated_at"])
                with repo.connect() as db:
                    self.assertEqual(
                        204,
                        db.execute("SELECT COUNT(*) FROM project_activity").fetchone()[
                            0
                        ],
                    )
            finally:
                await bridge.close()
