import { jsonTool } from "../lib/json-schema";
import path from "node:path";
import type { ToolContext } from "@opencode-ai/plugin";
import { spawnPython } from "../lib/agent-process";
import { readContext } from "../lib/context-reader";

import {
  stateForSession,
  stateForTaskID,
  type TaskState,
} from "../lib/task-state";

async function runReviewTool(
  args: string[],
  context: ToolContext,
  state: TaskState,
  attachTaskMetadata = true,
): Promise<string> {
  const worktree = context.worktree;
  const child = spawnPython(
    [
      path.join(worktree, ".venv/bin/python"),
      "-m",
      "gnu_radio_review",
      ...args,
      "--state-dir",
      state.stateDir,
    ],
    {
      cwd: worktree,
      env: {
        ...process.env,
        PYTHONPATH: path.join(worktree, "src"),
      },
      stdout: "pipe",
      stderr: "pipe",
    },
    context.abort,
  );
  const [stdout, stderr, exitCode] = await Promise.all([
    new Response(child.stdout).text(),
    new Response(child.stderr).text(),
    child.exited,
  ]);
  if (exitCode !== 0) {
    throw new Error(stderr.trim() || `gra-review exited with ${exitCode}`);
  }
  if (!attachTaskMetadata) return stdout.trim();
  const receipt = JSON.parse(stdout);
  return JSON.stringify({ ...receipt, task_id: state.taskID });
}

export const context = jsonTool("gnu-radio-dsp-review_context", {
  description:
    "Read the current original stage evidence through gnu-radio-context_read. Environment refresh is a separate explicit operation.",

  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    return readContext(state.taskID, "original", context);
  },
});

export const status = jsonTool("gnu-radio-dsp-review_status", {
  description:
    "Tell the Planner whether the current flowgraph and snapshot state needs independent review. Reuses an existing review when the state is unchanged.",

  async execute(_args, context) {
    const state = stateForSession(context.worktree, context.sessionID);
    return readContext(state.taskID, "task", context);
  },
});

export const get = jsonTool("gnu-radio-dsp-review_get", {
  description:
    "Read the current persisted workflow decision and provenance through the shared task reader.",

  async execute(_args, context) {
    const state = stateForSession(context.worktree, context.sessionID);
    return readContext(state.taskID, "task", context);
  },
});

export const resolve = jsonTool("gnu-radio-dsp-review_resolve", {
  description:
    "Read current original evidence through the shared version-bound context reader. Execution tools separately verify clearance histories.",

  async execute(_args, context) {
    const state = stateForSession(context.worktree, context.sessionID);
    return readContext(state.taskID, "original", context);
  },
});

export const compare_environment = jsonTool("gnu-radio-dsp-review_compare_environment", {
  description:
    "Original Review only. Compare a fresh, temporary observation with the assigned IR's frozen environment. Returns environment IDs, changed fields, and bound device findings without publishing a snapshot.",

  async execute(args, context) {
    return runReviewTool(
      ["compare-environment", "--context-id", args.context_id],
      context,
      stateForTaskID(context.worktree, args.task_id),
    );
  },
});

export const submit = jsonTool("gnu-radio-dsp-review_submit", {
  description:
    "Record one provenance-bound dsp-review/v1 advisory report in the Planner-supplied task_id. This does not validate DSP correctness, compilation, simulation, or runtime behavior.",

  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    if (context.agent !== "dsp-reviewer")
      throw new Error("Independent Reviewer required");
    return runReviewTool(
      [
        "submit",
        "--document",
        JSON.stringify(args.document),
        "--reviewer-session",
        context.sessionID,
        ...(args.evidence_receipt
          ? ["--evidence-receipt", args.evidence_receipt]
          : []),
      ],
      context,
      state,
    );
  },
});
