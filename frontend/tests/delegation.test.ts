import { expect, it } from "vitest";
import {
  claimedArtifactTask,
  interruptedDelegate,
  checkResume,
  goalSentence,
} from "../../.opencode/lib/delegation";

it("does not confuse resumable child sessions with artifact task IDs", () => {
  expect(claimedArtifactTask("task", { task_id: "ses_child" })).toBeUndefined();
  expect(
    claimedArtifactTask("gnu-radio-dsp-experiment_run", {
      task_id: "task-parent",
    }),
  ).toBe("task-parent");
});

it("reports model length exhaustion instead of an empty successful handoff", () => {
  const result = JSON.parse(
    interruptedDelegate({
      info: { finish: "length", sessionID: "ses_child" },
    })!,
  );
  expect(result.agent_interruption.reason).toBe("model_output_limit");
  expect(result.agent_interruption.report_persisted).toBe(false);
  expect(interruptedDelegate({ info: { finish: "stop" } })).toBeUndefined();
});

it("reuses Analyst context only within role/task and isolates independent Reviewer evidence", () => {
  const assignment = {
    artifact_task_id: "task-a",
    stage: "original_review",
    context_id: "a",
    artifact_refs: {},
    goal: "Review",
  };
  expect(() =>
    checkResume(
      { role: "simulation-analyst", assignment },
      "simulation-analyst",
      { ...assignment, stage: "experiment_design", context_id: "b" },
    ),
  ).not.toThrow();
  expect(() =>
    checkResume(
      { role: "dsp-reviewer", assignment },
      "dsp-reviewer",
      assignment,
    ),
  ).not.toThrow();
  for (const current of [
    { ...assignment, context_id: "b" },
    { ...assignment, stage: "experiment_review" },
  ])
    expect(() =>
      checkResume(
        { role: "dsp-reviewer", assignment },
        "dsp-reviewer",
        current,
      ),
    ).toThrow("Independent Reviewer");
  expect(() =>
    checkResume(
      { role: "simulation-analyst", assignment },
      "dsp-reviewer",
      assignment,
    ),
  ).toThrow("different role");
  expect(() =>
    checkResume(
      { role: "simulation-analyst", assignment },
      "simulation-analyst",
      { ...assignment, artifact_task_id: "task-b" },
    ),
  ).toThrow("different role");
  expect(goalSentence("核对输入。复制的历史和协议\n更多历史")).toBe("核对输入");
});
