import { jsonTool } from "../lib/json-schema";
import path from "node:path";
import type { ToolContext } from "@opencode-ai/plugin";
import { spawnPython } from "../lib/agent-process";
import { readContext } from "../lib/context-reader";

import { stateForSession, stateForTaskID } from "../lib/task-state";

async function invoke(
  action: string,
  context: ToolContext,
  taskID: string,
  stateDir: string,
  document?: object,
  expected?: { irID: string; experimentID: string; reviewID: string },
  evidenceReceipt?: string,
  retry = false,
): Promise<string> {
  const worktree = context.worktree;
  const args = [
    path.join(worktree, ".venv/bin/python"),
    "-m",
    "gnu_radio_dsp_experiment",
    action,
    "--state-dir",
    stateDir,
    "--task-id",
    taskID,
  ];
  if (["compile-get", "run-get", "analysis-get"].includes(action))
    args.push(
      "--reader-session",
      context.sessionID,
      "--reader-agent",
      context.agent,
    );
  if (retry) args.push("--retry");
  if (document !== undefined) args.push("--document", JSON.stringify(document));
  if (["core-review", "review"].includes(action)) {
    if (context.agent !== "dsp-reviewer")
      throw new Error("Independent Reviewer required");
    args.push("--reviewer-session", context.sessionID);
    if (evidenceReceipt) args.push("--evidence-receipt", evidenceReceipt);
  }
  if (expected !== undefined)
    args.push(
      "--expect-ir-id",
      expected.irID,
      "--expect-experiment-id",
      expected.experimentID,
      "--expect-review-id",
      expected.reviewID,
    );
  const child = spawnPython(
    args,
    {
      cwd: worktree,
      env: { ...process.env, PYTHONPATH: path.join(worktree, "src") },
      stdout: "pipe",
      stderr: "pipe",
    },
    context.abort,
  );
  const [stdout, stderr, code] = await Promise.all([
    new Response(child.stdout).text(),
    new Response(child.stderr).text(),
    child.exited,
  ]);
  if (code !== 0)
    throw new Error(stderr.trim() || `gra-dsp-experiment exited with ${code}`);
  const result = JSON.parse(stdout);
  if (result.task_id !== undefined && result.task_id !== taskID) {
    throw new Error("DSP experiment result belongs to another task");
  }
  return JSON.stringify(result);
}

export const core_submit = jsonTool("gnu-radio-dsp-experiment_core_submit", {
  description:
    "Select DSP computation nodes from the cleared original IR. The tool projects the exact core and records it for complete experiment design and review; it does not create simulation input or GRC.",

  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    return invoke(
      "core-submit",
      context,
      state.taskID,
      state.stateDir,
      args.document,
    );
  },
});

export const core_context = jsonTool("gnu-radio-dsp-experiment_core_context", {
  description:
    "Read complete compact core-stage evidence. Large immutable objects are referenced only if needed for the output budget.",

  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    return readContext(state.taskID, "core", context);
  },
});

export const core_review = jsonTool("gnu-radio-dsp-experiment_core_review", {
  description:
    "Reviewer optionally records an independent decision on DSP core selection and boundary coverage. Complete experiment review always checks these facts.",

  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    return invoke(
      "core-review",
      context,
      state.taskID,
      state.stateDir,
      args.document,
      undefined,
      args.evidence_receipt,
    );
  },
});

export const core_status = jsonTool("gnu-radio-dsp-experiment_core_status", {
  description:
    "Planner verifies the persisted DSP core selection and independent core-review decision.",

  async execute(_args, context) {
    const state = stateForSession(context.worktree, context.sessionID);
    return readContext(state.taskID, "core", context);
  },
});

function expectation(args: {
  expected_ir_id: string;
  expected_experiment_id: string;
  expected_review_id: string;
}) {
  return {
    irID: args.expected_ir_id,
    experimentID: args.expected_experiment_id,
    reviewID: args.expected_review_id,
  };
}

export const submit = jsonTool("gnu-radio-dsp-experiment_submit", {
  description:
    "Bind an independently approved DSP core to sourced facts, generated fixtures, simulation adapters, Analyst-defined measurement Python/output types, and frozen typed predictions. Reviewer must approve the entire method before execution. External IQ is not a simulation fixture; no GRC is generated.",

  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    return invoke(
      "submit",
      context,
      state.taskID,
      state.stateDir,
      args.document,
    );
  },
});

