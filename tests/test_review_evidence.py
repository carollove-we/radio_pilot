from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from gnu_radio_dsp_experiment.cli import main as experiment_main
from gnu_radio_review.evidence import (
    MAX_OUTPUT_BYTES,
    EvidenceError,
    EvidenceReader,
    main,
)
from gnu_radio_review.reader import load_reader, page_reader
from gnu_radio_review.task_spec import TaskSpecStore

from . import test_dsp_experiment as dsp_tests
from .current_workflow import submit_current
from .review_evidence import read_all
from .test_dsp_experiment import _review
from .test_simulation import _installed_grc


class EvidenceProtocolTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.store = TaskSpecStore()
        self.state = root / self.store.task_id_for_session("root-session")
        self.state.mkdir()
        self.spec = self.store.record(
            self.state,
            "root-session",
            [
                {
                    "message_id": "msg-original",
                    "text": "原始要求" + '长文本\\"\n' * 8000,
                },
                {"message_id": "msg-latest", "text": "补充要求"},
            ],
            [
                {
                    "message_id": "msg-question",
                    "call_id": "call-question",
                    "questions": [
                        {"question": "频率?", "header": "频率", "options": []}
                    ],
                    "answers": [["88.1 MHz"]],
                }
            ],
        )
        # Historical transcript snapshots remain readable through context_read.
        conversation = self.store.conversation(self.state)
        self.spec = self.store._publish(self.state, {
            **self.spec,
            **{key: conversation[key] for key in ("messages", "clarifications", "event_order")},
        })
        self.index, self.environment = root / "index.json", root / "environment.json"

    def test_task_index_and_cli_pages_work_without_ir(self):
        def call(**args):
            cli = [
                "--state-dir",
                str(self.state),
                "--scope",
                "task",
                "--session-id",
                "analyst-session",
                "--agent",
                "simulation-analyst",
            ]
            for key, value in args.items():
                cli.extend(["--" + key.replace("_", "-"), value])
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(0, main(cli), err.getvalue())
            self.assertLessEqual(len(out.getvalue().encode()), MAX_OUTPUT_BYTES)
            return json.loads(out.getvalue())

        response = call()
        refs = response["content"]["references"]
        self.assertEqual("msg-original", refs["original_user_message_id"])
        self.assertEqual("msg-latest", refs["latest_user_message_id"])
        self.assertEqual(
            ["msg-question:call-question:0"], refs["answered_clarification_refs"]
        )
        self.assertFalse(response["complete"])
        ref = response["content"]["task_spec"]
        required = response["required_artifacts"]
        chunks, cursor = [], None
        while True:
            response = call(
                context_id=response["context_id"],
                artifact_id=ref["$artifact"],
                **({"cursor": cursor} if cursor else {}),
            )
            self.assertEqual("json-text", response["encoding"])
            chunks.append(response["content"])
            if response["artifact_complete"]:
                break
            cursor = response["next_cursor"]
        self.assertEqual(self.spec, json.loads("".join(chunks)))
        for artifact in required:
            if artifact["artifact_id"] == ref["$artifact"]:
                continue
            cursor = None
            while True:
                response = call(context_id=response["context_id"], artifact_id=artifact["artifact_id"],
                                **({"cursor": cursor} if cursor else {}))
                if response["artifact_complete"]:
                    break
                cursor = response["next_cursor"]
        self.assertTrue(response["complete"])

    def test_planner_reads_persisted_revision_through_the_same_reader(self):
        decision = {
            "verdict": "revise",
            "summary": "Correct the original DSP gain",
            "findings": ["gain"],
        }
        stage = {"phase": "revise_planner", "feedback": decision}
        with mock.patch(
            "gnu_radio_review.planner_stage.stage_context", return_value=stage
        ):
            reader = load_reader(self.state, "task", self.index, self.environment)
        _, body = read_all(reader)
        content = json.loads(body)
        self.assertEqual(decision, content["workflow"]["feedback"])
        self.assertEqual(
            "msg-original", content["references"]["original_user_message_id"]
        )
        self.assertNotIn("flowgraph_ir", content)

    def test_receipt_requires_every_page_same_reviewer_and_scope(self):
        reader = EvidenceReader(
            self.state, "experiment", {"source": "x" * 12000}, self.spec
        )
        index = reader.read("reviewer-A", "dsp-reviewer")
        with self.assertRaises(EvidenceError):
            reader.approve("reviewer-A", "unread-receipt")
        with self.assertRaises(EvidenceError):
            reader.read(
                "reviewer-B",
                "dsp-reviewer",
                index["context_id"],
                "stolen-cursor",
                index["required_artifacts"][0]["artifact_id"],
            )
        kwargs, _ = read_all(reader, "reviewer-A")
        with self.assertRaises(EvidenceError):
            reader.approve("reviewer-B", kwargs["evidence_receipt"])
        proof = reader.approve(kwargs["reviewer_session"], kwargs["evidence_receipt"])
        reader.bind("dsp-experiment-review-test", proof)
        self.assertTrue(reader.covered("dsp-experiment-review-test"))
        changed = EvidenceReader(
            self.state, "experiment", {"source": "changed"}, self.spec
        )
        self.assertFalse(changed.covered("dsp-experiment-review-test"))
        other = EvidenceReader(self.state, "original", {"source": "x" * 12000}, self.spec)
        with self.assertRaises(EvidenceError):
            other.approve("reviewer-A", kwargs["evidence_receipt"])
        for session, agent in [
            ("root-session", "dsp-reviewer"),
            ("analyst", "simulation-analyst"),
        ]:
            args, _ = read_all(reader, session, agent)
            with self.assertRaises(EvidenceError):
                reader.approve(args["reviewer_session"], args["evidence_receipt"])

    def test_pages_reuse_body_but_reject_changed_current_inputs(self):
        reader = page_reader(self.state, "task", self.index, self.environment)
        index = reader.read("reviewer", "dsp-reviewer")
        with mock.patch(
            "gnu_radio_review.reader.load_reader",
            side_effect=AssertionError("rebuilding"),
        ):
            cached = page_reader(
                self.state, "task", self.index, self.environment, index["context_id"]
            )
            page = cached.read(
                "reviewer",
                "dsp-reviewer",
                index["context_id"],
                artifact_id=index["required_artifacts"][0]["artifact_id"],
            )
        self.assertFalse(page["complete"])
        self.store.record(
            self.state,
            "root-session",
            [
                *self.spec["messages"],
                {"message_id": "msg-next", "text": "new request"},
            ],
            self.spec["clarifications"],
            [
                *self.spec["event_order"],
                {"kind": "user_message", "message_id": "msg-next"},
            ],
        )
        with self.assertRaisesRegex(EvidenceError, "inputs changed"):
            page_reader(
                self.state, "task", self.index, self.environment, index["context_id"]
            )

    def test_reading_known_truncated_source_cannot_approve(self):
        reader = EvidenceReader(
            self.state,
            "experiment",
            {
                "implementation": {"source": "partial", "truncated": True},
            },
            self.spec,
        )
        args, _ = read_all(reader)
        with self.assertRaisesRegex(EvidenceError, "source evidence is truncated"):
            reader.approve(args["reviewer_session"], args["evidence_receipt"])

    def test_environment_refresh_time_does_not_change_evidence_identity(self):
        context = {
            "environment": {
                "snapshot_id": "same",
                "captured_at": "before",
                "devices": [],
            }
        }
        reader = EvidenceReader(self.state, "original", context, self.spec)
        args, _ = read_all(reader)
        reader.bind(
            "review-test",
            reader.approve(args["reviewer_session"], args["evidence_receipt"]),
        )
        context["environment"]["captured_at"] = "after"
        refreshed = EvidenceReader(self.state, "original", context, self.spec)
        self.assertTrue(refreshed.covered("review-test"))
        context["environment"]["devices"] = [{"driver": "different"}]
        changed = EvidenceReader(self.state, "original", context, self.spec)
        self.assertFalse(changed.covered("review-test"))

    def test_small_context_returns_in_one_call_and_same_session_can_reuse(self):
        spec = {
            **self.spec,
            "messages": [{"message_id": "msg", "text": "short"}],
            "clarifications": [],
        }
        reader = EvidenceReader(self.state, "original", {"source": "complete"}, spec)
        result = reader.read("reviewer", "dsp-reviewer")
        self.assertTrue(result["complete"])
        self.assertEqual([], result["required_artifacts"])
        self.assertEqual("complete", result["content"]["source"])
        repeated = reader.read("reviewer", "dsp-reviewer", result["context_id"])
        self.assertTrue(repeated["unchanged"])
        self.assertIsNone(repeated["content"])
        other = reader.read("other-reviewer", "dsp-reviewer", result["context_id"])
        self.assertIsNotNone(other["content"])
        with self.assertRaises(EvidenceError):
            reader.approve("other-reviewer", result["evidence_receipt"])

    def test_reads_preserve_environment_and_business_bytes_and_mtimes(self):
        environment = {"captured_at": "original", "snapshot_id": "snapshot"}
        self.environment.write_text(json.dumps(environment))
        paths = [self.state / "task-spec.json", self.environment]
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in paths}
        read_all(page_reader(self.state, "task", self.index, self.environment))
        self.assertEqual(
            before, {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in paths}
        )

    def test_approval_proof_binds_task_stage_and_durable_read_coverage(self):
        reader = EvidenceReader(self.state, "original", {}, self.spec)
        args, _ = read_all(reader)
        proof = reader.approve(args["reviewer_session"], args["evidence_receipt"])
        reader.bind("review", {**proof, "task_id": "other-task"})
        self.assertFalse(reader.covered("review"))
        reader.bind("review", {**proof, "stage": "experiment_review"})
        self.assertFalse(reader.covered("review"))
        reader.bind("review", proof)
        self.assertTrue(reader.covered("review"))
        reader.bind("review", {**proof, "hardware_review": {"status": "blocked"}})
        self.assertTrue(reader.covered("review"))
        reader._path(args["reviewer_session"]).unlink()
        self.assertFalse(reader.covered("review"))

    def test_large_source_is_recovered_losslessly_and_shared_between_block_aliases(
        self,
    ):
        path = self.state / "block.py"
        source = (
            "class ProcessingBlock:\n    description = "
            + repr("函数源码" * 6000)
            + "\n"
        )
        path.write_text(source)
        evidence = {
            "path": str(path),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "line": 1,
            "source": source[:16000],
            "truncated": True,
        }
        blocks = [
            {
                "id": name,
                "implementation": {"python_sources": [{"factory": name, **evidence}]},
            }
            for name in ("alias_a", "alias_b")
        ]
        reader = EvidenceReader(
            self.state, "original", {"selected_block_descriptions": blocks}, self.spec
        )
        args, body = read_all(reader)
        content = json.loads(body)
        excerpts = [
            b["implementation"]["python_sources"][0]
            for b in content["selected_block_descriptions"]
        ]
        self.assertEqual(excerpts[0]["source"], excerpts[1]["source"])
        shared = excerpts[0]["source"]["$ref"].split("/")[-1]
        self.assertEqual(source.rstrip("\n"), content["definitions"][shared])
        self.assertFalse(excerpts[0]["truncated"])
        reader.approve(
            session=args["reviewer_session"], receipt=args["evidence_receipt"]
        )
        path.write_text(source + "# changed file hash\n")
        changed = EvidenceReader(
            self.state, "original", {"selected_block_descriptions": blocks}, self.spec
        )
        self.assertNotEqual(reader.context_id, changed.context_id)
        response = changed.read("reviewer", "dsp-reviewer")
        self.assertFalse(response["complete"])
        self.assertNotIn("evidence_receipt", response)
        self.assertTrue(any("python_sources" in item for item in response["missing"]))

    def test_context_and_artifact_hashes_and_missing_chunks_are_explicit(self):
        reader = EvidenceReader(
            self.state, "original", {"code": '"\\\n中文' * 15000}, self.spec
        )
        response = reader.read("reviewer", "dsp-reviewer")
        for ref in response["required_artifacts"]:
            self.assertEqual(
                ref["sha256"],
                hashlib.sha256(reader.objects[ref["artifact_id"]]).hexdigest(),
            )
        ref = response["required_artifacts"][0]
        chunk = reader.read(
            "reviewer",
            "dsp-reviewer",
            reader.context_id,
            artifact_id=ref["artifact_id"],
        )
        self.assertFalse(chunk["artifact_complete"])
        self.assertLessEqual(
            len(json.dumps(chunk, ensure_ascii=False, separators=(",", ":")).encode())
            + 1,
            MAX_OUTPUT_BYTES,
        )
        with self.assertRaises(EvidenceError) as caught:
            reader.approve("reviewer", chunk["next_cursor"])
        self.assertIn(ref["artifact_id"], caught.exception.details["missing"])
        with self.assertRaises(EvidenceError):
            reader.read(
                "reviewer",
                "dsp-reviewer",
                reader.context_id,
                "skipped",
                ref["artifact_id"],
            )

    def test_missing_review_object_never_issues_receipt(self):
        reader = EvidenceReader(self.state, "experiment", {"experiment": None}, self.spec)
        args, _ = read_all(reader)
        self.assertIsNone(args["evidence_receipt"])
        with self.assertRaises(EvidenceError) as caught:
            reader.approve(args["reviewer_session"], "fake")
        self.assertIn("experiment", caught.exception.details["missing"])

    def test_design_context_does_not_require_its_uncreated_result(self):
        for stage, scope, result in (
            ("experiment_design", "experiment", "experiment"),
            ("experiment_design", "experiment", "experiment"),
        ):
            with self.subTest(stage=stage):
                reader = EvidenceReader(
                    self.state, scope, {result: None}, self.spec, stage=stage
                )
                read_all(reader, "analyst", "simulation-analyst")
                response = reader.read("analyst", "simulation-analyst")
                self.assertTrue(response["complete"])
                self.assertNotIn("evidence_receipt", response)
                with self.assertRaises(EvidenceError):
                    reader.approve("analyst", "fake")

    def test_transport_budget_changes_preserve_complete_evidence_coverage(self):
        with mock.patch("gnu_radio_review.evidence.output_budget", return_value=4096):
            reader = EvidenceReader(
                self.state, "original", {"source": "x" * 10000}, self.spec
            )
            result = reader.read("reviewer", "dsp-reviewer")
            self.assertLessEqual(
                len(
                    json.dumps(
                        result, ensure_ascii=False, separators=(",", ":")
                    ).encode()
                ),
                4096,
            )
            args, _ = read_all(reader, "reviewer")
        changed = EvidenceReader(
            self.state, "original", {"source": "x" * 10000}, self.spec
        )
        self.assertEqual(reader.context_id, changed.context_id)
        changed.approve(args["reviewer_session"], args["evidence_receipt"])
        with mock.patch("gnu_radio_review.evidence.output_budget", return_value=3072):
            smaller = EvidenceReader(self.state, "original", {"source": "x" * 10000}, self.spec)
            smaller.approve(args["reviewer_session"], args["evidence_receipt"])

    def test_larger_transport_budget_cannot_approve_an_unread_manifest(self):
        with mock.patch("gnu_radio_review.evidence.output_budget", return_value=4096):
            reader = EvidenceReader(self.state, "original", {"source": "x" * 10000}, self.spec)
            response = reader.read("partial-reviewer", "dsp-reviewer")
            self.assertFalse(response["complete"])
            _, record = reader._progress("partial-reviewer", "dsp-reviewer")
        larger = EvidenceReader(self.state, "original", {"source": "x" * 10000}, self.spec)
        self.assertEqual(reader.context_id, larger.context_id)
        with self.assertRaises(EvidenceError):
            larger.approve("partial-reviewer", record["receipt"])
        self.assertFalse(larger.coverage(record)["complete"])

    def test_cache_tracks_referenced_history_and_ignores_unrelated_history(self):
        from gnu_radio_artifacts.storage import write_pointer
        from gnu_radio_validation import read_json
        history = self.state / "reviews/referenced.json"
        write_pointer(history, {"source": "original"})

        def build(*_args, **_kwargs):
            return EvidenceReader(self.state, "original", read_json(history), self.spec)

        with mock.patch("gnu_radio_review.reader.load_reader", side_effect=build) as assemble:
            reader = page_reader(self.state, "original", self.index, self.environment)
            write_pointer(self.state / "reviews/unrelated.json", {"source": "other"})
            page_reader(self.state, "original", self.index, self.environment, reader.context_id)
            self.assertEqual(1, assemble.call_count)
            write_pointer(history, {"source": "changed"})
            with self.assertRaisesRegex(EvidenceError, "inputs changed"):
                page_reader(self.state, "original", self.index, self.environment, reader.context_id)
            self.assertEqual(2, assemble.call_count)

    def test_context_id_routes_without_scope_and_wrong_scope_keeps_exact_recovery_id(
        self,
    ):
        reader = page_reader(self.state, "task", self.index, self.environment)
        routed = page_reader(
            self.state, None, self.index, self.environment, reader.context_id
        )
        self.assertEqual("task", routed.scope)
        self.assertEqual(reader.context_id, routed.context_id)
        with self.assertRaises(EvidenceError) as caught:
            page_reader(
                self.state, "experiment", self.index, self.environment, reader.context_id
            )
        self.assertEqual("task", caught.exception.details["scope"])
        self.assertEqual(
            reader.context_id, caught.exception.details["current_context_id"]
        )
        self.assertEqual(
            {"task_id": self.state.name, "context_id": reader.context_id},
            caught.exception.details["retry_with"],
        )
        args, _ = read_all(routed)
        with self.assertRaises(EvidenceError):
            routed.approve("different-reviewer", args["evidence_receipt"])

    def test_task_context_reports_actual_phase_and_planner_reader_role(self):
        with mock.patch(
            "gnu_radio_review.planner_stage.stage_context",
            return_value={"phase": "experiment_design"},
        ):
            reader = load_reader(self.state, "task", self.index, self.environment)
        self.assertEqual("experiment_design", reader.stage)
        self.assertEqual(
            "gnu-radio-block-planner", reader.content["assignment"]["role"]
        )

    def test_analyst_stage_cache_cannot_replace_default_reviewer_context(self):
        def build(state, scope, index, environment, stage=None):
            return EvidenceReader(
                state, scope, {"source": "full evidence"}, self.spec, stage=stage
            )

        with mock.patch("gnu_radio_review.reader.load_reader", side_effect=build):
            analyst = page_reader(
                self.state, "experiment", self.index, self.environment, stage="experiment_design"
            )
            reviewer = page_reader(self.state, "experiment", self.index, self.environment)
        self.assertEqual("experiment_review", reviewer.stage)
        self.assertNotEqual(analyst.context_id, reviewer.context_id)


