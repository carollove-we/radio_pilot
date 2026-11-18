import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from gnu_radio_flowgraph_ir.current import CURRENT_POINTERS, task_binding
from gnu_radio_review.designs import DesignStore, RequirementSourceError, main as design_main
from gnu_radio_review.reader import conversation_evidence, load_reader, main as read_main
from gnu_radio_review.reads import load_item
from gnu_radio_review.task_spec import TaskSpecStore


class RequirementSourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = TaskSpecStore()
        self.session = "source-catalog"
        self.root = Path(self.tmp.name) / self.store.task_id_for_session(self.session)
        self.messages = [{"message_id": "msg-goal", "text": "Convert WAV to IQ and back."}]
        self.answer = {
            "message_id": "msg-question", "call_id": "call-q",
            "questions": [{"question": "Bandwidth?"}, {"question": "Metadata file?"}],
            "answers": [["20 kHz"], ["S03.json"]],
        }
        self.store.record(self.root, self.session, self.messages, [self.answer], capture_only=True)
        self.designs = DesignStore(self.root)
        self.goal = {"id": "goal", "text": "Convert WAV to IQ and back.", "sources": [
            {"source_kind": "user_message", "source_ref": "msg-goal"},
        ]}

    def create(self):
        design = self.designs.create("Converter", [self.goal], summary="Offline converter.")
        return self.designs.state(design["design_id"]), design["task_spec"]

    @staticmethod
    def cli(action, state, document):
        out, err = io.StringIO(), io.StringIO()
        with patch("sys.stdin", io.StringIO(json.dumps(document))), redirect_stdout(out), redirect_stderr(err):
            code = design_main([action, "--state-dir", str(state)])
        return code, json.loads(err.getvalue() if code else out.getvalue())

    def test_task_reader_returns_copyable_sources_before_and_after_design_creation(self):
        output = io.StringIO()
        with redirect_stdout(output):
            code = read_main(["--state-dir", str(self.root), "--scope", "task",
                              "--session-id", self.session, "--agent", "gnu-radio-block-planner"])
        self.assertEqual(0, code)
        chat = json.loads(output.getvalue())
        expected = [self.goal["sources"][0], *[
            {"source_kind": "clarification_answer", "source_ref": f"msg-question:call-q:{i}"}
            for i in range(2)
        ]]
        self.assertEqual(expected, chat["available_requirement_sources"])
        self.assertIsNone(chat["task_spec"])
        state, _ = self.create()
        reader = load_reader(state, "task", Path("unused-index"), Path("unused-environment"))
        self.assertEqual(expected, reader.content["available_requirement_sources"])
        full = load_item(state, reader.content["full_conversation_ref"]["artifact_id"])
        self.assertEqual(expected, full["available_requirement_sources"])

    def test_cli_create_reports_unknown_reference_without_leaving_a_partial_design(self):
        for kind, ref in [
            ("clarification_answer", "msg-question:call-q"),
            ("clarification_answer", "msg-question"),
            ("clarification_answer", "call-q"),
            ("user_message", "msg-question"),
            ("clarification_answer", "msg-question:call-q:2"),
        ]:
            with self.subTest(kind=kind, ref=ref):
                source = {"source_kind": kind, "source_ref": ref}
                code, error = self.cli("create", self.root, {
                    "title": "Converter", "summary": "Offline converter.",
                    "expected_active_design_id": None,
                    "requirements": [self.goal, {"id": "metadata", "text": "Write metadata.", "sources": [source]}],
                })
                self.assertEqual(2, code)
                self.assertEqual("UNKNOWN_REQUIREMENT_SOURCE", error["code"])
                self.assertEqual("metadata", error["requirement_id"])
                self.assertEqual(source, error["source"])
                self.assertEqual({"tool": "gnu-radio-context_read", "args": {
                    "task_id": self.root.name, "scope": "task",
                }}, error["recover_with"])
                self.assertEqual([], self.designs.catalog()["designs"])
                self.assertEqual([self.root], list(self.root.parent.iterdir()))

    def test_failed_replacement_preserves_epoch_requirements_and_approvals(self):
        state, spec = self.create()
        for filename in CURRENT_POINTERS:
            (state / filename).write_text("approval must survive failed validation")
        before = {p.name: p.read_bytes() for p in state.iterdir() if p.is_file()}
        code, error = self.cli("requirements", state, {
            "expected_task_spec_id": spec["task_spec_id"], "expected_epoch": 1,
            "summary": "Add the metadata output.", "requirements": [self.goal, {
                "id": "metadata", "text": "Write S03.json.", "sources": [
                    {"source_kind": "clarification_answer", "source_ref": "msg-question:call-q"},
                ],
            }],
        })
        self.assertEqual(2, code)
        self.assertEqual(state.name, error["recover_with"]["args"]["task_id"])
        self.assertEqual(1, task_binding(state)["epoch"])
        self.assertEqual(before, {p.name: p.read_bytes() for p in state.iterdir() if p.is_file()})
        # Create while another design is selected must recover through that
        # selected design, never through an unpublished, temporary task ID.
        code, error = self.cli("create", state, {
            "title": "Second", "summary": "Second converter.",
            "expected_active_design_id": state.name,
            "requirements": [{**self.goal, "sources": [
                {"source_kind": "user_message", "source_ref": "foreign-message"},
            ]}],
        })
        self.assertEqual(2, code)
        self.assertEqual(state.name, error["recover_with"]["args"]["task_id"])
        self.assertEqual(state.name, self.designs.catalog()["active_design_id"])

    def test_copying_the_indexed_reference_uses_the_correct_answer_and_keeps_epoch_checks(self):
        state, spec = self.create()
        catalog = conversation_evidence(state)["available_requirement_sources"]
        requirements = [self.goal, {"id": "metadata", "text": "Write S03.json.", "sources": [catalog[2]]}]
        code, updated = self.cli("requirements", state, {
            "expected_task_spec_id": spec["task_spec_id"], "expected_epoch": 1,
            "summary": "Converter with metadata.", "requirements": requirements,
        })
        self.assertEqual(0, code, updated)
        originals = self.store.requirement_sources(state, updated)
        self.assertEqual(["S03.json"], originals[1]["original"]["answers"])
        self.assertEqual("Metadata file?", originals[1]["original"]["question"]["question"])
        self.assertEqual(2, task_binding(state)["epoch"])
        with self.assertRaisesRegex(ValueError, "stale expected_epoch"):
            self.designs.requirements(state.name, updated["task_spec_id"], requirements,
                                      summary=updated["summary"], expected_epoch=1)
        with self.assertRaises(RequirementSourceError):
            self.designs.create("Foreign", [{**self.goal, "sources": [
                {"source_kind": "user_message", "source_ref": "foreign-message"},
            ]}], state.name, summary="A different conversation's source.")

    def test_full_conversation_retains_older_canonical_sources_without_expanding_the_recent_window(self):
        conversation = self.store.conversation(self.root)
        extra_messages = [{"message_id": f"msg-{i}", "text": f"Request {i}"} for i in range(25)]
        extra_answers = [{**self.answer, "message_id": f"question-{i}", "call_id": f"call-{i}"} for i in range(12)]
        order = [*conversation["event_order"],
                 *[{"kind": "user_message", "message_id": m["message_id"]} for m in extra_messages],
                 *[{"kind": "question_answer", "message_id": a["message_id"], "call_id": a["call_id"]} for a in extra_answers]]
        self.store.record(self.root, self.session, [*self.messages, *extra_messages],
                          [self.answer, *extra_answers], order, capture_only=True)
        before = (self.root / "conversation.json").read_bytes()
        evidence = conversation_evidence(self.root)
        self.assertEqual(20, len(evidence["conversation"]["messages"]))
        self.assertEqual(10, len(evidence["conversation"]["clarifications"]))
        old_source = {"source_kind": "clarification_answer", "source_ref": "msg-question:call-q:1"}
        self.assertNotIn(old_source, evidence["available_requirement_sources"])
        full = load_item(self.root, evidence["full_conversation_ref"]["artifact_id"])
        self.assertIn(old_source, full["available_requirement_sources"])
        self.assertEqual(before, (self.root / "conversation.json").read_bytes())
