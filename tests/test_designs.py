import tempfile
import unittest
from pathlib import Path

from gnu_radio_review.designs import DesignStore
from gnu_radio_review.task_spec import TaskSpecStore
from gnu_radio_artifacts import read_object
from gnu_radio_artifacts.attempts import execution_lease
from gnu_radio_flowgraph_ir.current import write_pointer


def requirement(key, reference, text):
    return {"id": key, "text": text, "sources": [{"source_kind": "user_message", "source_ref": reference}]}


def historical_designs(store):
    current_id = store.design_id()
    current = read_object(store.state(current_id) / "design.json")
    past = {**current, "design_id": "task-ffffffffffffffff", "title": "Previous design"}
    previous = store.runs / past["design_id"]
    previous.mkdir()
    write_pointer(previous / "design.json", past)
    write_pointer(store.conversation / "designs.json", {
        "conversation_id": store.conversation.name,
        "active_design_id": current_id,
        "designs": [past, current],
    })
    (store.conversation / "design-binding.json").unlink()
    return previous


class DesignTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = TaskSpecStore()
        self.session = "design-conversation"
        self.root = Path(self.tmp.name) / self.store.task_id_for_session(self.session)
        self.messages = [
            {"message_id": "hello", "text": "hello"},
            {"message_id": "am", "text": "Design AM at 48000 Hz. Why this rate?"},
            {"message_id": "correction", "text": "Use 96000 Hz. Explain the filter."},
            {"message_id": "fm", "text": "Separately design an FM receiver."},
        ]
        self.store.record(self.root, self.session, self.messages, capture_only=True)
        self.designs = DesignStore(self.root)

    def create(self):
        return self.designs.create("AM", [requirement("goal", "am", "Design AM"),
                                          requirement("sample_rate", "am", "48000 Hz")], summary="AM receiver at the selected sample rate.")

    def test_chat_capture_creates_no_requirements(self):
        self.assertFalse((self.root / "task-spec.json").exists())
        self.assertIsNone(self.designs.design_id())
        self.assertEqual(4, len(self.store.conversation(self.root)["messages"]))

    def test_latest_effective_snapshot_excludes_questions_and_retired_values(self):
        first = self.create()
        state = self.designs.state(first["design_id"])
        previous = first["task_spec"]["task_spec_id"]
        updated = self.designs.requirements(first["design_id"], previous,
                    [requirement("goal", "am", "Design AM"),
                     requirement("sample_rate", "correction", "96000 Hz")], summary="AM receiver at the selected sample rate.", expected_epoch=1)
        text = self.store.request_text(self.store.load(state))
        self.assertIn("96000 Hz", text)
        for retired in ("hello", "48000", "Why", "Explain", "FM"):
            self.assertNotIn(retired, text)
        self.assertNotEqual(previous, updated["task_spec_id"])
        self.assertFalse((state / "task-specs").exists())
        with self.assertRaisesRegex(ValueError, "stale"):
            self.designs.requirements(first["design_id"], previous, updated["requirements"], summary=updated["summary"], expected_epoch=1)
        self.assertEqual(self.messages[0]["text"], self.store.conversation(state)["messages"][0]["text"])

    def test_second_design_is_rejected_without_changing_the_first(self):
        first = self.create()
        state = self.designs.state(first["design_id"])
        before = set(self.root.parent.iterdir())
        with self.assertRaisesRegex(ValueError, "already has a design"):
            self.designs.create(
                "FM", [requirement("goal", "fm", "design an FM receiver")],
                summary="Independent FM receiver",
            )
        self.assertEqual(first["task_spec"], self.store.load(state))
        self.assertEqual(before, set(self.root.parent.iterdir()))

    def test_historical_catalog_resolves_only_its_last_selected_design(self):
        first = self.create()
        previous = historical_designs(self.designs)
        self.assertEqual(first["design_id"], self.designs.design_id())
        with self.assertRaisesRegex(ValueError, "current conversation workflow"):
            self.designs.state(previous.name)
        self.assertTrue((previous / "design.json").is_file())

    def test_sources_are_checked_and_failed_create_leaves_no_design(self):
        for claim in (requirement("goal", "missing", "Design FM"), {"id": "goal", "text": "missing sources", "sources": []}):
            with self.assertRaises(ValueError):
                self.designs.create("forged", [claim], summary="Untrusted sources")
        self.assertIsNone(self.designs.design_id())
        self.assertEqual([self.root], list(self.root.parent.iterdir()))

    def test_running_design_cannot_be_replaced(self):
        first = self.create()
        state = self.designs.state(first["design_id"])
        with execution_lease(state):
            with self.assertRaises(BlockingIOError):
                self.designs.requirements(first["design_id"], first["task_spec"]["task_spec_id"],
                                         [requirement("goal", "fm", "design an FM receiver")], summary="Replacement", expected_epoch=1)
        self.assertEqual(first["task_spec"], self.store.load(state))

    def test_running_design_rejects_ir_and_experiment_cli_and_web_writes(self):
        import contextlib
        import io
        from types import SimpleNamespace
        from gnu_radio_flowgraph_ir.cli import main as emit
        from gnu_radio_dsp_experiment.cli import main as submit
        from gnu_radio_web.graph import GraphService
        from gnu_radio_web.errors import WebError

        first = self.create()
        state = self.designs.state(first["design_id"])
        graph = GraphService(SimpleNamespace(state=lambda _: state), None)
        with execution_lease(state), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(WebError) as busy:
                graph.mutate(state.name, SimpleNamespace(expected_epoch=1))
            self.assertEqual(409, busy.exception.status)
            self.assertEqual("TASK_BUSY", busy.exception.code)
            self.assertEqual(2, emit(["--state-dir", str(state), "--document", "{}", "--expected-epoch", "1"]))
            self.assertEqual(2, submit(["submit", "--state-dir", str(state), "--task-id", state.name,
                                       "--document", "{}", "--expected-epoch", "1"]))
        self.assertFalse((state / "flowgraph-ir.json").exists())
        self.assertFalse((state / "dsp-experiment.json").exists())

    def test_model_synthesizes_handoff_instead_of_copying_transcript(self):
        text = "Build an amplitude modulation receiver using a 48 kHz processing rate."
        self.assertNotIn(text, self.messages[1]["text"])
        design = self.designs.create("AM", [requirement("goal", "am", text)], summary="An offline AM design.")
        spec = self.store.load(self.designs.state(design["design_id"]))
        self.assertEqual(text, spec["requirements"][0]["text"])
        self.assertNotIn("messages", spec)
        self.assertNotIn("Why", self.store.request_text(spec))
        originals = self.store.requirement_sources(self.designs.state(design["design_id"]), spec)
        self.assertEqual(self.messages[1]["text"], originals[0]["original"]["text"])

    def test_aba_rejects_first_epoch_and_only_keeps_latest_snapshot(self):
        from gnu_radio_flowgraph_ir.current import task_binding
        first = self.create()
        state = self.designs.state(first["design_id"])
        a = first["task_spec"]
        b = self.designs.requirements(state.name, a["task_spec_id"],
            [requirement("goal", "am", "Design AM"), requirement("sample_rate", "correction", "96000 Hz")],
            summary=a["summary"], expected_epoch=1)
        restored = self.designs.requirements(state.name, b["task_spec_id"], a["requirements"],
            summary=a["summary"], expected_epoch=2)
        self.assertEqual(3, task_binding(state)["epoch"])
        self.assertEqual(a["requirements"], restored["requirements"])
        self.assertNotEqual(a["task_spec_id"], restored["task_spec_id"])
        # Even supplying the CURRENT content ID cannot rescue an old epoch.
        with self.assertRaisesRegex(ValueError, "stale expected_epoch"):
            self.designs.requirements(state.name, restored["task_spec_id"], b["requirements"],
                summary=a["summary"], expected_epoch=1)
        unchanged = self.designs.requirements(state.name, restored["task_spec_id"], restored["requirements"],
            summary=restored["summary"], expected_epoch=3)
        self.assertEqual(restored, unchanged)
        self.assertEqual(3, task_binding(state)["epoch"])
        session = "another-conversation"
        root = self.root.parent / self.store.task_id_for_session(session)
        self.store.record(root, session, self.messages, capture_only=True)
        another = DesignStore(root)
        other = another.create("FM", [requirement("goal", "fm", "FM receiver")], summary="FM")
        self.assertEqual(1, task_binding(another.state(other["design_id"]))["epoch"])
        self.assertEqual(3, task_binding(state)["epoch"])
        self.assertFalse((state / "task-specs").exists())
