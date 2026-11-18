import { afterEach, expect, it, vi } from "vitest";
import { get, run, stop } from "../../.opencode/tools/gnu-radio-runner";

const task_id = "task-1234567890abcdef";
const run_id = "execution-1234567890abcdef";
const context = {
  worktree: new URL("../..", import.meta.url).pathname,
  sessionID: "runner-test",
  agent: "gnu-radio-block-planner",
  abort: new AbortController().signal,
} as any;

afterEach(() => vi.unstubAllGlobals());

it("requires the specific run ID before sending a Stop request", async () => {
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  await expect(stop.execute({ task_id } as never, context)).rejects.toThrow("TOOL_ARGUMENTS_INVALID");
  expect(fetch).not.toHaveBeenCalled();
});

it("queries an existing run with its conversation identity without launching again", async () => {
  const fetch = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ status: "finished", run_id }) });
  vi.stubGlobal("fetch", fetch);
  await get.execute({ task_id, run_id } as never, context);
  expect(fetch).toHaveBeenCalledOnce();
  const [url, options] = fetch.mock.calls[0];
  expect(url.pathname).toBe(`/api/tasks/${task_id}/agent/run`);
  expect(JSON.parse(options.body)).toEqual({ action: "get", run_id, session_id: "runner-test" });
});

it("prevents changing waiting and completion policies after approval", async () => {
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  for (const field of ["duration_seconds", "wait_policy", "completion_policy"]) {
    await expect(run.execute({ task_id, action: "run", confirmation_id: "run-" + "a".repeat(32),
      [field]: field === "duration_seconds" ? 1 : field === "wait_policy" ? "wait" : "eof",
    } as never, context)).rejects.toThrow("TOOL_ARGUMENTS_INVALID");
  }
  expect(fetch).not.toHaveBeenCalled();
});
