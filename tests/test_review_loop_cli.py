from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from gnu_radio_flowgraph_ir import FlowgraphIrRecorder
from gnu_radio_review.cli import main as review_main

from .test_flowgraph_ir import BLOCK_INDEX, ENVIRONMENT, flowgraph_document
from .test_review import review_document


class ReviewLoopCliTests(unittest.TestCase):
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
            flowgraph_path = root / "flowgraph.json"
            index_path = root / "index.json"
            environment_path = root / "environment.json"
            review_path = root / "dsp-review.json"
            review_history = root / "reviews"
            flowgraph_history = root / "flowgraphs"
            clearance_path = root / "reviewer-clearance.json"
            clearance_history = root / "clearances"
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
                "--flowgraph",
                str(flowgraph_path),
                "--index",
                str(index_path),
                "--environment",
                str(environment_path),
                "--output",
                str(review_path),
                "--history-dir",
                str(review_history),
                "--clearance-output",
                str(clearance_path),
                "--clearance-history-dir",
                str(clearance_history),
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
                        "--clearance",
                        str(clearance_path),
                        "--flowgraph-history-dir",
                        str(flowgraph_history),
                        "--review-history-dir",
                        str(review_history),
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


if __name__ == "__main__":
    unittest.main()
