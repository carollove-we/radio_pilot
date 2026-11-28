import { jsonTool } from "../lib/json-schema";
import path from "node:path";
import { spawnPython } from "../lib/agent-process";

import { stateForSession } from "../lib/task-state";

export const emit = jsonTool("gnu-radio-flowgraph-ir_emit", {
  description:
    "Record the Planner's complete formal GNU Radio flowgraph IR. Deterministic checks cover schema, catalog references, typed bindings, ports, and obvious type compatibility; DSP correctness and simulation remain unverified. For any catalog block parameter with non-empty options (enum/raw, e.g., type, waveform, filter_source), use kind='catalog_symbol' with the exact option string rather than kind='literal'.",

  async execute(args, context) {
    const state = stateForSession(context.worktree, context.sessionID);
    const child = spawnPython(
      [
        path.join(context.worktree, ".venv/bin/python"),
        "-m",
        "gnu_radio_flowgraph_ir",
        "--receipt",
        "--state-dir",
        state.stateDir,
        ...(args.expected_epoch === undefined ? [] : ["--expected-epoch", String(args.expected_epoch)]),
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
      args.document,
    );
    const [stdout, stderr, exitCode] = await Promise.all([
      new Response(child.stdout).text(),
      new Response(child.stderr).text(),
      child.exited,
    ]);
    if (exitCode !== 0) {
      throw new Error(
        stderr.trim() || `gra-flowgraph-ir exited with ${exitCode}`,
      );
    }
    const receipt = JSON.parse(stdout);
    return JSON.stringify({ ...receipt, task_id: state.taskID });
  },
});