@unittest.skipUnless(_installed_grc(), "requires installed GNU Radio")
class ReviewEvidenceIntegrationTests(unittest.TestCase):
    def test_experiment_cannot_approve_unread_code_or_reuse_stale_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = dsp_tests.DspExperimentTests()._workflow(
                Path(directory)
            )
            document["simulation_plan"]["measurement_program"]["source"] += (
                "\n# " + "测量方法 " * 5000
            )
            receipt = submit_current(workflow, document)
            review = _review(document, receipt["experiment_id"])
            with self.assertRaisesRegex(EvidenceError, "read receipt"):
                workflow.review(review)
            reader = load_reader(
                workflow.state_dir,
                "experiment",
                workflow.block_index,
                workflow.environment,
            )
            index = reader.read("reviewer", "dsp-reviewer")
            self.assertFalse(index["complete"])
            with self.assertRaisesRegex(EvidenceError, "not read all"):
                workflow.review(
                    review, reviewer_session="reviewer", evidence_receipt="not-complete"
                )
            self.assertFalse(
                (workflow.state_dir / "dsp-experiment-review.json").exists()
            )
            workflow.review(_review(document, receipt["experiment_id"], "blocked"))
            args, body = read_all(reader, "reviewer")
            observed = json.loads(body)["experiment"]["document"]["simulation_plan"]
            self.assertEqual(
                document["simulation_plan"]["measurement_program"],
                observed["measurement_program"],
            )
            self.assertEqual(
                document["simulation_plan"]["predictions"], observed["predictions"]
            )
            approved = workflow.review(review, **args)
            self.assertTrue(reader.covered(approved["review_id"]))
            document["simulation_plan"]["measurement_program"]["source"] += (
                "\n# changed"
            )
            new = submit_current(workflow, document)
            with self.assertRaisesRegex(EvidenceError, "not read all"):
                workflow.review(_review(document, new["experiment_id"]), **args)

    def test_continued_agent_execution_requires_legacy_review_to_be_read(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = dsp_tests.DspExperimentTests()._workflow(
                Path(directory)
            )
            receipt = submit_current(workflow, document)
            reader = load_reader(
                workflow.state_dir,
                "experiment",
                workflow.block_index,
                workflow.environment,
            )
            args, _ = read_all(reader)
            review = workflow.review(
                _review(document, receipt["experiment_id"]), **args
            )
            reader_path = (
                workflow.state_dir
                / "review-evidence"
                / "approvals"
                / f"{review['review_id']}.json"
            )
            reader_path.unlink()
            err = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err):
                code = experiment_main(
                    [
                        "generate",
                        "--expected-epoch", "2",
                        "--state-dir",
                        str(workflow.state_dir),
                        "--task-id",
                        workflow.task_id,
                        "--index",
                        str(workflow.block_index),
                        "--environment",
                        str(workflow.environment),
                        "--expect-ir-id",
                        document["flowgraph_ir_id"],
                        "--expect-experiment-id",
                        receipt["experiment_id"],
                        "--expect-review-id",
                        review["review_id"],
                    ]
                )
            self.assertEqual(2, code)
            self.assertEqual("experiment", json.loads(err.getvalue())["scope"])
            self.assertFalse(
                (
                    workflow.state_dir
                    / "dsp-experiments"
                    / receipt["experiment_id"]
                    / "generated"
                ).exists()
            )

    def test_analyst_revision_has_findings_without_changing_review_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = dsp_tests.DspExperimentTests()._workflow(Path(directory))
            receipt = submit_current(workflow, document)
            before = load_reader(workflow.state_dir, "experiment", workflow.block_index, workflow.environment)
            review = _review(document, receipt["experiment_id"], "revise_analyst")
            workflow.review(review)
            analyst = load_reader(workflow.state_dir, "experiment", workflow.block_index, workflow.environment, stage="experiment_design")
            self.assertEqual("simulation-analyst", analyst.content["assignment"]["role"])
            self.assertEqual(review["findings"], analyst.content["revision"]["findings"])
            current = load_reader(workflow.state_dir, "experiment", workflow.block_index, workflow.environment)
            self.assertEqual(before.context_id, current.context_id)
            self.assertNotIn("revision", current.content)
            self.assertNotEqual(analyst.context_id, current.context_id)


    def test_host_result_requires_current_artifact_and_actual_reviewer_session(self):
        from gnu_radio_review.planner_stage import persisted_result
        with tempfile.TemporaryDirectory() as directory:
            workflow, document = dsp_tests.DspExperimentTests()._workflow(Path(directory))
            receipt = submit_current(workflow, document)
            dsp_tests._review_after_read(workflow, _review(document, receipt["experiment_id"]))
            kwargs = {"index": workflow.block_index, "environment": workflow.environment}
            result = persisted_result(workflow.state_dir,"experiment_review","test-independent-reviewer",**kwargs)
            self.assertEqual("recorded", result["status"])
            wrong = persisted_result(workflow.state_dir,"experiment_review","planner-session",**kwargs)
            self.assertEqual("incomplete",wrong["status"])
            (workflow.state_dir / "dsp-experiment.json").unlink()
            self.assertEqual("incomplete",persisted_result(workflow.state_dir,"experiment_design",**kwargs)["status"])
