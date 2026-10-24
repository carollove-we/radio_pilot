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
export const design_list = jsonTool("gnu-radio-workflow_design_list", {
  description:
    "List independent designs in this conversation and the active design ID. Does not create requirements.",
  execute: (args, context) => control("design-list", args, context),
});
export const design_create = jsonTool("gnu-radio-workflow_design_create", {
  description:
    "Create an independent design only for a user-requested new design. Summarize context into a concise summary and complete structured requirements with trusted source references; unrelated questions stay in conversation. Returns the new artifact task ID. No requirements are inherited.",
  execute: (args, context) => control("design-create", args, context),
});
export const design_select = jsonTool("gnu-radio-workflow_design_select", {
  description:
    "Select an existing design for further design work. Merely explaining a past design does not require switching. Use the current active design ID for concurrency checking.",
  execute: (args, context) => control("design-select", args, context),
});
export const design_requirements = jsonTool(
  "gnu-radio-workflow_design_requirements",
  {
    description:
      "Publish the Planner's summarized current handoff: summary plus the ENTIRE effective requirement set with trusted source references. Use current expected_epoch. Retain still-effective items, remove retired values and unrelated questions. Only the latest snapshot is stored; changing it invalidates approvals.",
    execute: (args, context) => control("design-requirements", args, context),
  },
);
export const update_requirements = jsonTool(
  "gnu-radio-workflow_update_requirements",
  {
    description:
      "Explicitly revise requirements using trusted user message IDs or question answer refs (message_id:call_id). No authored requirement prose is accepted. Superseded sources remain in history. Use expected current TaskSpec ID.",
    execute: (args, context) => control("update-requirements", args, context),
  },
);
export const resume = jsonTool("gnu-radio-workflow_resume", {
  description:
    "Verify the current blocker, versions, actual dependencies and approvals once. Returns resumable, needs_review or blocked; never executes or changes frozen predictions.",
  execute: (args, context) => control("resume", args, context),
});
