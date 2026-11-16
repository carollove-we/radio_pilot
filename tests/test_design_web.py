import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from gnu_radio_execution.cli import main as execute_cli
from gnu_radio_review.designs import DesignStore
from gnu_radio_review.task_spec import TaskSpecStore
from gnu_radio_web.app import create_app
from gnu_radio_web.settings import Settings

from .test_complete_experiment import complete_fixture
from .test_simulation import _installed_grc
from .test_web import FakeOpenCode


@unittest.skipUnless(_installed_grc(), "requires installed GNU Radio")
class DesignWebTests(unittest.TestCase):
    def test_design_selection_and_runner_reject_another_designs_delivery(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(Path(tmp))
            settings.runs.mkdir(parents=True)
            workflow, document = complete_fixture(settings.runs)
            workflow.submit(document, expected_epoch=2)
            for target, source in ((settings.index, workflow.block_index), (settings.environment, workflow.environment)):
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(source.read_bytes())
            metadata = json.loads((workflow.state_dir / "design.json").read_text())
            owner = settings.runs / metadata["conversation_id"]
            spec = TaskSpecStore().load(workflow.state_dir)
            store = DesignStore(owner)
            second = store.create("Second design", spec["requirements"], workflow.task_id, summary="A second independent design")
            app = create_app(settings, FakeOpenCode)
            app.state.tasks.repository.register(owner.name, spec["source_session_id"], "Conversation")
            with TestClient(app) as client:
                response = client.get(f"/api/tasks/{workflow.task_id}")
                self.assertEqual(200, response.status_code, response.text)
                self.assertEqual(workflow.task_id, response.json()["project"]["task_id"])
                self.assertEqual([], response.json()["artifact_diagnostics"])
                self.assertNotIn("invalidated", {s["status"] for s in response.json()["stages"].values()})
                self.assertEqual(3, len(response.json()["context"]["experiment"]["simulation_flowgraph"]["nodes"]))
                self.assertEqual(2, len(response.json()["designs"]["designs"]))
                selected = client.post(f"/api/tasks/{second['design_id']}/designs/select", json={
                    "design_id": workflow.task_id, "expected_active_design_id": second["design_id"],
                })
                self.assertEqual(200, selected.status_code, selected.text)
                self.assertEqual(workflow.task_id, selected.json()["active_design_id"])
                rejected = client.post(f"/api/tasks/{second['design_id']}/execution", json={
                    "base_ir_id": workflow.original()[0]["artifact"]["ir_id"],
                    "experiment_id": "dsp-experiment-" + "a" * 16,
                    "review_id": "dsp-experiment-review-" + "b" * 16,
                })
                self.assertEqual(409, rejected.status_code, rejected.text)
                self.assertFalse((workflow.state_dir / "execution.json").exists())

    def test_recent_status_follows_the_current_design(self):
        from .review_evidence import evidence_args

        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(Path(tmp))
            settings.runs.mkdir(parents=True)
            workflow, document = complete_fixture(settings.runs)
            spec = TaskSpecStore().load(workflow.state_dir)
            owner = spec["conversation_id"]
            receipt = workflow.submit(document, expected_epoch=2)
            workflow.review({
                "schema_version": "dsp-experiment-review/v1",
                "flowgraph_ir_id": document["flowgraph_ir_id"],
                "experiment_id": receipt["experiment_id"],
                "verdict": "approved",
                "summary": "Reviewed finite magnitude test.",
                "findings": [],
            }, **evidence_args(workflow, "experiment"))
            workflow.execute()
            workflow.report({
                "schema_version": "dsp-analysis/v1",
                "route": "release",
                "stage": "delivery",
                "summary": "Frozen magnitude and frame-count predictions passed.",
                "evidence": [workflow.run_get()["report_id"]],
                "self_check": ["Checked the recorded simulation and compilation."],
                "remaining_uncertainty": [],
            })
            for target, source in (
                (settings.index, workflow.block_index),
                (settings.environment, workflow.environment),
            ):
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(source.read_bytes())
            app = create_app(settings, FakeOpenCode)
            app.state.tasks.repository.register(owner, spec["source_session_id"], "Conversation")
            with TestClient(app) as client:
                def recent():
                    response = client.get("/api/projects")
                    self.assertEqual(200, response.status_code, response.text)
                    self.assertEqual([owner], [row["task_id"] for row in response.json()])
                    row = response.json()[0]
                    self.assertEqual("Conversation", row["title"])
                    return row["status"], row["simulation"], row["delivery"]

                self.assertEqual(("completed", "passed", "passed"), recent())

                second = DesignStore(settings.runs / owner).create(
                    "Second design", spec["requirements"], workflow.task_id,
                    summary="Independent unfinished design",
                )
                self.assertEqual(("pending", "pending", "pending"), recent())
                selected = client.post(f"/api/tasks/{owner}/designs/select", json={
                    "design_id": workflow.task_id,
                    "expected_active_design_id": second["design_id"],
                })
                self.assertEqual(200, selected.status_code, selected.text)
                self.assertEqual(("completed", "passed", "passed"), recent())

    def test_cli_resolves_only_the_explicit_design_in_its_conversation(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = "runner-selector"
            owner = Path(tmp) / TaskSpecStore.task_id_for_session(session)
            TaskSpecStore().record(owner, session, [{"message_id": "goal", "text": "Design a file converter"}], capture_only=True)
            store = DesignStore(owner)
            design = store.create("Converter", [{"id": "goal", "text": "A finite file converter.", "sources": [{"source_kind": "user_message", "source_ref": "goal"}]}], summary="Convert files offline")
            args = ["gra-execute", "--conversation-dir", str(owner), "--design-id", design["design_id"],
                    "--expected-ir-id", "ir", "--expected-experiment-id", "experiment", "--expected-review-id", "review"]
            with patch("sys.argv", args), patch("gnu_radio_execution.cli.FinalFlowgraphExecutor") as runner, contextlib.redirect_stdout(io.StringIO()):
                runner.return_value.run.return_value = {"outcome": "executed"}
                self.assertEqual(0, execute_cli())
                self.assertEqual(owner.parent / design["design_id"], runner.call_args.kwargs["state_dir"])
                self.assertEqual(design["design_id"], runner.call_args.kwargs["task_id"])
            args[args.index("--design-id") + 1] = "task-0000000000000000"
            with patch("sys.argv", args), patch("gnu_radio_execution.cli.FinalFlowgraphExecutor") as runner, contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(2, execute_cli())
                runner.assert_not_called()

    def test_restored_ir_rejects_old_epoch_even_when_ir_hash_matches(self):
        from gnu_radio_review import ReviewerClearanceResolver
        from gnu_radio_artifacts import read_object
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(Path(tmp))
            settings.runs.mkdir(parents=True)
            workflow, _ = complete_fixture(settings.runs)
            original, clearance, index, environment = workflow.original()
            for target, source in ((settings.index, workflow.block_index), (settings.environment, workflow.environment)):
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(source.read_bytes())
            spec = TaskSpecStore().load(workflow.state_dir)
            app = create_app(settings, FakeOpenCode)
            app.state.tasks.repository.register(spec["conversation_id"], spec["source_session_id"], "Epoch ABA")
            with TestClient(app) as client:
                ir_id = original["artifact"]["ir_id"]
                for epoch, rate in ((2, 96000), (3, 48000)):
                    response = client.post(f"/api/tasks/{workflow.task_id}/operations", json={
                        "base_ir_id": ir_id, "expected_epoch": epoch,
                        "operations": [{"op": "set_variable", "variable_id": "audio_rate", "value_type": "integer", "value": rate}],
                    })
                    self.assertEqual(200, response.status_code, response.text)
                    ir_id = response.json()["active_ir"]["flowgraph_ir_id"]
                self.assertEqual(original["artifact"]["ir_id"], ir_id)
                self.assertEqual(4, read_object(workflow.state_dir / "task-epoch.json")["epoch"])
                rejected = client.post(f"/api/tasks/{workflow.task_id}/operations", json={
                    "base_ir_id": ir_id, "expected_epoch": 2,
                    "operations": [{"op": "set_variable", "variable_id": "audio_rate", "value_type": "integer", "value": 192000}],
                })
                self.assertEqual(409, rejected.status_code, rejected.text)
                self.assertEqual("STALE_EPOCH", rejected.json()["code"])
                self.assertFalse((workflow.state_dir / "reviewer-clearance.json").exists())
                with self.assertRaisesRegex(ValueError, "epoch is stale"):
                    ReviewerClearanceResolver().resolve_from_history(clearance, workflow.state_dir / "flowgraphs", workflow.state_dir / "reviews", index, environment)
