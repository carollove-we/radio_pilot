from __future__ import annotations

import copy
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from gnu_radio_flowgraph_ir import FlowgraphIrRecorder
from gnu_radio_flowgraph_ir.current import CURRENT_POINTERS, write_pointer
from gnu_radio_review import (
    DspReviewRecorder,
    ReviewArtifactStore,
    ReviewContextBuilder,
    ReviewerClearanceRecorder,
    ReviewerClearanceResolver,
)
from gnu_radio_review.hardware import hardware_review_issues
from gnu_radio_review.task_spec import TaskSpecStore

from .test_flowgraph_ir import BLOCK_INDEX, ENVIRONMENT, flowgraph_document


def review_document(flowgraph_ir_id: str) -> dict:
    return {
        "schema_version": "dsp-review/v1",
        "flowgraph_ir_id": flowgraph_ir_id,
        "provenance": {
            "block_snapshot_id": "blocks-real",
            "environment_snapshot_id": "environment-real",
        },
        "verdict": "revise",
        "summary": "The topology needs independent DSP review.",
        "confirmed_facts": [{"claim": "All block IDs exist", "evidence": ["blocks-real"]}],
        "contradictions": [],
        "risks": [{"code": "RATE_ASSUMED", "claim": "Input rate is assumed"}],
        "alternatives": [],
        "questions": [],
        "review_scope": {
            "status": "advisory_unvalidated",
            "statement": "No compilation or simulation has run.",
        },
    }


def hardware_flowgraph(bindings: list[dict], devices: list[dict]):
    index = copy.deepcopy(BLOCK_INDEX)
    index["blocks"].append({
        "id": "uhd_usrp_source",
        "parameters": [
            {"id": key, "dtype": dtype, "has_default": True, "default": default, "options": []}
            for key, dtype, default in (
                ("dev_addr", "string", "serial=TEST-RADIO"),
                ("dev_args", "string", ""),
                ("stream_chans", "raw", "[]"),
                ("nchan", "int", 1),
                ("samp_rate", "real", 48000),
                ("center_freq0", "real", 100e6),
            )
        ],
        "inputs": [],
        "outputs": [{"id": "0", "domain": "stream", "dtype": "complex"}],
        "semantics": {"hardware_related": True},
    })
    environment = copy.deepcopy(ENVIRONMENT)
    environment["devices"] = [{"serial": "TEST-RADIO", **d} for d in devices]
    original = flowgraph_document()
    original["nodes"][0].update({"block_id": "uhd_usrp_source", "parameters": {}})
    original["hardware_binding"] = {"required": True, "devices": bindings}
    return FlowgraphIrRecorder().record(original, index, environment), index, environment


class ReviewContextBuilderTests(unittest.TestCase):
    def setUp(self):
        self.flowgraph = FlowgraphIrRecorder(
            clock=lambda: datetime(2026, 9, 21, tzinfo=timezone.utc)
        ).record(flowgraph_document(), BLOCK_INDEX, ENVIRONMENT)

    def test_builds_minimal_context_with_selected_block_records(self):
        context = ReviewContextBuilder().build(self.flowgraph, BLOCK_INDEX, ENVIRONMENT)

        self.assertEqual("dsp-review-context/v1", context["schema_version"])
        self.assertEqual(self.flowgraph["artifact"]["ir_id"], context["flowgraph_ir_id"])
        self.assertTrue(context["review_state_id"].startswith("review-state-"))
        self.assertEqual(
            ["blocks_file_source", "blocks_complex_to_mag", "blocks_wavfile_sink"],
            [block["id"] for block in context["selected_block_descriptions"]],
        )
        self.assertNotIn("planner_reasoning", context)

    def test_rejects_flowgraph_modified_after_recording(self):
        modified = copy.deepcopy(self.flowgraph)
        modified["intent"] = "a different task"

        with self.assertRaisesRegex(ValueError, "does not match flowgraph content"):
            ReviewContextBuilder().build(modified, BLOCK_INDEX, ENVIRONMENT)

    def test_rejects_stale_environment_snapshot(self):
        environment = {**ENVIRONMENT, "snapshot_id": "environment-new"}

        with self.assertRaisesRegex(ValueError, "environment_snapshot_id"):
            ReviewContextBuilder().build(self.flowgraph, BLOCK_INDEX, environment)


