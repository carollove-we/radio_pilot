import { expect, it } from "vitest";
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { failureAttempt } from "../../.opencode/lib/failure-progress";
import { stateForSession } from "../../.opencode/lib/task-state";

it("stops identical failures but permits corrections, explicit rereads and stage/artifact progress", () => {
  const worktree = mkdtempSync(path.join(tmpdir(), "gnu-failure-"));
  const context = { worktree, sessionID: "independent-session" };
  const state = stateForSession(worktree, context.sessionID);
  try {
    const args = { context_id: "version-A", block_id: "missing" };
    for (let i = 0; i < 2; i++) {
      const attempt = failureAttempt("read", args, context);
      attempt.check();
      expect(() => attempt.fail(new Error("missing"))).toThrow("missing");
    }
    expect(() =>
      failureAttempt("read", args, context).fail(new Error("missing")),
    ).toThrow('"route":"blocked"');
    expect(() => failureAttempt("read", args, context).check()).toThrow(
      "Repeated identical failure",
    );
    expect(() =>
      failureAttempt("read", { ...args, reread: true }, context).check(),
    ).not.toThrow();
    expect(() =>
      failureAttempt(
        "read",
        { ...args, block_id: "corrected" },
        context,
      ).check(),
    ).not.toThrow();
    mkdirSync(state.stateDir, { recursive: true });
    mkdirSync(path.join(state.stateDir, "reviews"));
    writeFileSync(path.join(state.stateDir, "reviews", "unrelated.json"), '{"review_id":"history-only"}');
    expect(() => failureAttempt("read", args, context).check()).toThrow("Repeated identical failure");
    writeFileSync(
      path.join(state.stateDir, "dsp-experiment-review.json"),
      '{"experiment_review_id":"approved-new"}',
    );
    expect(() => failureAttempt("read", args, context).check()).not.toThrow();
    failureAttempt("read", args, context).success();
    expect(() => failureAttempt("read", args, context).check()).not.toThrow();
    // Normal chunk requests differ by cursor and independent sessions start empty.
    expect(() =>
      failureAttempt("read", { ...args, cursor: "next" }, context).check(),
    ).not.toThrow();
    expect(() =>
      failureAttempt("read", args, {
        ...context,
        sessionID: "new-reviewer",
      }).check(),
    ).not.toThrow();
  } finally {
    rmSync(worktree, { recursive: true, force: true });
  }
});

it("resets failed attempts when the active execution report advances", () => {
  const worktree = mkdtempSync(path.join(tmpdir(), "gnu-active-progress-"));
  const context = { worktree, sessionID: "active-progress-session" };
  const state = stateForSession(worktree, context.sessionID);
  const id = "dsp-experiment-0123456789abcdef";
  try {
    mkdirSync(path.join(state.stateDir, "dsp-experiments", id, "simulation"), { recursive: true });
    writeFileSync(path.join(state.stateDir, "dsp-experiment.json"), JSON.stringify({ artifact: { experiment_id: id } }));
    for (let i = 0; i < 3; i++) failureAttempt("execute", {}, context).noteFailure();
    expect(() => failureAttempt("execute", {}, context).check()).toThrow("Repeated identical failure");
    writeFileSync(path.join(state.stateDir, "dsp-experiments", id, "simulation/report.json"), '{"report_id":"retry-succeeded"}');
    expect(() => failureAttempt("execute", {}, context).check()).not.toThrow();
  } finally {
    rmSync(worktree, { recursive: true, force: true });
  }
});
