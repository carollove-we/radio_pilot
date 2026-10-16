import { jsonTool } from "../lib/json-schema";
import path from "node:path";
import { spawnPython } from "../lib/agent-process";

import { stateForSession } from "../lib/task-state";

export const generate = jsonTool("gnu-radio-grc_generate", {
  description:
    "Resolve this task's Reviewer clearance through immutable IR and Review history, then generate and round-trip-check a .grc file. Select qt_gui when the IR has qtgui_* blocks, otherwise no_gui. Does not compile, render a GUI, run, or access hardware.",

  async execute(_args, context) {
    const state = stateForSession(context.worktree, context.sessionID);
    const child = spawnPython(
      [
        path.join(context.worktree, ".venv/bin/python"),
        "-m",
        "gnu_radio_grc",
        "--state-dir",
        state.stateDir,
        "--task-id",
        state.taskID,
      ],
      {
        cwd: context.worktree,
        env: {
          ...process.env,
          PYTHONPATH: path.join(context.worktree, "src"),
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
      throw new Error(stderr.trim() || `gra-grc exited with ${exitCode}`);
    }
    const receipt = JSON.parse(stdout);
    if (receipt.task_id !== state.taskID) {
      throw new Error(
        "GRC receipt task ID does not match the current conversation",
      );
    }
    return JSON.stringify(receipt, null, 2);
  },
});
