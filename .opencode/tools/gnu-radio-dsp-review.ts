import { jsonTool } from "../lib/json-schema";
import path from "node:path";
import type { ToolContext } from "@opencode-ai/plugin";
import { spawnPython } from "../lib/agent-process";

import {
  stateForTaskID,
  type TaskState,
} from "../lib/task-state";

async function runReviewTool(
  args: string[],
  context: ToolContext,
  state: TaskState,
  document?: object,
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
    document,
  );
  const [stdout, stderr, exitCode] = await Promise.all([
    new Response(child.stdout).text(),
    new Response(child.stderr).text(),
    child.exited,
  ]);
  if (exitCode !== 0) {
    throw new Error(stderr.trim() || `gra-review exited with ${exitCode}`);
  }
  const receipt = JSON.parse(stdout);
  return JSON.stringify({ ...receipt, task_id: state.taskID });
}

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
    "Record a dsp-review/v1 advisory report for the assigned task. With evidence_receipt the host verifies the current evidence and fills task_spec_id, active_ir_epoch and review_state_id. The verdict cannot establish DSP correctness or execution success.",

  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    if (context.agent !== "dsp-reviewer")
      throw new Error("Independent Reviewer required");
    return runReviewTool(
      [
        "submit",
        "--receipt",
        "--reviewer-session",
        context.sessionID,
        ...(args.evidence_receipt
          ? ["--evidence-receipt", args.evidence_receipt]
          : []),
      ],
      context,
      state,
      args.document,
    );
  },
});
