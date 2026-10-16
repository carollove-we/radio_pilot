from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from gnu_radio_flowgraph_ir import FlowgraphIrRecorder
from gnu_radio_flowgraph_ir.current import advance_active_ir, write_pointer
from gnu_radio_review.planner_stage import (
    POINTERS,
    require_tool_prerequisites,
    stage_context,
)

from .test_flowgraph_ir import BLOCK_INDEX, ENVIRONMENT, flowgraph_document


class PlannerStageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)

    def emit(self):
        artifact = FlowgraphIrRecorder().record(
            flowgraph_document(), BLOCK_INDEX, ENVIRONMENT
        )
        write_pointer(self.state / "flowgraph-ir.json", artifact)
        advance_active_ir(
            self.state, artifact["artifact"]["ir_id"], changed=True, previous=None
        )
        return artifact

    def pointer(self, key, value=None):
        write_pointer(self.state / POINTERS[key], value or {})

    def test_no_ir_allows_planning_but_blocks_downstream_and_delegation(self):
        # An old or partially written downstream pointer cannot advance planning.
        self.pointer("clearance")
        self.assertEqual("planning", stage_context(self.state)["stage"])
        self.assertEqual([], stage_context(self.state)["recorded"])
        for tool in (
            "question",
            "gnu-radio-environment_scan",
            "gnu-radio-blocks_search",
            "gnu-radio-blocks_describe",
            "gnu-radio-flowgraph-ir_emit",
        ):
            require_tool_prerequisites(self.state, tool)
        for tool in (
            "gnu-radio-dsp-review_status",
            "gnu-radio-dsp-review_get",
            "gnu-radio-dsp-review_resolve",
            "gnu-radio-dsp-experiment_core_status",
            "gnu-radio-dsp-experiment_status",
            "gnu-radio-dsp-experiment_analysis_get",
            "gnu-radio-compile_get",
            "gnu-radio-simulation_run",
            "gnu-radio-grc_generate",
        ):
            with (
                self.subTest(tool=tool),
                self.assertRaisesRegex(ValueError, "during planning"),
            ):
                require_tool_prerequisites(self.state, tool)
        for subagent in ("dsp-reviewer", "simulation-analyst"):
            with self.assertRaisesRegex(ValueError, "during planning"):
                require_tool_prerequisites(self.state, "task", subagent)

    def test_recorded_ir_enters_original_review_without_querying_absent_reports(self):
        self.emit()
        self.assertEqual("original_review", stage_context(self.state)["stage"])
        require_tool_prerequisites(self.state, "gnu-radio-dsp-review_status")
        require_tool_prerequisites(self.state, "task", "dsp-reviewer")
        with self.assertRaisesRegex(ValueError, "original review first"):
            require_tool_prerequisites(self.state, "gnu-radio-dsp-review_get")
        with self.assertRaisesRegex(ValueError, "clearance first"):
            require_tool_prerequisites(self.state, "task", "simulation-analyst")
        self.pointer("original_review")
        require_tool_prerequisites(self.state, "gnu-radio-dsp-review_get")

    def test_clearance_allows_initial_analyst_context_without_core_or_experiment(self):
        self.emit()
        self.pointer("clearance")
        for tool in (
            "gnu-radio-dsp-experiment_core_context",
            "gnu-radio-dsp-experiment_core_submit",
            "gnu-radio-dsp-experiment_core_status",
            "gnu-radio-dsp-experiment_context",
        ):
            require_tool_prerequisites(self.state, tool)
        require_tool_prerequisites(self.state, "task", "simulation-analyst")
        with self.assertRaisesRegex(ValueError, "core selection first"):
            require_tool_prerequisites(
                self.state, "gnu-radio-dsp-experiment_core_review"
            )
        with self.assertRaisesRegex(ValueError, "persisted Analyst report"):
            require_tool_prerequisites(
                self.state, "gnu-radio-dsp-experiment_analysis_get"
            )

    def test_experiment_submission_waits_for_approved_core_review(self):
        self.emit()
        self.pointer("clearance")
        self.pointer("core")
        tool = "gnu-radio-dsp-experiment_submit"
        with self.assertRaisesRegex(ValueError, "independent core review"):
            require_tool_prerequisites(self.state, tool)
        self.pointer("core_review", {"document": {"verdict": "revise_analyst"}})
        with self.assertRaisesRegex(ValueError, "must be approved"):
            require_tool_prerequisites(self.state, tool)
        self.pointer("core_review", {"document": {"verdict": "approved"}})
        require_tool_prerequisites(self.state, tool)

    def test_execution_and_get_wait_for_current_review_and_recorded_results(self):
        self.emit()
        self.pointer("clearance")
        experiment_id = "dsp-experiment-0123456789abcdef"
        self.pointer("experiment", {"artifact": {"experiment_id": experiment_id}})
        require_tool_prerequisites(self.state, "gnu-radio-dsp-experiment_review")
        with self.assertRaisesRegex(ValueError, "independent experiment review"):
            require_tool_prerequisites(self.state, "gnu-radio-dsp-experiment_compile")
        self.pointer("experiment_review", {"document": {"verdict": "revise_analyst"}})
        with self.assertRaisesRegex(ValueError, "must be approved"):
            require_tool_prerequisites(self.state, "gnu-radio-dsp-experiment_compile")
        self.pointer("experiment_review", {"document": {"verdict": "approved"}})
        require_tool_prerequisites(self.state, "gnu-radio-dsp-experiment_compile")
        for action in ("compile_get", "run", "run_get", "finalize"):
            with self.assertRaisesRegex(ValueError, "compile the current experiment"):
                require_tool_prerequisites(
                    self.state, "gnu-radio-dsp-experiment_" + action
                )
        base = self.state / "dsp-experiments" / experiment_id
        write_pointer(base / "compilation/report.json", {})
        require_tool_prerequisites(self.state, "gnu-radio-dsp-experiment_run")
        with self.assertRaisesRegex(ValueError, "run the current experiment"):
            require_tool_prerequisites(self.state, "gnu-radio-dsp-experiment_run_get")
        write_pointer(base / "simulation/report.json", {})
        require_tool_prerequisites(self.state, "gnu-radio-dsp-experiment_run_get")

    def test_changed_ir_clears_downstream_stage_even_with_immutable_history(self):
        self.emit()
        self.pointer("clearance")
        write_pointer(self.state / "reviews/old-review.json", {})
        self.emit()
        self.assertEqual("original_review", stage_context(self.state)["stage"])
        with self.assertRaisesRegex(ValueError, "clearance first"):
            require_tool_prerequisites(self.state, "gnu-radio-dsp-experiment_context")

    def test_corrupt_active_ir_is_not_treated_as_a_new_planning_task(self):
        artifact = self.emit()
        artifact["intent"] = "tampered"
        write_pointer(self.state / "flowgraph-ir.json", artifact)
        with self.assertRaisesRegex(ValueError, "content differs"):
            stage_context(self.state)

    def test_phase_handoffs_are_small_exact_and_follow_persisted_artifacts(self):
        self.emit()
        self.assertEqual("original", stage_context(self.state)["assignment"]["reader_scope"])
        self.pointer("clearance")
        self.assertEqual("core_selection", stage_context(self.state)["phase"])
        self.pointer("core", {"artifact": {"core_id": "dsp-core-current"}})
        self.assertEqual("core_review", stage_context(self.state)["phase"])
        self.pointer(
            "core_review",
            {
                "core_review_id": "dsp-core-review-current",
                "document": {"verdict": "approved"},
            },
        )
        self.assertEqual("experiment_design", stage_context(self.state)["phase"])
        self.pointer(
            "experiment", {"artifact": {"experiment_id": "dsp-experiment-current"}}
        )
        self.assertEqual("experiment_review", stage_context(self.state)["phase"])
        self.pointer(
            "experiment_review",
            {
                "review_id": "dsp-experiment-review-current",
                "document": {"verdict": "approved"},
            },
        )
        handoff = stage_context(self.state)["handoff"]
        self.assertEqual("experiment_execution", handoff["stage"])
        self.assertEqual("simulation-analyst", stage_context(self.state)["assignment"]["role"])
        self.assertEqual(
            "dsp-experiment-review-current",
            handoff["artifact_refs"]["experiment_review_id"],
        )
        self.assertNotIn("original_ir", handoff)
        self.pointer("analysis", {"document": {"route": "release"}})
        self.assertIsNone(stage_context(self.state)["handoff"])

    def test_revisions_return_to_the_owning_phase_without_advancing(self):
        self.emit()
        self.pointer("clearance")
        self.pointer("core")
        self.pointer("core_review", {"document": {"verdict": "revise_analyst"}})
        self.assertEqual("core_selection", stage_context(self.state)["phase"])
        self.pointer("core_review", {"document": {"verdict": "revise_planner"}})
        self.assertEqual("revise_planner", stage_context(self.state)["phase"])
        self.assertIsNone(stage_context(self.state)["handoff"])
        self.pointer("core_review", {"document": {"verdict": "approved"}})
        self.pointer("experiment")
        self.pointer("experiment_review", {"document": {"verdict": "revise_analyst"}})
        self.assertEqual("experiment_design", stage_context(self.state)["phase"])

    def test_stale_read_receipt_returns_delegation_to_its_review_phase(self):
        self.emit()
        self.pointer(
            "original_review",
            {"verdict": "plausible", "artifact": {"review_id": "dsp-review-current"}},
        )
        self.pointer("clearance")
        with patch(
            "gnu_radio_review.evidence.load_reader",
            return_value=SimpleNamespace(covered=lambda _: False),
        ) as load:
            self.assertEqual("core_selection", stage_context(self.state)["phase"])
            load.assert_not_called()
            stage = stage_context(self.state, verify_evidence=True)
            self.assertEqual("original_review", stage["phase"])
            self.assertEqual("dsp-reviewer", stage["assignment"]["role"])


if __name__ == "__main__":
    unittest.main()
