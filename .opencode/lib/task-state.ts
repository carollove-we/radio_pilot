import { createHash } from "node:crypto";
import path from "node:path";
import { existsSync, readFileSync } from "node:fs";

export const taskIDPattern = /^task-[0-9a-f]{16}$/;

export type TaskState = {
  taskID: string;
  stateDir: string;
};

// Filled only by the host after checking the real OpenCode parent chain.
const sessionStates = new Map<string, TaskState>();
export function bindSessionState(session: string, state: TaskState) {
  sessionStates.set(session, state);
}
export function stateForToolSession(
  worktree: string,
  session: string,
): TaskState {
  return sessionStates.get(session) ?? stateForSession(worktree, session);
}

export function taskIDForSession(sessionID: string): string {
  const digest = createHash("sha256")
    .update(sessionID, "utf8")
    .digest("hex")
    .slice(0, 16);
  return `task-${digest}`;
}

export function stateForTaskID(worktree: string, taskID: string): TaskState {
  if (!taskIDPattern.test(taskID)) {
    throw new Error(`invalid GNU Radio task id: ${taskID}`);
  }
  return {
    taskID,
    stateDir: path.join(worktree, ".cache", "gnu-radio-agent", "runs", taskID),
  };
}

export function stateForSession(
  worktree: string,
  sessionID: string,
): TaskState {
  return sessionStates.get(sessionID) ?? activeState(worktree, sessionID);
}

export function activeState(
  worktree: string,
  rootSessionID: string,
): TaskState {
  const root = stateForTaskID(worktree, taskIDForSession(rootSessionID));
  const binding = path.join(root.stateDir, "design-binding.json");
  const historical = path.join(root.stateDir, "designs.json");
  let id: string;
  if (existsSync(binding)) {
    id = JSON.parse(readFileSync(binding, "utf8")).design_id;
  } else if (existsSync(historical)) {
    const catalog = JSON.parse(readFileSync(historical, "utf8"));
    if (catalog.active_design_id === null) return root;
    id = catalog.active_design_id;
    if (
      catalog.conversation_id !== root.taskID ||
      !catalog.designs.some((design: { design_id: string }) => design.design_id === id)
    )
      throw new Error("Invalid historical design binding");
  } else {
    return root;
  }
  const state = stateForTaskID(worktree, id);
  const metadata = JSON.parse(readFileSync(path.join(state.stateDir, "design.json"), "utf8"));
  if (metadata.design_id !== id || metadata.conversation_id !== root.taskID)
    throw new Error("Design does not belong to this conversation");
  return state;
}
