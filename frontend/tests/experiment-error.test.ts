import { afterEach, expect, it, vi } from "vitest";
import { run } from "../../.opencode/tools/gnu-radio-dsp-experiment";

afterEach(() => vi.unstubAllGlobals());

it("delivers persisted diagnostic references from CLI stderr to the Agent", async () => {
  const task_id = "task-1234567890abcdef";
  const feedback = {
    error: "ValueError",
    message: "measurement program changed captured output",
    diagnostic_excerpt:
      "ValueError: measurement program changed captured output",
    failure_artifact_id: "evidence-" + "a".repeat(64),
    read_with: {
      tool: "gnu-radio-context_read",
      task_id,
      artifact_id: "evidence-" + "a".repeat(64),
    },
  };
  vi.stubGlobal("Bun", {
    spawn: vi.fn(() => ({
      stdout: new Response("").body,
      stderr: new Response(JSON.stringify(feedback)).body,
      exited: Promise.resolve(2),
      kill: vi.fn(),
    })),
  });
  await expect(
    run.execute(
      {
        task_id,
        expected_epoch: 2,
        expected_ir_id: "flowgraph-ir-" + "a".repeat(16),
        expected_experiment_id: "dsp-experiment-" + "b".repeat(16),
        expected_review_id: "dsp-experiment-review-" + "c".repeat(16),
      } as never,
      {
        worktree: "/tmp/gnu-radio-error-feedback",
        sessionID: "error-feedback-session",
        agent: "simulation-analyst",
        abort: new AbortController().signal,
      } as never,
    ),
  ).rejects.toThrow(JSON.stringify(feedback));
});
