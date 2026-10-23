import { createHash } from "node:crypto";
import path from "node:path";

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
  return stateForTaskID(worktree, taskIDForSession(sessionID));
}
