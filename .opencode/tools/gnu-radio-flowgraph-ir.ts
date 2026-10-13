import path from "node:path";
import { tool } from "@opencode-ai/plugin";
import { spawnPython } from "../lib/agent-process";
import flowgraphSchema from "../../src/gnu_radio_artifact_schema/schemas/flowgraph-ir-v1.schema.json";

import { zodFromJsonSchema } from "../lib/json-schema";
import { stateForSession } from "../lib/task-state";

export const emit = tool({
  description:
    "Record the Planner's complete formal GNU Radio flowgraph IR. Deterministic checks cover schema, catalog references, typed bindings, ports, and obvious type compatibility; DSP correctness and simulation remain unverified.",
  args: {
    document: zodFromJsonSchema(flowgraphSchema).describe(
      "Complete formal flowgraph object using schema_version flowgraph-ir/v1",
    ),
  },
  async execute(args, context) {
    const state = stateForSession(context.worktree, context.sessionID);
    const child = spawnPython(
      [
        path.join(context.worktree, ".venv/bin/python"),
        "-m",
        "gnu_radio_flowgraph_ir",
        "--document",
        JSON.stringify(args.document),
        "--state-dir",
        state.stateDir,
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
      throw new Error(
        stderr.trim() || `gra-flowgraph-ir exited with ${exitCode}`,
      );
    }
    const receipt = JSON.parse(stdout);
    return JSON.stringify({ ...receipt, task_id: state.taskID }, null, 2);
  },
});
