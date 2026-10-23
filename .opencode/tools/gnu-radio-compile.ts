import { jsonTool } from "../lib/json-schema";
import path from "node:path";
import type { ToolContext } from "@opencode-ai/plugin";
import { spawnPython } from "../lib/agent-process";

import { stateForSession, stateForTaskID } from "../lib/task-state";

async function invoke(
  action: "run" | "get",
  context: ToolContext,
  taskID: string,
  stateDir: string,
) {
  const worktree = context.worktree;
  const child = spawnPython(
    [
      path.join(worktree, ".venv/bin/python"),
      "-m",
      "gnu_radio_compile",
      action,
      "--state-dir",
      stateDir,
      "--task-id",
      taskID,
      ...(action === "get"
        ? [
            "--reader-session",
            context.sessionID,
            "--reader-agent",
            context.agent,
          ]
        : []),
    ],
    {
      cwd: worktree,
      env: { ...process.env, PYTHONPATH: path.join(worktree, "src") },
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
  if (exitCode !== 0)
    throw new Error(stderr.trim() || `gra-compile exited with ${exitCode}`);
  const report = JSON.parse(stdout);
  if (report.task_id !== taskID)
    throw new Error("compile report belongs to another task");
  return JSON.stringify(report, null, 2);
}

export const run = jsonTool("gnu-radio-compile_run", {
  description:
    "Compile the exact reviewer-cleared GRC in an isolated, network-free environment. Persist compiler outcome, log and generated Python hash; do not execute Python or use hardware.",

  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    return invoke("run", context, state.taskID, state.stateDir);
  },
});

export const get = jsonTool("gnu-radio-compile_get", {
  description:
    "Re-read and authenticate the persisted compile report, clearance/GRC binding, compiler log and generated Python hash.",

  async execute(_args, context) {
    const state = stateForSession(context.worktree, context.sessionID);
    return invoke("get", context, state.taskID, state.stateDir);
  },
});