class DspReviewRecorderTests(unittest.TestCase):
    def setUp(self):
        self.flowgraph = FlowgraphIrRecorder().record(
            flowgraph_document(), BLOCK_INDEX, ENVIRONMENT
        )
        self.recorder = DspReviewRecorder(
            clock=lambda: datetime(2026, 9, 21, tzinfo=timezone.utc)
        )

    def test_fresh_context_identifies_unbound_hardware_and_prevents_plausible(self):
        ir, index, environment = hardware_flowgraph([], [])
        issues = ReviewContextBuilder().build(ir, index, environment)["hardware_review_issues"]
        self.assertIn("HARDWARE_UNBOUND", {item["code"] for item in issues})
        report = review_document(ir["artifact"]["ir_id"])
        report["verdict"] = "plausible"
        with self.assertRaisesRegex(ValueError, "HARDWARE_UNBOUND"):
            self.recorder.record(report, ir, index, environment)
        report["verdict"] = "blocked"
        self.assertEqual("blocked", self.recorder.record(report, ir, index, environment)["verdict"])

        requirement_only = flowgraph_document()
        requirement_only["hardware_binding"]["required"] = True
        ir = FlowgraphIrRecorder().record(requirement_only, BLOCK_INDEX, ENVIRONMENT)
        report = review_document(ir["artifact"]["ir_id"])
        report["verdict"] = "plausible"
        with self.assertRaisesRegex(ValueError, "HARDWARE_UNBOUND"):
            self.recorder.record(report, ir, BLOCK_INDEX, ENVIRONMENT)

    def test_fabricated_or_incompatible_device_cannot_clear_hardware_ir(self):
        observed = [{"device_id": "device-uhd-test", "kind": "sdr", "driver": "uhd"}]
        for binding, expected_code in (
            ({"device_id": "device-invented"}, "DEVICE_NOT_IN_LATEST_SCAN"),
            ({"device_id": "device-uhd-test", "driver": "soapy"},
             "DEVICE_CLAIM_DIFFERS_FROM_SCAN"),
        ):
            with self.subTest(binding=binding):
                ir, index, environment = hardware_flowgraph([binding], observed)
                report = review_document(ir["artifact"]["ir_id"])
                report["verdict"] = "plausible"
                with self.assertRaisesRegex(ValueError, expected_code):
                    self.recorder.record(report, ir, index, environment)

        ir, index, environment = hardware_flowgraph(
            [{"device_id": "device-uhd-test"}],
            [{"device_id": "device-uhd-test", "kind": "sdr", "driver": "soapy"}],
        )
        report = review_document(ir["artifact"]["ir_id"])
        report["verdict"] = "plausible"
        with self.assertRaisesRegex(ValueError, "NO_MATCHING_SCANNED_DEVICE_FOR_BLOCK"):
            self.recorder.record(report, ir, index, environment)

    def test_observed_compatible_device_can_clear_hardware_ir(self):
        ir, index, environment = hardware_flowgraph(
            [{"device_id": "device-uhd-test"}],
            [{"device_id": "device-uhd-test", "kind": "sdr", "driver": "uhd",
              "direction_status": "verified", "capabilities": ["rx", "tx"]}],
        )
        self.assertEqual([], ReviewContextBuilder().build(
            ir, index, environment)["hardware_review_issues"])
        report = review_document(ir["artifact"]["ir_id"])
        report["verdict"] = "plausible"
        review = self.recorder.record(report, ir, index, environment)
        clearance = ReviewerClearanceRecorder().record(ir, review, index, environment)
        self.assertEqual("reviewer_cleared_for_simulation", clearance["clearance"]["status"])

    def test_frozen_review_rejects_wrong_selector_even_if_preflight_adapter_is_limited(self):
        ir, index, environment = hardware_flowgraph(
            [{"device_id": "device-uhd-test"}],
            [{"device_id": "device-uhd-test", "kind": "sdr", "driver": "uhd",
              "direction_status": "verified", "capabilities": ["rx"]}],
        )
        self.assertEqual([], hardware_review_issues(ir, index, environment))
        self.assertTrue(ReviewContextBuilder().build(
            ir, index, environment)["hardware_preflight"]["configuration_errors"])

        draft = {k: copy.deepcopy(v) for k, v in ir.items() if k != "artifact"}
        draft["nodes"][0]["parameters"]["dev_addr"] = {
            "kind": "literal", "value_type": "string", "value": "serial=WRONG-RADIO"
        }
        changed = FlowgraphIrRecorder().record(draft, index, environment)
        report = review_document(changed["artifact"]["ir_id"])
        report["verdict"] = "plausible"
        with self.assertRaisesRegex(ValueError, "HARDWARE_CONFIGURATION_INVALID"):
            self.recorder.record(report, changed, index, environment)

    def test_review_blocks_unsupported_or_unverified_stream_direction(self):
        device = {"device_id": "device-uhd-test", "kind": "sdr", "driver": "uhd",
                  "direction_status": "verified", "capabilities": ["rx"]}
        ir, index, environment = hardware_flowgraph(
            [{"device_id": "device-uhd-test"}], [device],
        )
        self.assertEqual([], hardware_review_issues(ir, index, environment))
        index["blocks"].append({**index["blocks"][-1], "id": "uhd_usrp_sink"})
        ir["nodes"][0]["block_id"] = "uhd_usrp_sink"
        self.assertIn("DEVICE_STREAM_DIRECTION_UNSUPPORTED", {
            issue["code"] for issue in hardware_review_issues(ir, index, environment)
        })
        environment["devices"][0]["direction_status"] = "unknown"
        self.assertIn("DEVICE_STREAM_DIRECTION_UNVERIFIED", {
            issue["code"] for issue in hardware_review_issues(ir, index, environment)
        })

    def test_old_plausible_clearance_cannot_resolve_unbound_hardware(self):
        ir, index, environment = hardware_flowgraph([], [])
        context = ReviewContextBuilder().build(ir, index, environment)
        review = review_document(ir["artifact"]["ir_id"])
        review["verdict"] = "plausible"
        review["review_state_id"] = context["review_state_id"]
        review["artifact"] = {
            "review_id": ReviewerClearanceRecorder._review_id(review),
            "status": "advisory_unvalidated",
        }
        clearance = {
            "schema_version": "reviewer-clearance/v1",
            "flowgraph_ir_id": ir["artifact"]["ir_id"],
            "review_id": review["artifact"]["review_id"],
            "review_state_id": context["review_state_id"],
            "provenance": copy.deepcopy(ir["provenance"]),
            "clearance": {
                "status": "reviewer_cleared_for_simulation",
                "statement": "Historical clearance before the strict hardware gate.",
            },
            "artifact": {
                "recorded_at": "2026-09-21T00:00:00Z",
                "status": "reviewer_cleared_for_simulation",
                "checked": [], "not_checked": [],
            },
        }
        clearance["artifact"]["clearance_id"] = ReviewerClearanceRecorder.content_id(
            clearance
        )
        with self.assertRaisesRegex(ValueError, "resolved hardware binding"):
            ReviewerClearanceResolver().resolve(clearance, ir, review, index, environment)

    def test_records_advisory_report_without_modifying_flowgraph(self):
        original = copy.deepcopy(self.flowgraph)
        review = self.recorder.record(
            review_document(self.flowgraph["artifact"]["ir_id"]),
            self.flowgraph,
            BLOCK_INDEX,
            ENVIRONMENT,
        )

        self.assertEqual(original, self.flowgraph)
        self.assertEqual("advisory_unvalidated", review["artifact"]["status"])
        self.assertTrue(review["review_state_id"].startswith("review-state-"))
        self.assertIn("dsp_correctness", review["artifact"]["not_checked"])
        self.assertTrue(review["artifact"]["review_id"].startswith("dsp-review-"))

    def test_rejects_mismatched_flowgraph_identity(self):
        report = review_document("flowgraph-ir-0000000000000000")

        with self.assertRaisesRegex(ValueError, "flowgraph_ir_id"):
            self.recorder.record(report, self.flowgraph, BLOCK_INDEX, ENVIRONMENT)

    def test_rejects_validation_claim_and_confidence(self):
        report = review_document(self.flowgraph["artifact"]["ir_id"])
        report["verdict"] = "validated"
        with self.assertRaisesRegex(ValueError, "verdict"):
            self.recorder.record(report, self.flowgraph, BLOCK_INDEX, ENVIRONMENT)

        report = review_document(self.flowgraph["artifact"]["ir_id"])
        report["confidence"] = 0.98
        with self.assertRaisesRegex(ValueError, "confidence"):
            self.recorder.record(report, self.flowgraph, BLOCK_INDEX, ENVIRONMENT)

    def test_plausible_review_must_have_no_blocking_work(self):
        report = review_document(self.flowgraph["artifact"]["ir_id"])
        report["verdict"] = "plausible"
        report["contradictions"] = [{"code": "BLOCKING", "claim": "Known defect"}]

        with self.assertRaisesRegex(ValueError, "contradictions"):
            self.recorder.record(report, self.flowgraph, BLOCK_INDEX, ENVIRONMENT)

    def test_rejects_experiment_verdict_and_requirements(self):
        report = review_document(self.flowgraph["artifact"]["ir_id"])
        report["verdict"] = "experiment_required"
        with self.assertRaisesRegex(ValueError, "verdict"):
            self.recorder.record(report, self.flowgraph, BLOCK_INDEX, ENVIRONMENT)

        report = review_document(self.flowgraph["artifact"]["ir_id"])
        report["required_experiments"] = []
        with self.assertRaisesRegex(ValueError, "required_experiments"):
            self.recorder.record(report, self.flowgraph, BLOCK_INDEX, ENVIRONMENT)

    def test_plausible_review_creates_simulation_clearance(self):
        report = review_document(self.flowgraph["artifact"]["ir_id"])
        report["verdict"] = "plausible"
        report["risks"] = [{"code": "NON_BLOCKING", "claim": "Still needs simulation"}]
        review = self.recorder.record(report, self.flowgraph, BLOCK_INDEX, ENVIRONMENT)

        clearance = ReviewerClearanceRecorder(
            clock=lambda: datetime(2026, 9, 21, tzinfo=timezone.utc)
        ).record(self.flowgraph, review, BLOCK_INDEX, ENVIRONMENT)

        self.assertEqual("reviewer-clearance/v1", clearance["schema_version"])
        self.assertEqual("reviewer_cleared_for_simulation", clearance["artifact"]["status"])
        self.assertEqual(self.flowgraph["artifact"]["ir_id"], clearance["flowgraph_ir_id"])
        self.assertNotIn("flowgraph_ir", clearance)
        self.assertIn("simulation_metrics", clearance["artifact"]["not_checked"])

    def test_clearance_resolves_exact_ir_from_immutable_history(self):
        with tempfile.TemporaryDirectory() as directory:
            source_session_id = "review-history-test"
            root = Path(directory) / TaskSpecStore.task_id_for_session(source_session_id)
            root.mkdir()
            (root / "flowgraph-ir.json").write_text(
                json.dumps(self.flowgraph), encoding="utf-8",
            )
            spec = TaskSpecStore().record(root, source_session_id, [
                {"message_id": "msg-user-1", "text": "Convert IQ to WAV"},
            ])
            active = {
                "schema_version": "active-ir/v1",
                "flowgraph_ir_id": self.flowgraph["artifact"]["ir_id"],
                "epoch": 1,
            }
            write_pointer(root / "active-ir.json", active)
            context = ReviewContextBuilder().build(
                self.flowgraph, BLOCK_INDEX, ENVIRONMENT, spec, active,
            )
            report = review_document(self.flowgraph["artifact"]["ir_id"])
            report.update({
                "verdict": "plausible",
                "task_spec_id": context["task_spec_id"],
                "active_ir_epoch": context["active_ir_epoch"],
                "review_state_id": context["review_state_id"],
            })
            review = self.recorder.record(
                report, self.flowgraph, BLOCK_INDEX, ENVIRONMENT, spec, active,
            )
            clearance = ReviewerClearanceRecorder().record(
                self.flowgraph, review, BLOCK_INDEX, ENVIRONMENT, spec, active,
            )
            flowgraphs = root / "flowgraphs"
            reviews = root / "reviews"
            flowgraphs.mkdir()
            reviews.mkdir()
            (flowgraphs / f"{clearance['flowgraph_ir_id']}.json").write_text(
                json.dumps(self.flowgraph), encoding="utf-8"
            )
            (reviews / f"{clearance['review_id']}.json").write_text(
                json.dumps(review), encoding="utf-8"
            )
            resolved = ReviewerClearanceResolver().resolve_from_history(
                clearance, flowgraphs, reviews, BLOCK_INDEX, ENVIRONMENT
            )

        self.assertEqual(self.flowgraph, resolved)

    def test_clearance_resolver_rejects_substituted_ir(self):
        report = review_document(self.flowgraph["artifact"]["ir_id"])
        report["verdict"] = "plausible"
        review = self.recorder.record(report, self.flowgraph, BLOCK_INDEX, ENVIRONMENT)
        clearance = ReviewerClearanceRecorder().record(
            self.flowgraph, review, BLOCK_INDEX, ENVIRONMENT
        )
        substituted = copy.deepcopy(self.flowgraph)
        substituted["assumptions"] = ["substituted after clearance"]

        with self.assertRaisesRegex(ValueError, "content does not match its ir_id"):
            ReviewerClearanceResolver().resolve(
                clearance, substituted, review, BLOCK_INDEX, ENVIRONMENT
            )

    def test_clearance_resolver_rejects_substituted_review(self):
        report = review_document(self.flowgraph["artifact"]["ir_id"])
        report["verdict"] = "plausible"
        review = self.recorder.record(report, self.flowgraph, BLOCK_INDEX, ENVIRONMENT)
        clearance = ReviewerClearanceRecorder().record(
            self.flowgraph, review, BLOCK_INDEX, ENVIRONMENT
        )
        substituted = copy.deepcopy(review)
        substituted["summary"] = "substituted after clearance"

        with self.assertRaisesRegex(ValueError, "content does not match its review_id"):
            ReviewerClearanceResolver().resolve(
                clearance, self.flowgraph, substituted, BLOCK_INDEX, ENVIRONMENT
            )


