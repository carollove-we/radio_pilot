import path from "node:path";
import type { ToolContext } from "@opencode-ai/plugin";
import { spawnPython } from "./agent-process";
import { stateForTaskID } from "./task-state";

export async function readContext(
  taskID: string,
  scope: string | undefined,
  context: ToolContext,
  contextID?: string,
  cursor?: string,
  artifactID?: string,
  reread?: boolean,
  extra: string[] = [],
): Promise<string> {
  const state = stateForTaskID(context.worktree, taskID);
  const args = [
    path.join(context.worktree, ".venv/bin/python"),
    "-m",
    "gnu_radio_review.evidence",
    "--state-dir",
    state.stateDir,
    "--session-id",
    context.sessionID,
    "--agent",
    context.agent,
  ];
  if (scope) args.splice(args.indexOf("--session-id"), 0, "--scope", scope);
  if (contextID) args.push("--context-id", contextID);
  if (cursor) args.push("--cursor", cursor);
  if (artifactID) args.push("--artifact-id", artifactID);
  if (reread) args.push("--reread");
  args.push(...extra);
  const child = spawnPython(
    args,
    {
      cwd: context.worktree,
      env: { ...process.env, PYTHONPATH: path.join(context.worktree, "src") },
      stdout: "pipe",
      stderr: "pipe",
    },
    context.abort,
  );
  const [stdout, stderr, code] = await Promise.all([
    new Response(child.stdout).text(),
    new Response(child.stderr).text(),
    child.exited,
  ]);
  if (code !== 0) throw new Error(stderr.trim() || "Context reader failed");
  if (JSON.parse(stdout).task_id !== taskID)
    throw new Error("Context belongs to another task");
  return stdout.trim();
}