export const context = jsonTool("gnu-radio-dsp-experiment_context", {
  description:
    "Read compact experiment-stage evidence with the full method and predictions, or required immutable references when oversized.",

  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    return readContext(state.taskID, "experiment", context);
  },
});

export const review = jsonTool("gnu-radio-dsp-experiment_review", {
  description:
    "Reviewer records the separate simulation-plan review of input provenance, fixture relevance, adapters, and pre-run predictions against an already approved DSP core. Only approved verdict opens simulation.",

  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    return invoke(
      "review",
      context,
      state.taskID,
      state.stateDir,
      args.document,
      undefined,
      args.evidence_receipt,
    );
  },
});

export const status = jsonTool("gnu-radio-dsp-experiment_status", {
  description:
    "Planner reads the current DSP experiment and independent review from its own task state.",

  async execute(_args, context) {
    const state = stateForSession(context.worktree, context.sessionID);
    return readContext(state.taskID, "experiment", context);
  },
});

export const generate = jsonTool("gnu-radio-dsp-experiment_generate", {
  description:
    "After independent approval, generate only the headless DSP simulation GRC, not the original full graph.",

  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    return invoke(
      "generate",
      context,
      state.taskID,
      state.stateDir,
      undefined,
      expectation(args),
    );
  },
});

export const compile = jsonTool("gnu-radio-dsp-experiment_compile", {
  description:
    "Compile approved DSP simulation GRC directly on the host with time and resource limits; retain Python and diagnostic evidence. This is not a network or filesystem sandbox.",

  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    return invoke(
      "compile",
      context,
      state.taskID,
      state.stateDir,
      undefined,
      expectation(args),
      undefined,
      args.retry ?? false,
    );
  },
});

export const compile_get = jsonTool("gnu-radio-dsp-experiment_compile_get", {
  description:
    "Planner verifies persisted DSP compilation report and Python hash.",

  async execute(_args, context) {
    const state = stateForSession(context.worktree, context.sessionID);
    return invoke("compile-get", context, state.taskID, state.stateDir);
  },
});

export const run = jsonTool("gnu-radio-dsp-experiment_run", {
  description:
    "Run approved compiled DSP experiment directly on the host with deterministic inputs and compare outputs to frozen Analyst predictions. No network or filesystem sandbox is provided.",

  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    return invoke(
      "run",
      context,
      state.taskID,
      state.stateDir,
      undefined,
      expectation(args),
      undefined,
      args.retry ?? false,
    );
  },
});

export const run_get = jsonTool("gnu-radio-dsp-experiment_run_get", {
  description:
    "Planner verifies persisted DSP simulation report, prediction checks, input, output, and runtime log hashes.",

  async execute(_args, context) {
    const state = stateForSession(context.worktree, context.sessionID);
    return invoke("run-get", context, state.taskID, state.stateDir);
  },
});

export const finalize = jsonTool("gnu-radio-dsp-experiment_finalize", {
  description:
    "Only after DSP predictions pass, generate and compile original approved full IR; return GRC/Python delivery or compiler fault.",

  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    return invoke(
      "finalize",
      context,
      state.taskID,
      state.stateDir,
      undefined,
      expectation(args),
      undefined,
      args.retry ?? false,
    );
  },
});

export const report = jsonTool("gnu-radio-dsp-experiment_report", {
  description:
    "Persist Analyst attribution/release with verified evidence IDs. Omit prediction_results: the host attaches exact prediction_checks from simulation_report_id.",

  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    return invoke(
      "report",
      context,
      state.taskID,
      state.stateDir,
      args.document,
    );
  },
});

export const analysis_get = jsonTool("gnu-radio-dsp-experiment_analysis_get", {
  description:
    "Planner verifies the current persisted Analyst attribution and its linked evidence before routing a fault or release.",

  async execute(_args, context) {
    const state = stateForSession(context.worktree, context.sessionID);
    return invoke("analysis-get", context, state.taskID, state.stateDir);
  },
});

export const execute = jsonTool("gnu-radio-dsp-experiment_execute", {
  description: "Execute an approved experiment: generate, compile, simulate, and compile the original only after predictions pass. Stops at the first failure; Analyst must still submit independent attribution or release. retry explicitly starts a new failed-stage attempt while preserving history.",
  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    return invoke("execute", context, state.taskID, state.stateDir,
      undefined, expectation(args), undefined, args.retry ?? false);
  },
});
