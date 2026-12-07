import path from "node:path";
import { jsonTool } from "../lib/json-schema";
import { stateForToolSession } from "../lib/task-state";
import { spawnPython } from "../lib/agent-process";

async function control(action: string, args: any, context: any) {
  const state = stateForToolSession(context.worktree, context.sessionID);
  if (args.task_id !== state.taskID)
    throw new Error("Task does not belong to this session");
  const { task_id, ...document } = args;
  const design = action.startsWith("design-");
  const child = spawnPython(
    [
      path.join(context.worktree, ".venv/bin/python"),
      "-m",
      design ? "gnu_radio_review.designs" : "gnu_radio_review.workflow_control",
      design ? action.slice(7) : action,
      "--state-dir",
      state.stateDir,
    ],
    {
      cwd: context.worktree,
      env: { ...process.env, PYTHONPATH: path.join(context.worktree, "src") },
      stdin: "pipe",
      stdout: "pipe",
      stderr: "pipe",
    },
    context.abort,
  );
  child.stdin.write(JSON.stringify(document));
  child.stdin.end();
  const [stdout, stderr, code] = await Promise.all([
    new Response(child.stdout).text(),
    new Response(child.stderr).text(),
    child.exited,
  ]);
  if (code !== 0) throw new Error(stderr.trim());
  return stdout;
}
export const status = jsonTool("gnu-radio-workflow_status", {
  description:
    "Read current versions, artifacts, approvals, blockers and advisory next action. Does not grant execution permission.",
  execute: (args, context) => control("status", args, context),
});
export const design_create = jsonTool("gnu-radio-workflow_design_create", {
  description:
    "Initialize the conversation's sole design on its first flowgraph request. Revise the existing design through design_requirements. Use a new conversation for a separate design. Summarize context into a concise summary and complete structured requirements. Copy exact source objects from question results or context_read's available_requirement_sources; clarification refs include the zero-based question index. Unrelated questions stay in conversation. Returns the new artifact task ID. No requirements are inherited.",
  execute: (args, context) => control("design-create", args, context),
});
export const design_requirements = jsonTool(
  "gnu-radio-workflow_design_requirements",
  {
    description:
      "Publish the Planner's summarized current handoff: summary plus the ENTIRE effective requirement set. Copy source objects from question results or context_read's available_requirement_sources; clarification refs include the zero-based question index. Use current expected_epoch. Retain still-effective items, remove retired values and unrelated questions. Only the latest snapshot is stored; changing it invalidates approvals.",
    execute: (args, context) => control("design-requirements", args, context),
  },
);
export const resume = jsonTool("gnu-radio-workflow_resume", {
  description:
    "Verify the current blocker, epoch, dependencies and approvals. Returns resumable, needs_review or blocked without executing the experiment.",
  execute: (args, context) => control("resume", args, context),
});
