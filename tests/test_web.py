from __future__ import annotations

import asyncio
import copy
import json
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient

from gnu_radio_dsp_experiment.runtime import ExperimentRunner
from gnu_radio_flowgraph_ir import FlowgraphIrRecorder
from gnu_radio_flowgraph_ir.current import (
    CURRENT_POINTERS,
    advance_active_ir,
    task_state_lock,
    write_pointer,
)
from gnu_radio_review import (
    DspReviewRecorder,
    ReviewArtifactStore,
    ReviewContextBuilder,
)
from gnu_radio_review.task_spec import TaskSpecStore
from gnu_radio_web.app import create_app
from gnu_radio_web.errors import WebError
from gnu_radio_web.events import Events
from gnu_radio_web.models import GraphOperations
from gnu_radio_web.opencode import OpenCode
from gnu_radio_web.settings import Settings

from .test_flowgraph_ir import (
    BLOCK_INDEX,
    ENVIRONMENT,
    flowgraph_document,
    source_review,
)
from .test_review import review_document


class FakeOpenCode:
    """Test-only host; production always requires a real OpenCode session."""

    def __init__(self, settings, events, repository):
        self.settings, self.events, self.repository = settings, events, repository
        self.statuses = {}
        self.errors = {}
        self.refresh = None
        self.messages_by_session = {}
        self.continuations = []
        self.created = 0

    async def create(self, title):
        self.created += 1
        return {"id": f"ses-web-test-{self.created}"}

    async def busy(self, task, session):
        return self.statuses.get(task) == "running"

    async def capture(self, session, text):
        task = TaskSpecStore.task_id_for_session(session)
        messages = self.messages_by_session.setdefault(session, [])
        messages.append(
            {"message_id": f"msg-{len(messages)}", "text": text, "attachments": []}
        )
        state = self.settings.runs / task
        with task_state_lock(state):
            TaskSpecStore().record(state, session, messages)

    async def continue_task(self, task, session, *, review_only=False, message_turn=False):
        if await self.busy(task, session):
            raise WebError("AGENT_BUSY", "Agent is running", 409)
        self.continuations.append((task, review_only))
        state = self.settings.runs / task
        if not (state / "active-ir.json").exists():
            artifact = FlowgraphIrRecorder().record(
                flowgraph_document(), BLOCK_INDEX, ENVIRONMENT
            )
            with task_state_lock(state):
                write_pointer(state / "flowgraph-ir.json", artifact)
                write_pointer(
                    state / "flowgraphs" / f"{artifact['artifact']['ir_id']}.json",
                    artifact,
                )
                advance_active_ir(
                    state, artifact["artifact"]["ir_id"], changed=True, previous=None
                )
        self.events.publish(task, "ir_updated")

    async def stop(self, task, session):
        self.statuses[task] = "stopped"
        self.events.publish(task, "agent_stopped")
        return {"stopped": True, "session_id": session}

    async def monitor(self):
        await asyncio.Event().wait()

    async def close(self):
        pass


class WebApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.settings = Settings(self.root)
        self.settings.index.parent.mkdir(parents=True)
        self.settings.index.write_text(json.dumps(BLOCK_INDEX))
        self.settings.environment.parent.mkdir(parents=True)
        self.settings.environment.write_text(json.dumps({**ENVIRONMENT, "devices": []}))
        self.app = create_app(self.settings, FakeOpenCode)
        self.client = TestClient(self.app)
        self.client.__enter__()
        response = self.client.post(
            "/api/projects", json={"title": "Web task", "prompt": "Test DSP"}
        )
        self.assertEqual(201, response.status_code, response.text)
        self.task = response.json()["task_id"]
        self.url = "/api/tasks/" + self.task
        self.state = self.settings.runs / self.task
        self.ir = self.client.get(self.url).json()["active_ir"]["flowgraph_ir_id"]

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.tmp.cleanup()

    def test_task_timestamp_survives_reads_and_web_service_restart(self):
        # The fake Planner creates a real IR after project creation. Reconcile
        # that genuine activity before measuring read/restart stability.
        self.app.state.tasks.reconcile_artifacts(self.task)
        before = self.app.state.tasks.repository.get(self.task)["updated_at"]
        for _ in range(3):
            self.assertEqual(200, self.client.get("/api/projects").status_code)
            self.assertEqual(200, self.client.get(self.url).status_code)
            self.client.portal.call(self.app.state.tasks.refresh, self.task)
        self.assertEqual(
            before, self.app.state.tasks.repository.get(self.task)["updated_at"]
        )
        restarted = create_app(self.settings, FakeOpenCode)
        with TestClient(restarted) as client:
            self.assertEqual(
                before, client.get(self.url).json()["project"]["updated_at"]
            )
            self.assertEqual(
                before, client.get("/api/projects").json()[0]["updated_at"]
            )

    def test_empty_conversation_has_no_requirements_or_agent_turn(self):
        bridge = self.app.state.tasks.bridge
        before = len(bridge.continuations)
        response = self.client.post("/api/projects", json={})
        self.assertEqual(201, response.status_code, response.text)
        task = response.json()["task_id"]
        state = self.client.get("/api/tasks/" + task).json()
        self.assertEqual("New conversation", state["project"]["title"])
        self.assertIsNone(state["ir"])
        self.assertIsNone(state["task_spec"])
        self.assertEqual("pending", state["status"])
        self.assertEqual(before, len(bridge.continuations))
        self.assertFalse((self.settings.runs / task / "conversation.json").exists())

    def test_first_question_can_remain_a_conversation_without_an_ir(self):
        from unittest.mock import AsyncMock
        task = self.client.post("/api/projects", json={}).json()["task_id"]
        bridge = self.app.state.tasks.bridge
        with patch.object(bridge, "continue_task", new=AsyncMock()) as turn:
            response = self.client.post("/api/tasks/" + task + "/messages", json={"text": "What is a sample rate?"})
        self.assertEqual(202, response.status_code, response.text)
        turn.assert_awaited_once()
        state = self.client.get("/api/tasks/" + task).json()
        self.assertEqual("pending", state["status"])
        self.assertIsNone(state["ir"])
        self.assertIsNone(state["agent_error"])
        self.assertEqual("What is a sample rate?", state["task_spec"]["messages"][0]["text"])
        self.assertEqual(422, self.client.post("/api/tasks/" + task + "/messages", json={"text": "  "}).status_code)

    def test_native_title_sync_preserves_manual_titles_and_activity_time(self):
        task = self.client.post("/api/projects", json={}).json()["task_id"]
        repo = self.app.state.tasks.repository
        bridge = OpenCode(self.settings, Events(), repo)
        self.addCleanup(lambda: asyncio.run(bridge.close()))
        timestamp = repo.get(task)["updated_at"]
        bridge.sync_title(task, {"title": "New session - 2026-10-23T12:00:00.000Z"})
        self.assertEqual("New conversation", repo.get(task)["title"])
        bridge.sync_title(task, {"title": "Understanding sample rates"})
        self.assertEqual("Understanding sample rates", self.client.get("/api/tasks/" + task).json()["project"]["title"])
        self.assertEqual(timestamp, repo.get(task)["updated_at"])
        self.client.patch("/api/projects/" + task, json={"title": "My notes"})
        bridge.sync_title(task, {"title": "Another generated title"})
        self.assertEqual("My notes", repo.get(task)["title"])
        bridge.sync_title(self.task, {"title": "Do not replace explicit titles"})
        self.assertEqual("Web task", repo.get(self.task)["title"])

    def test_two_review_progress_has_no_core_stage(self):
        bridge = self.app.state.tasks.bridge
        bridge.statuses[self.task] = "running"
        bridge.active_stages = {self.task: {"delegation": "experiment_review"}}
        state = self.client.get(self.url).json()
        self.assertEqual("running", state["stages"]["experiment_review"]["status"])
        self.assertNotIn("core_review", state["stages"])

    def test_only_changed_metadata_and_accepted_messages_advance_timestamp(self):
        repository = self.app.state.tasks.repository
        before = repository.get(self.task)["updated_at"]
        for body in ({}, {"title": "Web task"}, {"archived": False}):
            response = self.client.patch("/api/projects/" + self.task, json=body)
            self.assertEqual(200, response.status_code)
            self.assertEqual(before, response.json()["updated_at"])
        renamed = self.client.patch(
            "/api/projects/" + self.task, json={"title": "Renamed"}
        )
        self.assertGreater(renamed.json()["updated_at"], before)
        response = self.client.post(
            self.url + "/messages", json={"text": "Change requirement"}
        )
        self.assertEqual(202, response.status_code, response.text)
        self.assertGreater(
            repository.get(self.task)["updated_at"], renamed.json()["updated_at"]
        )
        first_message_time = repository.get(self.task)["updated_at"]
        spec = (self.state / "task-spec.json").read_bytes()
        response = self.client.post(self.url + "/messages", json={"text": "Explain only"})
        self.assertEqual(202, response.status_code)
        self.assertGreater(repository.get(self.task)["updated_at"], first_message_time)
        self.assertEqual(spec, (self.state / "task-spec.json").read_bytes())

    def operation(self, ops, base=None):
        return self.client.post(
            self.url + "/operations",
            json={"base_ir_id": base or self.ir, "operations": ops},
        )

    def set_rate(self, value):
        return {
            "op": "set_variable",
            "variable_id": "audio_rate",
            "value_type": "integer",
            "value": value,
        }

    def save_original_review(self, verdict="revise"):
        tasks = self.app.state.tasks
        ir = tasks.artifacts.object(self.task, "flowgraph-ir.json")
        index, environment = tasks.graph.facts(ir)
        spec = TaskSpecStore().load(self.state)
        active = json.loads((self.state / "active-ir.json").read_text())
        context = ReviewContextBuilder().build(ir, index, environment, spec, active)
        document = review_document(ir["artifact"]["ir_id"])
        document.update(
            {
                key: context[key]
                for key in (
                    "task_spec_id",
                    "active_ir_epoch",
                    "review_state_id",
                )
            }
        )
        document["verdict"] = verdict
        review = DspReviewRecorder().record(
            document, ir, index, environment, spec, active
        )
        ReviewArtifactStore(
            self.state / "dsp-review.json", self.state / "reviews"
        ).save(review)
        return review

    def assert_downstream_pending(self, snapshot, *, include_review=False):
        stages = ["experiment", "experiment_review", "simulation", "delivery"]
        if include_review:
            stages.insert(0, "original_review")
        for stage in stages:
            with self.subTest(stage=stage):
                self.assertEqual("pending", snapshot["stages"][stage]["status"])
                self.assertIsNone(snapshot["stages"][stage]["artifact_id"])

    def test_revising_unreviewed_ir_keeps_unstarted_stages_pending(self):
        # A fixture staging directory is not a submitted experiment.
        (
            self.state / "dsp-experiments" / "dsp-experiment-unsubmitted" / "fixtures"
        ).mkdir(parents=True)
        response = self.operation([self.set_rate(24000)])
        self.assertEqual(200, response.status_code, response.text)
        snapshot = self.client.get(self.url).json()
        self.assertEqual(2, snapshot["active_ir"]["epoch"])
        self.assert_downstream_pending(snapshot, include_review=True)

    def test_first_review_rejection_keeps_unstarted_stages_pending(self):
        response = self.operation([self.set_rate(24000)])
        self.assertEqual(200, response.status_code, response.text)
        for verdict, status in (("revise", "rejected"), ("blocked", "blocked")):
            with self.subTest(verdict=verdict):
                review = self.save_original_review(verdict)
                snapshot = self.client.get(self.url).json()
                self.assertIsNone(snapshot["integrity_error"])
                self.assertEqual(status, snapshot["status"])
                self.assertEqual(
                    status, snapshot["stages"]["original_review"]["status"]
                )
                self.assertEqual(
                    review["artifact"]["review_id"],
                    snapshot["stages"]["original_review"]["artifact_id"],
                )
                self.assert_downstream_pending(snapshot)

    def test_repairing_rejected_ir_only_invalidates_existing_review(self):
        self.save_original_review()
        # Populate the display cache with the rejection before editing.
        self.assertEqual(
            "rejected",
            self.client.get(self.url).json()["stages"]["original_review"]["status"],
        )
        response = self.operation([self.set_rate(24000)])
        self.assertEqual(200, response.status_code, response.text)
        with TestClient(create_app(self.settings, FakeOpenCode)) as restarted:
            for client in (self.client, restarted):
                with self.subTest(restarted=client is restarted):
                    snapshot = client.get(self.url).json()
                    self.assertIsNone(snapshot["integrity_error"])
                    self.assertEqual(
                        "invalidated", snapshot["stages"]["original_review"]["status"]
                    )
                    self.assert_downstream_pending(snapshot)
        self.save_original_review("plausible")
        snapshot = self.client.get(self.url).json()
        self.assertEqual("approved", snapshot["stages"]["original_review"]["status"])
        self.assert_downstream_pending(snapshot)

    def test_create_load_edit_versions_invalidation_and_history(self):
        # Complete API integration path: create -> host generation -> load -> edit.
        before = (self.state / "flowgraphs" / f"{self.ir}.json").read_bytes()
        self.save_original_review()
        for name in CURRENT_POINTERS:
            write_pointer(self.state / name, {"old": True})
        edited = self.operation(
            [
                {
                    "op": "set_parameter",
                    "block_id": "sink",
                    "parameter": "samp_rate",
                    "value": {
                        "kind": "literal",
                        "value_type": "integer",
                        "value": 96000,
                    },
                }
            ]
        )
        self.assertEqual(200, edited.status_code, edited.text)
        self.assertNotEqual(self.ir, edited.json()["active_ir"]["flowgraph_ir_id"])
        self.assertEqual(2, edited.json()["active_ir"]["epoch"])
        retained = {"dsp-experiment.json", "dsp-experiment-review.json", "dsp-analysis.json"}
        for name in CURRENT_POINTERS:
            self.assertEqual(name in retained, (self.state / name).exists())
        self.assertEqual(
            before, (self.state / "flowgraphs" / f"{self.ir}.json").read_bytes()
        )
        snapshot = self.client.get(self.url).json()
        self.assertEqual("invalidated", snapshot["stages"]["original_review"]["status"])
        self.assertIsNone(snapshot["delivery"])

    def test_layout_preserves_ir_and_approval_bytes(self):
        pointer = self.state / "reviewer-clearance.json"
        pointer.write_text("{}")
        ir_bytes = (self.state / "flowgraph-ir.json").read_bytes()
        response = self.client.put(
            self.url + "/layout",
            json={
                "ir_id": self.ir,
                "positions": {"envelope": {"x": 83, "y": 47}},
                "workspace": {"viewport": {"x": 0, "y": 0, "zoom": 0.9}},
            },
        )
        self.assertEqual(200, response.status_code)
        self.assertEqual(ir_bytes, (self.state / "flowgraph-ir.json").read_bytes())
        self.assertEqual("{}", pointer.read_text())
        self.assertEqual(
            83,
            self.client.get(self.url + "/layout", params={"ir_id": self.ir}).json()[
                "positions"
            ]["envelope"]["x"],
        )

    def test_stale_base_rejected_and_concurrent_updates_are_serialized(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            graph = self.app.state.tasks.graph
            requests = [
                GraphOperations(base_ir_id=self.ir, operations=[self.set_rate(v)])
                for v in (24000, 96000)
            ]
            futures = [pool.submit(graph.mutate, self.task, r) for r in requests]
            outcomes = []
            for f in futures:
                try:
                    f.result()
                    outcomes.append(200)
                except WebError as e:
                    outcomes.append(e.status)
        self.assertEqual([200, 409], sorted(outcomes))
        self.assertEqual(409, self.operation([self.set_rate(48000)]).status_code)

    def test_invalid_block_port_parameter_reference_and_types_are_atomic(self):
        invalid = [
            [{"op": "add_block", "block_id": "invented", "instance_id": "bad"}],
            [
                {
                    "op": "connect",
                    "src": {"block": "envelope", "port": "404"},
                    "dst": {"block": "sink", "port": "404"},
                }
            ],
            [
                {
                    "op": "set_parameter",
                    "block_id": "envelope",
                    "parameter": "invented",
                    "value": {"kind": "literal", "value_type": "integer", "value": 1},
                }
            ],
            [
                {
                    "op": "set_parameter",
                    "block_id": "sink",
                    "parameter": "samp_rate",
                    "value": {"kind": "variable_ref", "variable_id": "missing"},
                }
            ],
            [
                {
                    "op": "set_parameter",
                    "block_id": "sink",
                    "parameter": "samp_rate",
                    "value": {
                        "kind": "literal",
                        "value_type": "string",
                        "value": "bad",
                    },
                }
            ],
        ]
        for operations in invalid:
            response = self.operation(operations)
            self.assertEqual(422, response.status_code, response.text)
            self.assertIn("code", response.json())
            self.assertEqual(
                self.ir,
                self.client.get(self.url).json()["active_ir"]["flowgraph_ir_id"],
            )

    def test_variable_removal_cannot_leave_dangling_reference(self):
        self.assertEqual(
            422,
            self.operation(
                [{"op": "remove_variable", "variable_id": "audio_rate"}]
            ).status_code,
        )

    def test_add_connect_remove_disconnect_atomic_batch(self):
        response = self.operation(
            [
                {
                    "op": "add_block",
                    "instance_id": "extra",
                    "block_id": "blocks_complex_to_mag",
                },
                {
                    "op": "connect",
                    "src": {"block": "source", "port": "0"},
                    "dst": {"block": "extra", "port": "0"},
                },
            ]
        )
        self.assertEqual(200, response.status_code, response.text)
        self.ir = response.json()["active_ir"]["flowgraph_ir_id"]
        response = self.operation([{"op": "remove_block", "block_id": "extra"}])
        self.assertEqual(200, response.status_code, response.text)

    def test_noop_does_not_invalidate(self):
        write_pointer(self.state / "reviewer-clearance.json", {"old": True})
        response = self.operation(
            [
                {
                    "op": "set_parameter",
                    "block_id": "sink",
                    "parameter": "samp_rate",
                    "value": {"kind": "variable_ref", "variable_id": "audio_rate"},
                }
            ]
        )
        self.assertFalse(response.json()["invalidated"])
        self.assertTrue((self.state / "reviewer-clearance.json").exists())

    def test_noop_preserves_planner_lineage(self):
        parent = json.loads((self.state / "flowgraph-ir.json").read_text())
        review = source_review(parent)
        doc = flowgraph_document()
        doc["assumptions"] = ["Input IQ has a verified 48 kHz sample rate."]
        doc["lineage"] = {
            "parent_flowgraph_ir_id": self.ir,
            "source_review_id": review["artifact"]["review_id"],
            "addressed_findings": ["A catalog parameter was corrected"],
        }
        artifact = FlowgraphIrRecorder().record(
            doc,
            BLOCK_INDEX,
            {**ENVIRONMENT, "devices": []},
            parent_flowgraph=parent,
            source_review=review,
        )
        with task_state_lock(self.state):
            write_pointer(self.state / "flowgraph-ir.json", artifact)
            write_pointer(
                self.state / "flowgraphs" / f"{artifact['artifact']['ir_id']}.json",
                artifact,
            )
            advance_active_ir(
                self.state, artifact["artifact"]["ir_id"], changed=True, previous=None
            )
        self.ir = artifact["artifact"]["ir_id"]
        response = self.operation(
            [
                {
                    "op": "set_parameter",
                    "block_id": "sink",
                    "parameter": "samp_rate",
                    "value": {"kind": "variable_ref", "variable_id": "audio_rate"},
                }
            ]
        )
        self.assertFalse(response.json()["invalidated"])
        self.assertEqual(doc["lineage"], response.json()["ir"]["lineage"])

    def test_hardware_blocked_and_execution_cannot_bypass_review(self):
        index = copy.deepcopy(BLOCK_INDEX)
        index["blocks"][1]["id"] = "uhd_test"
        index["blocks"][1]["semantics"]["hardware_related"] = True
        self.settings.index.write_text(json.dumps(index))
        doc = flowgraph_document()
        doc["nodes"][1]["block_id"] = "uhd_test"
        doc["hardware_binding"]["required"] = True
        artifact = FlowgraphIrRecorder().record(
            doc, index, {**ENVIRONMENT, "devices": []}
        )
        write_pointer(self.state / "flowgraph-ir.json", artifact)
        advance_active_ir(
            self.state,
            artifact["artifact"]["ir_id"],
            changed=True,
            previous={"flowgraph_ir_id": self.ir, "epoch": 1},
        )
        state = self.client.get(self.url).json()
        self.assertEqual("blocked", state["status"])
        self.assertEqual("blocked", state["hardware"]["status"])
        self.assertEqual("blocked", state["stages"]["original_ir"]["status"])
        self.assertEqual("pending", state["stages"]["simulation"]["status"])
        response = self.client.post(
            self.url + "/execute",
            json={
                "action": "simulate",
                "base_ir_id": artifact["artifact"]["ir_id"],
                "experiment_id": "x",
                "review_id": "y",
            },
        )
        self.assertEqual(409, response.status_code)

    def test_revisable_hardware_configuration_rejects_design_without_blocking_simulation(
        self,
    ):
        from .test_iio import URI, Context, describe

        index = copy.deepcopy(BLOCK_INDEX)
        index["blocks"][0].update(
            id="iio_fmcomms2_source",
            semantics={"hardware_related": True},
            parameters=[
                {"id": "uri", "default": "local:", "dtype": "string", "has_default": True},
                {"id": "samplerate", "default": "3000000", "dtype": "int", "has_default": True},
                {"id": "frequency", "default": "430000000", "dtype": "int", "has_default": True},
                {"id": "type", "default": "fc32", "dtype": "enum", "has_default": True, "options": ["fc32"]},
                {"id": "rx1_en", "default": "True", "dtype": "bool", "has_default": True},
                {"id": "rx2_en", "default": "False", "dtype": "bool", "has_default": True},
            ],
        )
        device = {"device_id": "iio-test", **describe(Context(), URI)}
        device["rf_capabilities"]["rx"]["sampling_frequency_available"] = "[2083333 1 30720000]"
        device["rf_capabilities"]["rx"].pop("sample_rate_ranges", None)
        env = {**ENVIRONMENT, "devices": [device]}
        self.settings.index.write_text(json.dumps(index))
        self.settings.environment.write_text(json.dumps(env))

        doc = flowgraph_document()
        doc["hardware_binding"] = {"required": True, "devices": [{"device_id": "iio-test"}]}
        doc["nodes"][0] = {
            "id": "source",
            "block_id": "iio_fmcomms2_source",
            "description": "Out-of-range E316 rate",
            "parameters": {
                "uri": {"kind": "literal", "value_type": "string", "value": URI},
                "samplerate": {"kind": "literal", "value_type": "integer", "value": 40_000_000},
                "frequency": {"kind": "literal", "value_type": "integer", "value": 430_000_000},
            },
        }
        artifact = FlowgraphIrRecorder().record(doc, index, env)
        write_pointer(self.state / "flowgraph-ir.json", artifact)
        advance_active_ir(
            self.state,
            artifact["artifact"]["ir_id"],
            changed=True,
            previous={"flowgraph_ir_id": self.ir, "epoch": 1},
        )

        # While the Agent is running, overall status stays running and Simulation stays pending.
        self.app.state.tasks.bridge.statuses[self.task] = "running"
        running_state = self.client.get(self.url).json()
        self.assertEqual("running", running_state["status"])
        self.assertEqual("invalid", running_state["hardware"]["status"])
        self.assertEqual("rejected", running_state["stages"]["original_ir"]["status"])
        self.assertEqual("pending", running_state["stages"]["simulation"]["status"])

        # Once idle, overall status reflects rejected Design rather than blocked Simulation.
        self.app.state.tasks.bridge.statuses[self.task] = "idle"
        idle_state = self.client.get(self.url).json()
        self.assertEqual("rejected", idle_state["status"])
        self.assertEqual("invalid", idle_state["hardware"]["status"])
        self.assertEqual("rejected", idle_state["stages"]["original_ir"]["status"])
        self.assertEqual("pending", idle_state["stages"]["simulation"]["status"])

    def test_artifact_read_only_hash_and_path_guards(self):
        response = self.client.get(
            self.url + "/artifact", params={"path": "flowgraph-ir.json"}
        )
        import hashlib

        self.assertTrue(response.json()["read_only"])
        self.assertEqual(
            hashlib.sha256((self.state / "flowgraph-ir.json").read_bytes()).hexdigest(),
            response.json()["sha256"],
        )
        self.assertEqual(
            422,
            self.client.get(
                self.url + "/artifact", params={"path": "../secret.json"}
            ).status_code,
        )
        (self.state / "escape.json").symlink_to(self.settings.index)
        self.assertEqual(
            422,
            self.client.get(
                self.url + "/artifact", params={"path": "escape.json"}
            ).status_code,
        )
        self.assertEqual(
            405, self.client.put(self.url + "/artifact", json={}).status_code
        )

    def test_metadata_archive_does_not_delete_artifacts(self):
        self.client.patch("/api/projects/" + self.task, json={"archived": True})
        self.assertTrue(self.client.get("/api/projects").json()[0]["archived"])
        self.client.delete("/api/projects/" + self.task)
        self.assertTrue((self.state / "flowgraph-ir.json").exists())
        self.assertEqual([], self.client.get("/api/projects").json())

    def test_idle_agent_accepts_chat_while_web_experiment_is_running(self):
        tasks = self.app.state.tasks
        tasks.runtime_running.add(self.task)
        try:
            response = self.client.get(self.url).json()
            self.assertTrue(response["runtime_running"])
            self.assertFalse(response["flowgraph_running"])
            self.assertFalse(response["agent_running"])
            message = self.client.post(
                self.url + "/messages", json={"text": "Explain the sample rate"}
            )
            self.assertEqual(202, message.status_code, message.text)
            self.assertEqual(409, self.client.post(self.url + "/continue").status_code)
        finally:
            tasks.runtime_running.discard(self.task)

    def test_busy_message_does_not_change_trusted_task_spec(self):
        before = (self.state / "task-spec.json").read_bytes()
        self.app.state.tasks.bridge.statuses[self.task] = "running"
        response = self.client.post(
            self.url + "/messages", json={"text": "New requirement"}
        )
        self.assertEqual(409, response.status_code)
        self.assertEqual(before, (self.state / "task-spec.json").read_bytes())

    def test_stop_and_send_preserves_session_history_and_ir(self):
        project = self.app.state.tasks.project(self.task)
        before = (self.state / "task-spec.json").read_bytes()
        ir_before = (self.state / "flowgraph-ir.json").read_bytes()
        self.app.state.tasks.bridge.statuses[self.task] = "running"
        response = self.client.post(self.url + "/agent/stop")
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual(project["session_id"], response.json()["session_id"])
        snapshot = self.client.get(self.url).json()
        self.assertFalse(snapshot["agent_running"])
        self.assertEqual("stopped", snapshot["agent_status"])
        self.assertEqual(before, (self.state / "task-spec.json").read_bytes())
        self.assertEqual(ir_before, (self.state / "flowgraph-ir.json").read_bytes())
        response = self.client.post(
            self.url + "/messages", json={"text": "Continue with a 2 kHz tone"}
        )
        self.assertEqual(202, response.status_code, response.text)
        spec = TaskSpecStore().load(self.state)
        self.assertEqual(project["session_id"], spec["source_session_id"])
        self.assertEqual(
            ["Test DSP", "Continue with a 2 kHz tone"],
            [m["text"] for m in TaskSpecStore().conversation(self.state)["messages"]],
        )
        self.assertEqual(before, (self.state / "task-spec.json").read_bytes())
        self.assertEqual(ir_before, (self.state / "flowgraph-ir.json").read_bytes())

    def test_workspace_updates_merge_without_touching_ir(self):
        before = (self.state / "flowgraph-ir.json").read_bytes()
        for workspace in (
            {"tab": "Simulation", "selected": "src"},
            {"viewport": {"x": 10, "y": 20, "zoom": 1}},
        ):
            response = self.client.put(
                self.url + "/layout",
                json={"ir_id": self.ir, "positions": {}, "workspace": workspace},
            )
            self.assertEqual(200, response.status_code)
        workspace = self.client.get(
            self.url + "/layout", params={"ir_id": self.ir}
        ).json()["workspace"]
        self.assertEqual("Simulation", workspace["tab"])
        self.assertEqual(1, workspace["viewport"]["zoom"])
        self.assertEqual(before, (self.state / "flowgraph-ir.json").read_bytes())

    def test_origin_and_websocket_events(self):
        self.assertEqual(
            403,
            self.client.post(
                self.url + "/continue", headers={"origin": "https://untrusted.example"}
            ).status_code,
        )
        with self.client.websocket_connect(self.url + "/events") as socket:
            self.assertEqual("connected", socket.receive_json()["type"])
            self.app.state.events.publish(
                self.task, "simulation_result", report={"outcome": "passed"}
            )
            event = socket.receive_json()
            self.assertEqual("simulation_result", event["type"])

    def test_schema_and_semantic_validation_are_distinct(self):
        report = self.client.post(self.url + "/validate").json()
        self.assertEqual("passed", report["schema"])
        self.assertEqual("passed", report["semantic"])
        self.assertEqual(self.ir, report["active_ir"]["flowgraph_ir_id"])
        self.assertEqual(1, report["active_ir"]["epoch"])

    def test_validate_is_read_only_and_available_during_agent_turn(self):
        before = {p.name: p.read_bytes() for p in self.state.glob("*.json")}
        self.app.state.tasks.bridge.statuses[self.task] = "running"
        response = self.client.post(self.url + "/validate")
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual(
            before, {p.name: p.read_bytes() for p in self.state.glob("*.json")}
        )

    def test_review_and_pipeline_request_different_scopes(self):
        bridge = self.app.state.tasks.bridge
        review = self.client.post(self.url + "/review")
        self.assertEqual(202, review.status_code, review.text)
        self.assertEqual("original_review", review.json()["scope"])
        self.assertEqual((self.task, True), bridge.continuations[-1])
        response = self.client.post(self.url + "/continue")
        self.assertEqual(202, response.status_code, response.text)
        self.assertEqual((self.task, False), bridge.continuations[-1])

    def test_review_and_pipeline_reject_busy_agent_and_web_execution(self):
        tasks = self.app.state.tasks
        for source in ("agent", "runtime", "final"):
            tasks.bridge.statuses[self.task] = (
                "running" if source == "agent" else "idle"
            )
            if source in {"runtime", "final"}:
                tasks.runtime_running.add(self.task)
            if source == "final":
                tasks.final_running.add(self.task)
            before = len(tasks.bridge.continuations)
            for action in ("review", "continue"):
                response = self.client.post(self.url + "/" + action)
                self.assertEqual(409, response.status_code, response.text)
            self.assertEqual(before, len(tasks.bridge.continuations))

    def test_execution_changes_are_pushed_even_when_task_verdict_is_blocked(self):
        tasks = self.app.state.tasks
        tasks.bridge.errors[self.task] = {"message": "Existing blocked verdict"}
        tasks.signatures.clear()
        with patch.object(tasks.events, "publish") as publish:
            for running in (False, True, False):
                tasks.bridge.statuses[self.task] = "running" if running else "idle"
                self.client.portal.call(tasks.refresh, self.task)
        states = [
            call.kwargs["state"]
            for call in publish.call_args_list
            if call.args[1] == "state_updated"
        ]
        self.assertEqual([False, True, False], [s["agent_running"] for s in states])
        self.assertEqual(["blocked"] * 3, [s["status"] for s in states])

    def test_final_execution_does_not_relabel_the_dsp_simulation_stage(self):
        tasks = self.app.state.tasks
        before = tasks.snapshot(self.task)["stages"]["simulation"]["status"]
        tasks.runtime_running.add(self.task)
        tasks.final_running.add(self.task)
        final = tasks.snapshot(self.task)
        self.assertTrue(final["runtime_running"])
        self.assertEqual(before, final["stages"]["simulation"]["status"])
        tasks.final_running.clear()
        self.assertEqual(
            "running", tasks.snapshot(self.task)["stages"]["simulation"]["status"]
        )

    def test_vector_length_mismatch_rejected(self):
        index = copy.deepcopy(BLOCK_INDEX)
        index["blocks"][1]["outputs"][0]["vlen"] = 8
        self.settings.index.write_text(json.dumps(index))
        response = self.operation([self.set_rate(96000)])
        self.assertEqual(422, response.status_code)
        self.assertEqual("VECTOR_LENGTH_MISMATCH", response.json()["code"])

    def test_live_output_preserves_final_logs_and_split_utf8(self):
        events = []
        result = ExperimentRunner.command(
            [
                sys.executable,
                "-c",
                "import os,time; os.write(1,b'\\xe4'); time.sleep(.3); os.write(1,b'\\xbd\\xa0\\n'); os.write(2,b'diagnostic\\n')",
            ],
            self.root,
            5,
                        output_callback=lambda channel, text: events.append((channel, text)),
        )
        self.assertEqual(0, result["exit_code"])
        self.assertEqual("你\n", result["stdout"])
        for channel in ("stdout", "stderr"):
            self.assertEqual(
                result[channel],
                "".join(text for name, text in events if name == channel),
            )


class OpenCodeBridgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_title_event_and_review_delegation_refresh_the_workspace(self):
        from gnu_radio_web.repository import Repository
        with tempfile.TemporaryDirectory() as root:
            settings = Settings(Path(root))
            repository = Repository(settings.database)
            task = TaskSpecStore.task_id_for_session("ses-title")
            repository.register(task, "ses-title", "New conversation", auto_title=True)
            events = [
                {"type": "session.updated", "properties": {"info": {"id": "ses-title", "title": "Sample rate basics"}}},
                {"type": "message.part.updated", "properties": {"part": {"id": "delegation", "sessionID": "ses-title", "type": "tool", "tool": "task", "state": {"status": "running", "input": {"prompt": json.dumps({"stage": "experiment_review"})}}}}},
            ]

            def respond(request):
                if request.url.path == "/event":
                    return httpx.Response(200, text="".join("data: " + json.dumps(event) + "\n\n" for event in events))
                if request.url.path == "/session/ses-title":
                    return httpx.Response(200, json={"title": "New session - 2026-10-23T12:00:00.000Z"})
                return httpx.Response(200, json={} if request.url.path == "/session/status" else [])

            bridge = OpenCode(settings, Events(), repository)
            await bridge.client.aclose()
            bridge.client = httpx.AsyncClient(base_url="http://opencode.test", transport=httpx.MockTransport(respond))
            observed = asyncio.Event()

            async def refresh(_):
                if bridge.active_stages.get(task, {}).get("delegation") == "experiment_review":
                    observed.set()
                await asyncio.sleep(0)

            bridge.refresh = refresh
            monitor = asyncio.create_task(bridge.monitor())
            try:
                await asyncio.wait_for(observed.wait(), 2)
                self.assertEqual("Sample rate basics", repository.get(task)["title"])
            finally:
                monitor.cancel()
                await asyncio.gather(monitor, return_exceptions=True)
                await bridge.close()

    async def test_stop_aborts_only_this_session_tree_and_can_resume_the_root(self):
        active = {
            session: {"type": "busy"}
            for session in ("root", "child", "grandchild", "other")
        }
        parents = {"child": "root", "grandchild": "child", "other": None}
        aborted, prompts = [], []

        def respond(request):
            path = request.url.path
            if path == "/session/status":
                return httpx.Response(200, json=dict(active))
            session = path.split("/")[2]
            if path.endswith("/abort"):
                aborted.append(session)
                active.pop(session, None)
                return httpx.Response(200, json=True)
            if path.endswith("/prompt_async"):
                prompts.append(session)
                active[session] = {"type": "busy"}
                return httpx.Response(204)
            return httpx.Response(
                200, json={"id": session, "parentID": parents.get(session)}
            )

        with tempfile.TemporaryDirectory() as root:
            repository = SimpleNamespace(
                list=lambda: [{"task_id": "task-owned", "session_id": "root"}]
            )
            bridge = OpenCode(Settings(Path(root)), Events(), repository)
            await bridge.client.aclose()
            bridge.client = httpx.AsyncClient(
                base_url="http://opencode.test", transport=httpx.MockTransport(respond)
            )
            bridge.active_tools["task-owned"] = {"tool": "gnu-radio-dsp-experiment_run"}
            try:
                result = await bridge.stop("task-owned", "root")
                self.assertEqual({"stopped": True, "session_id": "root"}, result)
                self.assertEqual("root", aborted[0])
                self.assertEqual({"root", "child", "grandchild"}, set(aborted))
                self.assertEqual({"other"}, set(active))
                self.assertNotIn("task-owned", bridge.active_tools)
                self.assertFalse(await bridge.busy("task-owned", "root"))
                self.assertEqual("stopped", bridge.statuses["task-owned"])
                await bridge.continue_task("task-owned", "root")
                self.assertEqual(["root"], prompts)
                self.assertEqual("running", bridge.statuses["task-owned"])
            finally:
                await bridge.close()

    async def test_orphaned_subagent_keeps_messaging_busy(self):
        def respond(request):
            if request.url.path == "/session/status":
                return httpx.Response(200, json={"child": {"type": "retry"}})
            return httpx.Response(200, json={"id": "child", "parentID": "root"})

        repository = SimpleNamespace(
            list=lambda: [{"task_id": "task-owned", "session_id": "root"}]
        )
        bridge = OpenCode(Settings(Path("/tmp")), Events(), repository)
        await bridge.client.aclose()
        bridge.client = httpx.AsyncClient(
            base_url="http://opencode.test", transport=httpx.MockTransport(respond)
        )
        try:
            self.assertTrue(await bridge.busy("task-design", "root"))
            self.assertEqual("running", bridge.statuses["task-owned"])
            with self.assertRaises(WebError) as error:
                await bridge.continue_task("task-design", "root")
            self.assertEqual("AGENT_BUSY", error.exception.code)
        finally:
            await bridge.close()

    async def test_failed_stop_does_not_claim_idle_and_allows_retry(self):
        bridge = OpenCode(Settings(Path("/tmp")), Events(), None)
        await bridge.client.aclose()
        bridge.client = httpx.AsyncClient(
            base_url="http://opencode.test",
            transport=httpx.MockTransport(lambda request: httpx.Response(500)),
        )
        try:
            with self.assertRaises(WebError):
                await bridge.stop("task-owned", "root")
            self.assertEqual("running", bridge.statuses["task-owned"])
            self.assertNotIn("task-owned", bridge.stopping)
            self.assertNotIn("task-owned", bridge.stopped)
        finally:
            await bridge.close()

    async def test_initial_and_no_ir_prompt_follows_user_intent(self):
        await self.check_stage_prompt(record_ir=False)

    async def test_message_turn_does_not_request_workflow_continuation(self):
        await self.check_stage_prompt(record_ir=False, message_turn=True)

    async def test_recorded_ir_continue_prompt_preserves_design_and_review_order(self):
        await self.check_stage_prompt(record_ir=True)

    async def test_review_prompt_stops_after_original_review(self):
        await self.check_stage_prompt(record_ir=True, review_only=True)

    async def test_review_without_ir_never_starts_agent(self):
        await self.check_stage_prompt(record_ir=False, review_only=True)

    async def check_stage_prompt(self, record_ir, review_only=False, message_turn=False):
        calls = []

        def respond(request):
            calls.append(request)
            return httpx.Response(
                200, json={} if request.url.path == "/session/status" else None
            )

        with tempfile.TemporaryDirectory() as root:
            settings = Settings(Path(root))
            task = "task-0123456789abcdef"
            state = settings.runs / task
            if record_ir:
                artifact = FlowgraphIrRecorder().record(
                    flowgraph_document(), BLOCK_INDEX, ENVIRONMENT
                )
                write_pointer(state / "flowgraph-ir.json", artifact)
                advance_active_ir(
                    state, artifact["artifact"]["ir_id"], changed=True, previous=None
                )
            bridge = OpenCode(settings, Events(), None)
            await bridge.client.aclose()
            bridge.client = httpx.AsyncClient(
                base_url="http://opencode.test", transport=httpx.MockTransport(respond)
            )
            try:
                if review_only and not record_ir:
                    with self.assertRaises(WebError) as error:
                        await bridge.continue_task(task, "ses-test", review_only=True)
                    self.assertEqual("IR_MISSING", error.exception.code)
                    self.assertEqual(["/session/status"], [r.url.path for r in calls])
                    return
                await bridge.continue_task(task, "ses-test", review_only=review_only, message_turn=message_turn)
                self.assertEqual(
                    ["/session/status", "/session/ses-test/prompt_async"],
                    [r.url.path for r in calls],
                )
                payload = json.loads(calls[-1].content)
                self.assertTrue(payload["parts"][0]["synthetic"])
                text = payload["parts"][0]["text"]
                if not review_only:
                    self.assertEqual(not message_turn, "explicitly requested continuing" in text)
                if record_ir:
                    self.assertIn(artifact["artifact"]["ir_id"], text)
                    self.assertIn("do not regenerate", text)
                    self.assertIn("Missing downstream artifacts are expected", text)
                    if review_only:
                        self.assertIn("original flowgraph only", text)
                        self.assertIn("Stop after the original review", text)
                        self.assertIn("Do not delegate to simulation-analyst", text)
                    else:
                        self.assertIn("Respond to the latest user request", text)
                        self.assertIn("do not start or continue a design workflow unless requested", text)
                else:
                    self.assertIn("Handle the current conversation", text)
                    self.assertIn("ordinary conversation", text)
                    self.assertNotIn("Deliver formal persisted artifacts, not just prose", text)
                    self.assertIn("No active IR has been recorded", text)
                    self.assertIn("Diagnostic delegation", text)
                    self.assertNotIn("Continue the existing", text)
            finally:
                await bridge.close()

    async def test_message_prompt_and_plugin_context_do_not_wait_for_a_design_writer(self):
        with tempfile.TemporaryDirectory() as root:
            settings = Settings(Path(root))
            task = "task-0123456789abcdef"
            state = settings.runs / task
            bridge = OpenCode(settings, Events(), None)
            bridge.request = AsyncMock(return_value={})
            try:
                with task_state_lock(state):
                    await asyncio.wait_for(
                        bridge.continue_task(task, "ses-test", message_turn=True),
                        timeout=3,
                    )
                    prompt = bridge.request.await_args.kwargs["json"]["parts"][0]["text"]
                    self.assertIn("temporarily locked", prompt)
                    plugin = await asyncio.to_thread(
                        subprocess.run,
                        [sys.executable, "-m", "gnu_radio_review.planner_stage", "--state-dir", str(state)],
                        check=True,
                        capture_output=True,
                        text=True,
                        timeout=3,
                    )
                    self.assertIn("temporarily locked", json.loads(plugin.stdout)["instruction"])
            finally:
                await bridge.close()

    async def test_runtime_busy_after_web_restart_rejects_duplicate_prompt(self):
        calls = []

        def respond(request):
            calls.append(request.url.path)
            return httpx.Response(200, json={"ses-existing": {"type": "busy"}})

        bridge = OpenCode(Settings(Path("/tmp")), Events(), None)
        await bridge.client.aclose()
        bridge.client = httpx.AsyncClient(
            base_url="http://opencode.test", transport=httpx.MockTransport(respond)
        )
        try:
            with self.assertRaises(WebError) as error:
                await bridge.continue_task("task-existing", "ses-existing")
            self.assertEqual("AGENT_BUSY", error.exception.code)
            self.assertEqual(["/session/status"], calls)
            self.assertEqual("running", bridge.statuses["task-existing"])
        finally:
            await bridge.close()


if __name__ == "__main__":
    unittest.main()
