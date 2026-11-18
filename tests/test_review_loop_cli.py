from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from gnu_radio_flowgraph_ir import FlowgraphIrRecorder
from gnu_radio_flowgraph_ir.cli import main as emit_main
from gnu_radio_flowgraph_ir.current import advance_active_ir, write_pointer
from gnu_radio_review import ReviewContextBuilder
from gnu_radio_review.cli import main as review_main
from gnu_radio_review.designs import DesignStore
from gnu_radio_review.resolver import ReviewerClearanceResolver
from gnu_radio_review.task_spec import TaskSpecStore

from .review_evidence import cli_evidence_args
from .test_flowgraph_ir import BLOCK_INDEX, ENVIRONMENT, flowgraph_document
from .test_review import hardware_flowgraph, review_document


class ReviewLoopCliTests(unittest.TestCase):
    @staticmethod
    def _trusted_state(root: Path, session_id: str, flowgraph: dict):
        store = TaskSpecStore()
        state_dir = root / "runs" / store.task_id_for_session(session_id)
        state_dir.mkdir(parents=True)
        (state_dir / "flowgraph-ir.json").write_text(json.dumps(flowgraph), encoding="utf-8")
        spec = store.record(state_dir, session_id, [
            {"message_id": "msg-original", "text": "User's original DSP request"},
        ])
        active = {
            "schema_version": "active-ir/v1",
            "flowgraph_ir_id": flowgraph["artifact"]["ir_id"],
            "epoch": 1,
        }
        write_pointer(state_dir / "active-ir.json", active)
        return state_dir, spec, active

    def test_old_plausible_review_for_unbound_hardware_is_not_reused(self):
        flowgraph, index, environment = hardware_flowgraph([], [])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state_dir, spec, active = self._trusted_state(root, "review-hardware", flowgraph)
            context = ReviewContextBuilder().build(flowgraph, index, environment, spec, active)
            historical = review_document(flowgraph["artifact"]["ir_id"])
            historical.update({
                "verdict": "plausible",
                "review_state_id": context["review_state_id"],
                "task_spec_id": context["task_spec_id"],
                "active_ir_epoch": context["active_ir_epoch"],
            })
            historical["artifact"] = {
                "review_id": FlowgraphIrRecorder.content_id(historical, "dsp-review"),
                "status": "advisory_unvalidated",
            }
            (state_dir / "dsp-review.json").write_text(json.dumps(historical))
            index_path, environment_path = root / "index.json", root / "environment.json"
            index_path.write_text(json.dumps(index))
            environment_path.write_text(json.dumps(environment))
            stdout = io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(io.StringIO()):
                code = review_main([
                    "status", "--state-dir", str(state_dir), "--index", str(index_path),
                    "--environment", str(environment_path),
                ])
            result = json.loads(stdout.getvalue())
        self.assertEqual(0, code)
        self.assertTrue(result["review_required"])
        self.assertIsNone(result["existing_review"])

    def test_plausible_submit_creates_clearance_and_status_reuses_review(self):
        flowgraph = FlowgraphIrRecorder().record(
            flowgraph_document(), BLOCK_INDEX, ENVIRONMENT
        )
        report = review_document(flowgraph["artifact"]["ir_id"])
        report["verdict"] = "plausible"
        report["contradictions"] = []
        report["questions"] = []

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state_dir, spec, active = self._trusted_state(root, "review-plausible", flowgraph)
            context = ReviewContextBuilder().build(flowgraph, BLOCK_INDEX, ENVIRONMENT, spec, active)
            report.update({
                "task_spec_id": context["task_spec_id"],
                "active_ir_epoch": context["active_ir_epoch"],
                "review_state_id": context["review_state_id"],
            })
            flowgraph_path = state_dir / "flowgraph-ir.json"
            index_path = root / "index.json"
            environment_path = root / "environment.json"
            flowgraph_history = state_dir / "flowgraphs"
            clearance_path = state_dir / "reviewer-clearance.json"
            for path, document in (
                (flowgraph_path, flowgraph),
                (index_path, BLOCK_INDEX),
                (environment_path, ENVIRONMENT),
            ):
                path.write_text(json.dumps(document), encoding="utf-8")
            flowgraph_history.mkdir()
            (flowgraph_history / f"{flowgraph['artifact']['ir_id']}.json").write_text(
                json.dumps(flowgraph), encoding="utf-8"
            )

            common = [
                "--state-dir",
                str(state_dir),
                "--index",
                str(index_path),
                "--environment",
                str(environment_path),
            ]
            stdout = io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(io.StringIO()):
                submit_code = review_main(["submit", *common, *cli_evidence_args(state_dir, index_path, environment_path), "--document", json.dumps(report)])
            submit_result = json.loads(stdout.getvalue())

            history_path = Path(submit_result["versioned_output"])
            historical_bytes = history_path.read_bytes()
            (state_dir / "review-evidence" / "approvals" /
             f"{submit_result['artifact']['review_id']}.json").unlink()
            stdout = io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(io.StringIO()):
                rereview_code = review_main([
                    "submit", *common, *cli_evidence_args(state_dir, index_path, environment_path),
                    "--document", json.dumps(report),
                ])
            rereview = json.loads(stdout.getvalue())
            self.assertEqual(0, rereview_code)
            self.assertEqual(submit_result["artifact"], rereview["artifact"])
            self.assertEqual(historical_bytes, history_path.read_bytes())

            stdout = io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(io.StringIO()):
                status_code = review_main(["status", *common])
            status_result = json.loads(stdout.getvalue())

            clearance_path.unlink()
            stdout = io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(io.StringIO()):
                get_code = review_main(["get", *common])
            get_result = json.loads(stdout.getvalue())

            stdout = io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(io.StringIO()):
                resolve_code = review_main(
                    [
                        "resolve",
                        "--state-dir",
                        str(state_dir),
                        "--index",
                        str(index_path),
                        "--environment",
                        str(environment_path),
                    ]
                )
            resolved = json.loads(stdout.getvalue())

            clearance = json.loads(clearance_path.read_text(encoding="utf-8"))

        self.assertEqual(0, submit_code)
        self.assertEqual(0, status_code)
        self.assertEqual(0, get_code)
        self.assertEqual(0, resolve_code)
        self.assertFalse(status_result["review_required"])
        self.assertEqual(str(clearance_path), status_result["clearance_output"])
        self.assertEqual(str(clearance_path), get_result["clearance_output"])
        self.assertEqual("reviewer_cleared_for_simulation", clearance["artifact"]["status"])
        self.assertEqual(submit_result["artifact"]["review_id"], clearance["review_id"])
        self.assertNotIn("flowgraph_ir", clearance)
        self.assertEqual(flowgraph, resolved)

    def test_distinct_state_directories_do_not_reuse_reviews(self):
        flowgraph = FlowgraphIrRecorder().record(
            flowgraph_document(), BLOCK_INDEX, ENVIRONMENT
        )
        report = review_document(flowgraph["artifact"]["ir_id"])

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            index_path = root / "index.json"
            environment_path = root / "environment.json"
            index_path.write_text(json.dumps(BLOCK_INDEX), encoding="utf-8")
            environment_path.write_text(json.dumps(ENVIRONMENT), encoding="utf-8")
            trusted = [
                self._trusted_state(root, "review-a", flowgraph),
                self._trusted_state(root, "review-b", flowgraph),
            ]
            states = [item[0] for item in trusted]
            context = ReviewContextBuilder().build(
                flowgraph, BLOCK_INDEX, ENVIRONMENT, trusted[0][1], trusted[0][2],
            )
            report.update({
                "task_spec_id": context["task_spec_id"],
                "active_ir_epoch": context["active_ir_epoch"],
                "review_state_id": context["review_state_id"],
            })

            common = [
                "--index",
                str(index_path),
                "--environment",
                str(environment_path),
            ]
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                submit_code = review_main(
                    [
                        "submit",
                        "--state-dir",
                        str(states[0]),
                        *common,
                        "--document",
                        json.dumps(report),
                    ]
                )

            stdout = io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(io.StringIO()):
                status_code = review_main(
                    ["status", "--state-dir", str(states[1]), *common]
                )
            status = json.loads(stdout.getvalue())
            first_has_review = (states[0] / "dsp-review.json").exists()
            second_has_review = (states[1] / "dsp-review.json").exists()

        self.assertEqual(0, submit_code)
        self.assertEqual(0, status_code)
        self.assertTrue(status["review_required"])
        self.assertIsNone(status["existing_review"])
        self.assertTrue(first_has_review)
        self.assertFalse(second_has_review)

    def test_new_user_request_invalidates_old_review_and_clearance(self):
        flowgraph = FlowgraphIrRecorder().record(
            flowgraph_document(), BLOCK_INDEX, ENVIRONMENT,
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            session_id = "review-changed-request"
            store = TaskSpecStore()
            conversation = root / "runs" / store.task_id_for_session(session_id)
            store.record(conversation, session_id, [
                {"message_id": "msg-original", "text": "User's original DSP request"},
            ], capture_only=True)
            designs = DesignStore(conversation)
            design = designs.create("DSP", [{
                "id": "goal", "text": "Build the requested DSP flowgraph.",
                "sources": [{"source_kind": "user_message", "source_ref": "msg-original"}],
            }], summary="Original DSP design.")
            state_dir = designs.state(design["design_id"])
            spec = design["task_spec"]
            write_pointer(state_dir / "flowgraph-ir.json", flowgraph)
            active = advance_active_ir(
                state_dir, flowgraph["artifact"]["ir_id"], changed=True, previous=None,
            )
            flowgraphs = state_dir / "flowgraphs"
            flowgraphs.mkdir()
            (flowgraphs / f"{flowgraph['artifact']['ir_id']}.json").write_text(
                json.dumps(flowgraph), encoding="utf-8",
            )
            index_path = root / "index.json"
            environment_path = root / "environment.json"
            index_path.write_text(json.dumps(BLOCK_INDEX), encoding="utf-8")
            environment_path.write_text(json.dumps(ENVIRONMENT), encoding="utf-8")
            context = ReviewContextBuilder().build(flowgraph, BLOCK_INDEX, ENVIRONMENT, spec, active)
            report = review_document(flowgraph["artifact"]["ir_id"])
            report.update({
                "verdict": "plausible",
                "task_spec_id": context["task_spec_id"],
                "active_ir_epoch": context["active_ir_epoch"],
                "review_state_id": context["review_state_id"],
            })
            common = [
                "--state-dir", str(state_dir), "--index", str(index_path),
                "--environment", str(environment_path),
            ]
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(0, review_main(["submit", *common, *cli_evidence_args(state_dir, index_path, environment_path), "--document", json.dumps(report)]))
            old_clearance = json.loads(
                (state_dir / "reviewer-clearance.json").read_text(encoding="utf-8")
            )

            store.record(conversation, session_id, [
                {"message_id": "msg-original", "text": "User's original DSP request"},
                {"message_id": "msg-followup", "text": "Also require a different output format"},
            ], capture_only=True)
            next_spec = designs.requirements(state_dir.name, spec["task_spec_id"], [
                *spec["requirements"],
                {"id": "output_format", "text": "Use the requested different output format.",
                 "sources": [{"source_kind": "user_message", "source_ref": "msg-followup"}]},
            ], summary="DSP design with the corrected output format.", expected_epoch=active["epoch"])
            self.assertFalse((state_dir / "flowgraph-ir.json").exists())
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(0, emit_main([
                    *common, "--document", json.dumps(flowgraph_document()),
                    "--expected-epoch", str(active["epoch"] + 1),
                ]))
            stdout = io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(io.StringIO()):
                status_code = review_main(["status", *common])
            status = json.loads(stdout.getvalue())
            stderr = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
                stale_submit_code = review_main([
                    "submit", *common, "--document", json.dumps(report),
                ])

            self.assertNotEqual(spec["task_spec_id"], next_spec["task_spec_id"])
            self.assertFalse((state_dir / "reviewer-clearance.json").exists())
            self.assertFalse((state_dir / "dsp-review.json").exists())
            self.assertTrue(status["review_required"])
            self.assertEqual(next_spec["task_spec_id"], status["task_spec_id"])
            self.assertEqual(0, status_code)
            self.assertEqual(2, stale_submit_code)
            self.assertIn("task_spec_id", stderr.getvalue())
            with self.assertRaisesRegex(ValueError, "clearance TaskSpec"):
                ReviewerClearanceResolver().resolve_from_history(
                    old_clearance, flowgraphs, state_dir / "reviews",
                    BLOCK_INDEX, ENVIRONMENT,
                )

    def test_reviewer_request_is_not_planner_authored_ir_intent(self):
        flowgraph = FlowgraphIrRecorder().record(
            flowgraph_document(), BLOCK_INDEX, ENVIRONMENT,
        )
        with tempfile.TemporaryDirectory() as directory:
            state_dir, spec, active = self._trusted_state(
                Path(directory), "review-independent-goal", flowgraph,
            )
            context = ReviewContextBuilder().build(
                flowgraph, BLOCK_INDEX, ENVIRONMENT, spec, active,
            )
        self.assertEqual("User's original DSP request", context["request"])
        self.assertEqual("trusted_task_spec", context["request_source"])
        self.assertEqual(flowgraph["intent"], context["planner_intent"])
        self.assertNotEqual(context["request"], context["planner_intent"])

    def test_same_ir_reappearing_at_new_epoch_does_not_reuse_review(self):
        flowgraph = FlowgraphIrRecorder().record(
            flowgraph_document(), BLOCK_INDEX, ENVIRONMENT,
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state_dir, spec, active = self._trusted_state(root, "review-aba", flowgraph)
            index_path = root / "index.json"
            environment_path = root / "environment.json"
            index_path.write_text(json.dumps(BLOCK_INDEX), encoding="utf-8")
            environment_path.write_text(json.dumps(ENVIRONMENT), encoding="utf-8")
            context = ReviewContextBuilder().build(flowgraph, BLOCK_INDEX, ENVIRONMENT, spec, active)
            report = review_document(flowgraph["artifact"]["ir_id"])
            report.update({
                "verdict": "plausible",
                "task_spec_id": context["task_spec_id"],
                "active_ir_epoch": context["active_ir_epoch"],
                "review_state_id": context["review_state_id"],
            })
            common = [
                "--state-dir", str(state_dir), "--index", str(index_path),
                "--environment", str(environment_path),
            ]
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(0, review_main(["submit", *common, *cli_evidence_args(state_dir, index_path, environment_path), "--document", json.dumps(report)]))
            old_clearance = json.loads(
                (state_dir / "reviewer-clearance.json").read_text(encoding="utf-8")
            )
            write_pointer(state_dir / "active-ir.json", {**active, "epoch": 3})
            stdout = io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(io.StringIO()):
                self.assertEqual(0, review_main(["status", *common]))
            status = json.loads(stdout.getvalue())
            self.assertTrue(status["review_required"])
            self.assertEqual(3, status["active_ir_epoch"])
            with self.assertRaisesRegex(ValueError, "epoch is stale"):
                ReviewerClearanceResolver().resolve_from_history(
                    old_clearance, state_dir / "flowgraphs", state_dir / "reviews",
                    BLOCK_INDEX, ENVIRONMENT,
                )


if __name__ == "__main__":
    unittest.main()
