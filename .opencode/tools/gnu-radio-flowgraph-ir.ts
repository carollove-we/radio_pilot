import path from "node:path"
import { tool } from "@opencode-ai/plugin"
import flowgraphSchema from "../../src/gnu_radio_artifact_schema/schemas/flowgraph-ir-v1.schema.json"

import { zodFromJsonSchema } from "../lib/json-schema"

export const emit = tool({
  description:
    "Record the Planner's complete formal GNU Radio flowgraph IR. Deterministic checks cover schema, catalog references, typed bindings, ports, and obvious type compatibility; DSP correctness and simulation remain unverified.",
  args: {
    document: zodFromJsonSchema(flowgraphSchema).describe(
      "Complete formal flowgraph object using schema_version flowgraph-ir/v1",
    ),
  },
  async execute(args, context) {
    const child = Bun.spawn(
      [
        "/usr/bin/python3",
        "-m",
        "gnu_radio_flowgraph_ir",
        "--document",
        JSON.stringify(args.document),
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
    )
    const [stdout, stderr, exitCode] = await Promise.all([
      new Response(child.stdout).text(),
      new Response(child.stderr).text(),
      child.exited,
    ])
    if (exitCode !== 0) {
      throw new Error(stderr.trim() || `gra-flowgraph-ir exited with ${exitCode}`)
    }
    return stdout.trim()
  },
})
