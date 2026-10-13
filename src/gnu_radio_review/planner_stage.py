"""Read-only scheduling hints and tool prerequisites, never review authorization.

The OpenCode host reads this before model requests and tool execution. Existing
tools remain responsible for validating approvals, hashes and current identities.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from gnu_radio_flowgraph_ir.current import read_active_ir, task_state_lock

POINTERS = {
    "original_review": "dsp-review.json",
    "clearance": "reviewer-clearance.json",
    "core": "dsp-core.json",
    "core_review": "dsp-core-review.json",
    "experiment": "dsp-experiment.json",
    "experiment_review": "dsp-experiment-review.json",
    "analysis": "dsp-analysis.json",
}

PLANNING_INSTRUCTION = (
    "No active IR has been recorded. Start planning from the trusted TaskSpec: "
    "scan the environment, search and describe installed blocks, ask necessary "
    "questions, use websearch for supporting references when needed, and emit a "
    "complete IR. Use only question, websearch, gnu-radio-environment_scan, "
    "gnu-radio-blocks_search, gnu-radio-blocks_describe and gnu-radio-flowgraph-ir_emit "
    "at this stage. Do not probe review, clearance, core, experiment, compile, run "
    "or analysis status/get tools, and do not delegate to Reviewer or Analyst yet. "
    "A missing required device means stop and report blocked. After a successful "
    "IR emit, proceed to original review; an unsuccessful emit does not advance the stage."
)


def stage_context(state_dir: Path) -> dict:
    active = read_active_ir(state_dir)
    if active is None:
        return {
            "stage": "planning",
            "active_ir": None,
            "recorded": [],
            "instruction": PLANNING_INSTRUCTION,
        }
    recorded = [
        name for name, filename in POINTERS.items() if (state_dir / filename).is_file()
    ]
    return {
        "stage": "original_review" if "clearance" not in recorded else "downstream",
        "active_ir": active,
        "recorded": recorded,
        "instruction": (
            f"Use current recorded IR {active['flowgraph_ir_id']} (epoch {active['epoch']}). "
            f"Recorded current stage pointers: {', '.join(recorded) or 'none'}. "
            "Missing downstream artifacts are expected stages, not errors to probe. "
            "Call a tool only for the next needed step and after its prerequisite "
            "artifact exists. Original review follows IR emit; Analyst follows original "
            "clearance; experiment submission follows approved core review; execution "
            "follows approved experiment review. Read get tools only after their report "
            "was persisted. Reuse a valid design; do not regenerate it merely to resume. "
            "These scheduling hints do not authorize execution: existing tools must "
            "still verify exact identities, independent approvals and frozen predictions."
        ),
    }


def require_tool_prerequisites(state_dir: Path, tool: str, subagent: str | None = None):
    review = tool.startswith("gnu-radio-dsp-review_")
    experiment = tool.startswith("gnu-radio-dsp-experiment_")
    runtime = tool.startswith(
        ("gnu-radio-compile_", "gnu-radio-simulation_", "gnu-radio-grc_")
    )
    delegate = tool == "task" and subagent in {"dsp-reviewer", "simulation-analyst"}
    if not (review or experiment or runtime or delegate):
        return
    active = read_active_ir(state_dir)
    if active is None:
        raise ValueError(
            f"{tool} is unavailable during planning; record a complete IR first"
        )

    def require(filename: str, instruction: str):
        if not (state_dir / filename).is_file():
            raise ValueError(f"{tool} is unavailable: {instruction}")

    if tool == "gnu-radio-dsp-review_get":
        require(POINTERS["original_review"], "obtain the original review first")
    if (
        experiment
        or runtime
        or tool == "gnu-radio-dsp-review_resolve"
        or (delegate and subagent == "simulation-analyst")
    ):
        require(
            POINTERS["clearance"], "obtain current original Reviewer clearance first"
        )
    if not experiment:
        return
    action = tool.removeprefix("gnu-radio-dsp-experiment_")
    if action == "core_review":
        require(POINTERS["core"], "record the DSP core selection first")
    if action == "submit":
        require(POINTERS["core"], "record the DSP core selection first")
        require(POINTERS["core_review"], "obtain independent core review first")
        core_review = json.loads((state_dir / POINTERS["core_review"]).read_text())
        if core_review["document"]["verdict"] != "approved":
            raise ValueError(f"{tool} is unavailable: core review must be approved")
    if action in {
        "review",
        "generate",
        "compile",
        "compile_get",
        "run",
        "run_get",
        "finalize",
        "report",
    }:
        require(POINTERS["experiment"], "record a DSP experiment first")
    if action in {"generate", "compile", "compile_get", "run", "run_get", "finalize"}:
        require(
            POINTERS["experiment_review"], "obtain independent experiment review first"
        )
        experiment_review = json.loads(
            (state_dir / POINTERS["experiment_review"]).read_text()
        )
        if experiment_review["document"]["verdict"] != "approved":
            raise ValueError(
                f"{tool} is unavailable: experiment review must be approved"
            )
    if action in {"compile_get", "run", "run_get", "finalize"}:
        artifact = json.loads((state_dir / POINTERS["experiment"]).read_text())
        experiment_id = artifact["artifact"]["experiment_id"]
        if not isinstance(experiment_id, str) or not re.fullmatch(
            r"dsp-experiment-[0-9a-f]{16}", experiment_id
        ):
            raise ValueError("invalid current experiment ID")
        base = Path("dsp-experiments") / experiment_id
        require(
            str(base / "compilation/report.json"),
            "compile the current experiment first",
        )
        if action in {"run_get", "finalize"}:
            require(
                str(base / "simulation/report.json"), "run the current experiment first"
            )
    if action == "analysis_get":
        require(POINTERS["analysis"], "wait for a persisted Analyst report first")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--tool")
    parser.add_argument("--subagent")
    args = parser.parse_args(argv)
    try:
        with task_state_lock(args.state_dir):
            if args.tool:
                require_tool_prerequisites(args.state_dir, args.tool, args.subagent)
            context = stage_context(args.state_dir)
        print(json.dumps(context))
        return 0
    except (OSError, ValueError, KeyError) as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
