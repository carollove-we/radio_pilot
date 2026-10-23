import { afterEach, expect, it, vi } from "vitest";
import { read } from "../../.opencode/tools/gnu-radio-context";
import {
  core_review,
  review,
} from "../../.opencode/tools/gnu-radio-dsp-experiment";
import { submit } from "../../.opencode/tools/gnu-radio-dsp-review";

afterEach(() => vi.unstubAllGlobals());

const taskID = "task-1234567890abcdef";
function context(agent = "dsp-reviewer") {
  return {
    agent,
    sessionID: "actual-host-child-session",
    messageID: "message",
    worktree: "/project",
    directory: "/project",
    abort: new AbortController().signal,
    metadata: vi.fn(),
    ask: vi.fn(),
  };
}

it("passes host identity and paging arguments to one supervised reader", async () => {
  const output = JSON.stringify({ task_id: taskID, complete: false });
  const spawn = vi.fn((_command, _options) => ({
    stdout: new Response(output).body,
    stderr: new Response("").body,
    exited: Promise.resolve(0),
    kill: vi.fn(),
  }));
  vi.stubGlobal("Bun", { spawn });
  const result = await read.execute(
    { task_id: taskID, scope: "task", context_id: "version", cursor: "next" },
    context(),
  );
  expect(JSON.parse(result)).toEqual(JSON.parse(output));
  const command = spawn.mock.calls[0][0];
  expect(command).toContain("gnu_radio_web.agent_process");
  expect(command.slice(command.indexOf("--session-id"))).toEqual([
    "--session-id",
    "actual-host-child-session",
    "--agent",
    "dsp-reviewer",
    "--context-id",
    "version",
    "--cursor",
    "next",
  ]);
});

it("rejects independent review submissions by the Planner before starting Python", async () => {
  const spawn = vi.fn();
  vi.stubGlobal("Bun", { spawn });
  for (const definition of [core_review, review, submit]) {
    await expect(
      definition.execute(
        { task_id: taskID, document: {} },
        context("gnu-radio-block-planner"),
      ),
    ).rejects.toThrow("Independent Reviewer required");
  }
  expect(spawn).not.toHaveBeenCalled();
});

it("routes context and status aliases through the reader without an environment refresh", async () => {
  const {
    context: original,
    status,
    get,
    resolve,
  } = await import("../../.opencode/tools/gnu-radio-dsp-review");
  const {
    core_context,
    core_status,
    context: experiment,
    status: experiment_status,
  } = await import("../../.opencode/tools/gnu-radio-dsp-experiment");
  const spawn = vi.fn(() => ({
    stdout: new Response(JSON.stringify({ task_id: taskID, complete: true }))
      .body,
    stderr: new Response("").body,
    exited: Promise.resolve(0),
    kill: vi.fn(),
  }));
  vi.stubGlobal("Bun", { spawn });
  const ctx = context();
  const { taskIDForSession } = await import("../../.opencode/lib/task-state");
  const ownID = taskIDForSession(ctx.sessionID);
  spawn.mockImplementation(() => ({
    stdout: new Response(JSON.stringify({ task_id: ownID, complete: true }))
      .body,
    stderr: new Response("").body,
    exited: Promise.resolve(0),
    kill: vi.fn(),
  }));
  for (const definition of [
    original,
    status,
    get,
    resolve,
    core_context,
    core_status,
    experiment,
    experiment_status,
  ])
    await definition.execute(
      [original, core_context, experiment].includes(definition)
        ? { task_id: ownID }
        : {},
      ctx,
    );
  expect(spawn).toHaveBeenCalledTimes(8);
  for (const [command] of spawn.mock.calls) {
    expect(command).toContain("gnu_radio_review.evidence");
    expect(command).not.toContain("gnu_radio_environment");
  }
});

it("lets the host infer stage scope from context_id without another lookup", async () => {
  const spawn = vi.fn(() => ({
    stdout: new Response(JSON.stringify({ task_id: taskID, complete: true }))
      .body,
    stderr: new Response("").body,
    exited: Promise.resolve(0),
    kill: vi.fn(),
  }));
  vi.stubGlobal("Bun", { spawn });
  await read.execute(
    { task_id: taskID, context_id: "a".repeat(64) },
    context(),
  );
  expect(spawn).toHaveBeenCalledTimes(1);
  expect(spawn.mock.calls[0][0]).not.toContain("--scope");
});

it("executes identical realtime scans and compile actions every time", async () => {
  const { scan } = await import("../../.opencode/tools/gnu-radio-environment");
  const { run } = await import("../../.opencode/tools/gnu-radio-compile");
  const spawn = vi.fn(() => ({
    stdout: new Response(
      JSON.stringify({ task_id: taskID, snapshot_id: "live" }),
    ).body,
    stderr: new Response("").body,
    exited: Promise.resolve(0),
    kill: vi.fn(),
  }));
  vi.stubGlobal("Bun", { spawn });
  for (let n = 0; n < 2; n++) {
    await scan.execute({}, context());
    await run.execute({ task_id: taskID }, context());
  }
  expect(spawn).toHaveBeenCalledTimes(4);
  for (const [command] of spawn.mock.calls) {
    expect(command).not.toContain("--reader-session");
    expect(command).not.toContain("gnu_radio_review.evidence");
  }
});
