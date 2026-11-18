import { expect, it } from "vitest";
import {
  claimedArtifactTask,
  incompleteAnalystDiagnostic,
  interruptedDelegate,
  checkResume,
  goalSentence,
  requireAnalystStage,
} from "../../.opencode/lib/delegation";

it("requires a new design assignment before Analyst can replace a failed experiment", () => {
  const assignment = {
    artifact_task_id: "task-a", stage: "experiment_execution", context_id: "current",
    artifact_refs: {}, goal: "Run the reviewed experiment",
  };
  expect(() => requireAnalystStage("simulation-analyst", assignment, "gnu-radio-dsp-experiment_submit"))
    .toThrow("experiment_design assignment");
  expect(() => requireAnalystStage("simulation-analyst", assignment, "gnu-radio-dsp-experiment_report"))
    .not.toThrow();
  const design = { ...assignment, stage: "experiment_design" };
  expect(() => requireAnalystStage("simulation-analyst", design, "gnu-radio-dsp-experiment_submit"))
    .not.toThrow();
  expect(() => requireAnalystStage("simulation-analyst", design, "gnu-radio-dsp-experiment_generate"))
    .toThrow("experiment_execution assignment");
});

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

it("relays a bounded diagnostic if Analyst cannot record a result", () => {
  const message = {
    info: { finish: "stop" },
    parts: [
      { type: "reasoning", text: "internal reasoning" },
      { type: "text", text: "Missing fixture. " + "x".repeat(1000) },
      { type: "text", synthetic: true, text: "internal note" },
    ],
  };
  const diagnostic = incompleteAnalystDiagnostic(message);
  expect(diagnostic).toHaveLength(600);
  expect(diagnostic).toMatch(/^Missing fixture\./);
  expect(
    incompleteAnalystDiagnostic({ ...message, info: { finish: "length" } }),
  ).toBeUndefined();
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
