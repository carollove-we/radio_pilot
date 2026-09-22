import path from "node:path"
import { tool } from "@opencode-ai/plugin"
import reviewSchema from "../../src/gnu_radio_artifact_schema/schemas/dsp-review-v1.schema.json"

import { zodFromJsonSchema } from "../lib/json-schema"

async function runReviewTool(args: string[], worktree: string): Promise<string> {
  const child = Bun.spawn(
    ["/usr/bin/python3", "-m", "gnu_radio_review", ...args],
    {
      cwd: worktree,
      env: {
        ...process.env,
        PYTHONPATH: path.join(worktree, "src"),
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
    throw new Error(stderr.trim() || `gra-review exited with ${exitCode}`)
  }
  return stdout.trim()
}

export const context = tool({
  description:
    "Load the current formal flowgraph IR, selected block descriptions, and environment snapshot for independent DSP review. Fails if the flowgraph was changed or is bound to stale evidence.",
  args: {},
  async execute(_args, context) {
    return runReviewTool(["context"], context.worktree)
  },
})

export const status = tool({
  description:
    "Tell the Planner whether the current flowgraph and snapshot state needs independent review. Reuses an existing review when the state is unchanged.",
  args: {},
  async execute(_args, context) {
    return runReviewTool(["status"], context.worktree)
  },
})

export const get = tool({
  description:
    "Return the provenance-bound review for the current flowgraph state and, when plausible, the thin reviewer-clearance manifest path.",
  args: {},
  async execute(_args, context) {
    return runReviewTool(["get"], context.worktree)
  },
})

export const resolve = tool({
  description:
    "Resolve the current thin reviewer clearance through immutable flowgraph and review history, recheck all identities, and return the exact formal flowgraph IR authorized for the next stage.",
  args: {},
  async execute(_args, context) {
    return runReviewTool(["resolve"], context.worktree)
  },
})

export const submit = tool({
  description:
    "Record one provenance-bound dsp-review/v1 advisory report. This does not validate DSP correctness, compilation, simulation, or runtime behavior.",
  args: {
    document: zodFromJsonSchema(reviewSchema).describe("Complete dsp-review/v1 object"),
  },
  async execute(args, context) {
    return runReviewTool(["submit", "--document", JSON.stringify(args.document)], context.worktree)
  },
})