class ReviewArtifactStoreTests(unittest.TestCase):
    def test_finds_review_for_unchanged_state_and_reuses_it(self):
        flowgraph_ir = FlowgraphIrRecorder().record(
            flowgraph_document(), BLOCK_INDEX, ENVIRONMENT
        )
        context = ReviewContextBuilder().build(flowgraph_ir, BLOCK_INDEX, ENVIRONMENT)
        review = DspReviewRecorder().record(
            review_document(flowgraph_ir["artifact"]["ir_id"]),
            flowgraph_ir,
            BLOCK_INDEX,
            ENVIRONMENT,
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = ReviewArtifactStore(root / "dsp-review.json", root / "reviews")
            store.save(review)
            found = store.find_for_state(
                context["review_state_id"],
                context["flowgraph_ir_id"],
                context["block_snapshot_id"],
                context["environment_snapshot_id"],
            )

        self.assertIsNotNone(found)
        self.assertEqual(review["artifact"]["review_id"], found[0]["artifact"]["review_id"])
        self.assertEqual("dsp-review.json", found[1].name)


class TaskSpecStoreTests(unittest.TestCase):
    @staticmethod
    def _clarification(message_id: str = "msg-planner-1", call_id: str = "call-question-1",
                       answer: str = "AM") -> dict:
        return {
            "message_id": message_id,
            "call_id": call_id,
            "questions": [{
                "question": "Which modulation?", "header": "Modulation",
                "options": [{"label": "AM", "description": "Envelope detection"}],
            }],
            "answers": [[answer]],
        }

    def test_question_answers_are_distinct_from_user_messages_and_invalidate_clearance(self):
        source_session_id = "task-spec-questions"
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / TaskSpecStore.task_id_for_session(source_session_id)
            store = TaskSpecStore()
            messages = [{"message_id": "msg-user-1", "text": "Demodulate a signal"}]
            first = store.record(state, source_session_id, messages)
            for name in CURRENT_POINTERS:
                (state / name).write_text("stale", encoding="utf-8")

            clarification = self._clarification()
            store.record(state, source_session_id, messages, [clarification])
            second = store.update(state, first["task_spec_id"], [], ["msg-planner-1:call-question-1"])
            self.assertEqual("task-spec/v3", second["schema_version"])
            self.assertNotEqual(first["task_spec_id"], second["task_spec_id"])
            self.assertEqual(messages[0]["text"], second["messages"][0]["text"])
            self.assertEqual([clarification], second["clarifications"])
            self.assertIn("[Planner question: Which modulation?]", store.request_text(second))
            self.assertIn("[User answer: AM]", store.request_text(second))
            self.assertTrue(all(not (state / name).exists() for name in CURRENT_POINTERS))
            self.assertTrue((state / "task-specs" / f"{first['task_spec_id']}.json").exists())
            self.assertEqual(second, store.load(state))
            self.assertEqual(second["task_spec_id"], store.record(
                state, source_session_id, messages, [clarification],
            )["task_spec_id"])

    def test_later_user_correction_follows_earlier_question_answer(self):
        source_session_id = "task-spec-chronology"
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / TaskSpecStore.task_id_for_session(source_session_id)
            store = TaskSpecStore()
            first_message = {"message_id": "msg-user-1", "text": "Demodulate the signal"}
            correction = {"message_id": "msg-user-2", "text": "Correction: use FM, not AM"}
            clarification = self._clarification()
            first_order = [
                {"kind": "user_message", "message_id": "msg-user-1"},
                {"kind": "question_answer", "message_id": "msg-planner-1",
                 "call_id": "call-question-1"},
            ]
            first = store.record(state, source_session_id, [first_message],
                                 [clarification], first_order)
            first = store.update(state, first["task_spec_id"], [], ["msg-planner-1:call-question-1"])
            order = [*first_order, {"kind": "user_message", "message_id": "msg-user-2"}]
            second = store.record(state, source_session_id, [first_message, correction],
                                  [clarification], order)
            second = store.update(state, first["task_spec_id"], ["msg-user-2"])
            request = store.request_text(second)
            self.assertLess(request.index("User answer: AM"), request.index("Correction: use FM"))
            self.assertEqual(order, second["event_order"])
            self.assertNotEqual(first["task_spec_id"], second["task_spec_id"])
            self.assertEqual(second, store.load(state))
            with self.assertRaisesRegex(ValueError, "interaction order changed or was truncated"):
                store.record(state, source_session_id, [first_message, correction],
                             [clarification], [order[0], order[2], order[1]])
            with self.assertRaisesRegex(ValueError, "omits a message or answer"):
                store.record(state, source_session_id, [first_message, correction],
                             [clarification], order[:2])

    def test_v2_without_event_order_remains_readable(self):
        source_session_id = "task-spec-v2-before-event-order"
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / TaskSpecStore.task_id_for_session(source_session_id)
            state.mkdir()
            (state / "task-specs").mkdir()
            store = TaskSpecStore()
            spec = {
                "schema_version": "task-spec/v2",
                "task_id": state.name,
                "source_session_id": source_session_id,
                "source": "opencode_root_user_messages_and_question_answers",
                "messages": [{
                    "message_id": "msg-user-1", "text": "Demodulate", "attachments": [],
                }],
                "clarifications": [self._clarification()],
            }
            spec["task_spec_id"] = store.content_id(spec)
            content = json.dumps(spec, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
            (state / "task-spec.json").write_text(content, encoding="utf-8")
            (state / "task-specs" / f"{spec['task_spec_id']}.json").write_text(
                content, encoding="utf-8",
            )
            self.assertEqual(spec, store.load(state))
            corrected = store.record(state, source_session_id, [
                spec["messages"][0],
                {"message_id": "msg-user-2", "text": "Correction: FM"},
            ], spec["clarifications"], [
                {"kind": "user_message", "message_id": "msg-user-1"},
                {"kind": "question_answer", "message_id": "msg-planner-1",
                 "call_id": "call-question-1"},
                {"kind": "user_message", "message_id": "msg-user-2"},
            ])
            corrected = store.update(state, spec["task_spec_id"], ["msg-user-2"])
            self.assertLess(store.request_text(corrected).index("User answer: AM"),
                            store.request_text(corrected).index("Correction: FM"))

    def test_question_answer_history_cannot_change_or_shrink(self):
        source_session_id = "task-spec-question-history"
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / TaskSpecStore.task_id_for_session(source_session_id)
            store = TaskSpecStore()
            messages = [{"message_id": "msg-user-1", "text": "Original request"}]
            first = self._clarification()
            store.record(state, source_session_id, messages, [first])
            with self.assertRaisesRegex(ValueError, "question-answer history changed or was truncated"):
                store.record(state, source_session_id, messages, [])
            with self.assertRaisesRegex(ValueError, "question-answer history changed or was truncated"):
                store.record(state, source_session_id, messages, [self._clarification(answer="FM")])
            second = self._clarification("msg-planner-2", "call-question-2", "1 kHz")
            store.record(state, source_session_id, messages, [first, second])
            self.assertEqual([first, second], store.conversation(state)["clarifications"])
            with self.assertRaisesRegex(ValueError, "unique"):
                store.record(state, source_session_id, messages, [first, first])

    def test_legacy_v1_task_spec_is_readable_then_migrates(self):
        source_session_id = "task-spec-legacy"
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / TaskSpecStore.task_id_for_session(source_session_id)
            state.mkdir()
            (state / "task-specs").mkdir()
            store = TaskSpecStore()
            legacy = {
                "schema_version": "task-spec/v1",
                "task_id": state.name,
                "source_session_id": source_session_id,
                "source": "opencode_root_user_messages",
                "messages": [{
                    "message_id": "msg-user-1", "text": "Original request", "attachments": [],
                }],
            }
            legacy["task_spec_id"] = store.content_id(legacy)
            content = json.dumps(legacy, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
            (state / "task-spec.json").write_text(content, encoding="utf-8")
            (state / "task-specs" / f"{legacy['task_spec_id']}.json").write_text(
                content, encoding="utf-8",
            )
            self.assertEqual(legacy, store.load(state))
            updated = store.record(state, source_session_id, legacy["messages"])
            self.assertEqual(legacy, updated)  # Capture preserves migration baseline.

    def test_repeated_capture_is_stable_and_history_cannot_shrink(self):
        source_session_id = "task-spec-stability"
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / TaskSpecStore.task_id_for_session(source_session_id)
            messages = [{
                "message_id": "msg-user-1",
                "text": "Generate a known signal and analyze it",
                "attachments": [{
                    "kind": "file", "filename": "reference.pdf", "mime": "application/pdf",
                    "descriptor_sha256": "a" * 64,
                }],
            }]
            store = TaskSpecStore()
            first = store.record(state, source_session_id, messages)
            second = store.record(state, source_session_id, messages)
            self.assertEqual(first["task_spec_id"], second["task_spec_id"])
            self.assertIn("reference.pdf", store.request_text(first))
            store.record(state, source_session_id, [
                *messages, {"message_id": "msg-user-2", "text": "Use WAV output"},
            ])
            with self.assertRaisesRegex(ValueError, "truncated"):
                store.record(state, source_session_id, messages)

    def test_current_task_spec_must_match_content_addressed_history(self):
        source_session_id = "task-spec-tamper"
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / TaskSpecStore.task_id_for_session(source_session_id)
            store = TaskSpecStore()
            store.record(state, source_session_id, [
                {"message_id": "msg-user-1", "text": "Original user goal"},
            ])
            current = state / "task-spec.json"
            modified = json.loads(current.read_text(encoding="utf-8"))
            modified["messages"][0]["text"] = "Planner's replacement goal"
            current.write_text(json.dumps(modified), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "does not match its ID"):
                store.load(state)


if __name__ == "__main__":
    unittest.main()
