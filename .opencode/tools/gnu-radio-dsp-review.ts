import path from "node:path"
import { tool } from "@opencode-ai/plugin"
import reviewSchema from "../../src/gnu_radio_artifact_schema/schemas/dsp-review-v1.schema.json"

import { zodFromJsonSchema } from "../lib/json-schema"
import {
  stateForSession,
  stateForTaskID,
  taskIDPattern,
  type TaskState,
} from "../lib/task-state"

async function refreshEnvironment(worktree: string): Promise<void> {
  const child = Bun.spawn(
    [
      path.join(worktree, ".venv/bin/python"), "-m", "gnu_radio_environment", "scan",
      "--output", path.join(worktree, ".cache/gnu-radio-environment/snapshot.json"),
    ],
    {
      cwd: worktree,
      env: { ...process.env, PYTHONPATH: path.join(worktree, "src") },
      stdout: "pipe",
      stderr: "pipe",
    },
  )
  const [, stderr, exitCode] = await Promise.all([
    new Response(child.stdout).text(),
    new Response(child.stderr).text(),
    child.exited,
  ])
  if (exitCode !== 0) {
    throw new Error(stderr.trim() || `fresh environment scan exited with ${exitCode}`)
  }
}

async function runReviewTool(
  args: string[],
  worktree: string,
  state: TaskState,
  attachTaskMetadata = true,
): Promise<string> {
  const child = Bun.spawn(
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
  )
  const [stdout, stderr, exitCode] = await Promise.all([
    new Response(child.stdout).text(),
    new Response(child.stderr).text(),
    child.exited,
  ])
  if (exitCode !== 0) {
    throw new Error(stderr.trim() || `gra-review exited with ${exitCode}`)
  }
  if (!attachTaskMetadata) return stdout.trim()
  const receipt = JSON.parse(stdout)
  return JSON.stringify({ ...receipt, task_id: state.taskID }, null, 2)
}

const taskIDArgument = tool.schema
  .string()
  .regex(taskIDPattern)
  .describe("Task id supplied by the Planner when it launched this Reviewer")

export const context = tool({
  description:
    "Load one Planner-supplied task_id's formal flowgraph IR, selected block descriptions, and environment snapshot for independent DSP review. Fails if evidence is stale or modified.",
  args: { task_id: taskIDArgument },
  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id)
    await refreshEnvironment(context.worktree)
    return runReviewTool(["context"], context.worktree, state)
  },
})

export const status = tool({
  description:
    "Tell the Planner whether the current flowgraph and snapshot state needs independent review. Reuses an existing review when the state is unchanged.",
  args: {},
  async execute(_args, context) {
    const state = stateForSession(context.worktree, context.sessionID)
    await refreshEnvironment(context.worktree)
    return runReviewTool(["status"], context.worktree, state)
  },
})

export const get = tool({
  description:
    "Return the provenance-bound review for the current flowgraph state and, when plausible, the thin reviewer-clearance manifest path.",
  args: {},
  async execute(_args, context) {
    const state = stateForSession(context.worktree, context.sessionID)
    await refreshEnvironment(context.worktree)
    return runReviewTool(["get"], context.worktree, state)
  },
})

export const resolve = tool({
  description:
    "Resolve the current thin reviewer clearance through immutable flowgraph and review history, recheck all identities, and return the exact formal flowgraph IR authorized for the next stage.",
  args: {},
  async execute(_args, context) {
    const state = stateForSession(context.worktree, context.sessionID)
    await refreshEnvironment(context.worktree)
    return runReviewTool(["resolve"], context.worktree, state, false)
  },
})

export const submit = tool({
  description:
    "Record one provenance-bound dsp-review/v1 advisory report in the Planner-supplied task_id. This does not validate DSP correctness, compilation, simulation, or runtime behavior.",
  args: {
    task_id: taskIDArgument,
    document: zodFromJsonSchema(reviewSchema).describe("Complete dsp-review/v1 object"),
  },
  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id)
    await refreshEnvironment(context.worktree)
    return runReviewTool(
      ["submit", "--document", JSON.stringify(args.document)],
      context.worktree,
      state,
    )
  },
})
