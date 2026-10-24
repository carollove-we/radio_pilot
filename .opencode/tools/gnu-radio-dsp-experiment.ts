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
  mutation?: { expected_epoch: number; expected_experiment_id: string | null },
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
  if (mutation) args.push("--expected-epoch", String(mutation.expected_epoch),
    "--expected-current-experiment-id", mutation.expected_experiment_id ?? "");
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
    "Submit one dsp-experiment/v3 with the complete hardware-free simulation_flowgraph, sourced requirements, generated fixtures, measurement code and frozen predictions. No core submission is used. Reviewer must approve the entire method before execution. External IQ is not a simulation fixture; no GRC is generated.",

  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    return invoke(
      "submit",
      context,
      state.taskID,
      state.stateDir,
      args.document,
      undefined,
      undefined,
      false,
      args,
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
    "Reviewer records the separate simulation-plan review of input provenance, fixture relevance, adapters, and pre-run predictions against the current design requirements and approved original graph. Only approved verdict opens simulation.",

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
  description:
    "Execute an approved experiment: generate, compile, simulate, and compile the original only after predictions pass. Stops at the first failure; Analyst must still submit independent attribution or release. retry explicitly starts a new failed-stage attempt while preserving history.",
  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    return invoke(
      "execute",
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
