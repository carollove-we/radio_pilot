from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from gnu_radio_flowgraph_ir import FlowgraphIrRecorder
from gnu_radio_review import ReviewContextBuilder
from gnu_radio_review.cli import main as review_main

from .test_flowgraph_ir import BLOCK_INDEX, ENVIRONMENT, flowgraph_document
from .test_review import hardware_flowgraph, review_document


class ReviewLoopCliTests(unittest.TestCase):
    def test_old_plausible_review_for_unbound_hardware_is_not_reused(self):
        flowgraph, index, environment = hardware_flowgraph([], [])
        context = ReviewContextBuilder().build(flowgraph, index, environment)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state_dir = root / "runs" / "task-test"
            state_dir.mkdir(parents=True)
            (state_dir / "flowgraph-ir.json").write_text(json.dumps(flowgraph))
            (state_dir / "dsp-review.json").write_text(json.dumps({
                "review_state_id": context["review_state_id"],
                "verdict": "plausible",
                "artifact": {"review_id": "dsp-review-legacy"},
            }))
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
            state_dir = root / "runs" / "task-test"
            state_dir.mkdir(parents=True)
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
                submit_code = review_main(["submit", *common, "--document", json.dumps(report)])
            submit_result = json.loads(stdout.getvalue())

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
            states = [root / "runs" / "task-a", root / "runs" / "task-b"]
            for state_dir in states:
                state_dir.mkdir(parents=True)
                (state_dir / "flowgraph-ir.json").write_text(
                    json.dumps(flowgraph), encoding="utf-8"
                )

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


if __name__ == "__main__":
    unittest.main()
