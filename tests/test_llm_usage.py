import json
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from gnu_radio_review.designs import DesignStore
from gnu_radio_review.task_spec import TaskSpecStore
from gnu_radio_web.app import create_app
from gnu_radio_web.settings import Settings

from .test_web import FakeOpenCode


class UsageApiTests(unittest.TestCase):
    def test_designs_share_root_totals_and_deduplicate_records_without_inventing_usage(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings = Settings(root)
            app = create_app(settings, FakeOpenCode)
            session = "usage-conversation"
            root_id = TaskSpecStore.task_id_for_session(session)
            conversation = settings.runs / root_id
            TaskSpecStore().record(
                conversation,
                session,
                [{"message_id": "goal", "text": "Offline DSP"}],
                capture_only=True,
            )
            store = DesignStore(conversation)
            first = store.create(
                "First design",
                [
                    {
                        "id": "first",
                        "text": "Offline DSP.",
                        "sources": [
                            {"source_kind": "user_message", "source_ref": "goal"}
                        ],
                    }
                ],
                summary="Offline DSP",
            )
            second = store.create(
                "Second design",
                first["task_spec"]["requirements"],
                first["design_id"],
                summary="Second offline design",
            )
            repo = app.state.tasks.repository
            repo.register(root_id, session, "Usage")
            base = {
                "schema_version": "llm-call/v1",
                "root_session_id": session,
                "conversation_id": root_id,
            }
            sample = {
                **base,
                "call_id": "1",
                "role": "dsp-reviewer",
                "task_id": first["design_id"],
                "input_tokens": 15,
                "output_tokens": 7,
                "reasoning_tokens": 5,
                "other_output_tokens": 2,
                "total_tokens": 22,
            }
            other = {
                **base,
                "call_id": "2",
                "role": "gnu-radio-block-planner",
                "task_id": second["design_id"],
                "input_tokens": 13,
                "output_tokens": 2,
                "total_tokens": 15,
            }
            missing = {**base, "call_id": "3", "role": "gnu-radio-block-planner", "finish_reason": "aborted"}
            unrelated = {**sample, "call_id": "4", "root_session_id": "other"}
            log = root / ".cache/gnu-radio-usage" / f"{root_id}.jsonl"
            log.parent.mkdir(parents=True)
            log.write_text(
                "\n".join(
                    json.dumps(row)
                    for row in [sample, sample, other, missing, unrelated]
                )
                + '\n{"truncated":'
            )
            before = repo.get(root_id)["updated_at"]
            with TestClient(app) as client:
                for design in [root_id, first["design_id"], second["design_id"]]:
                    response = client.get(f"/api/tasks/{design}/llm-usage")
                    self.assertEqual(200, response.status_code, response.text)
                    value = response.json()
                    self.assertEqual(
                        (3, 37, 1, 1, 5, 2),
                        tuple(
                            value[k]
                            for k in (
                                "calls",
                                "total_tokens",
                                "missing_usage",
                                "missing_output_breakdown",
                                "reasoning_tokens",
                                "other_output_tokens",
                            )
                        ),
                    )
                    self.assertEqual({"aborted": 1}, value["incomplete_reasons"])
                    self.assertEqual(2, len(value["roles"]))
                    self.assertEqual(0, value["roles"][1]["known"]["reasoning_tokens"])
                self.assertEqual(
                    404,
                    client.get(
                        "/api/tasks/task-ffffffffffffffff/llm-usage"
                    ).status_code,
                )
            self.assertEqual(before, repo.get(root_id)["updated_at"])
