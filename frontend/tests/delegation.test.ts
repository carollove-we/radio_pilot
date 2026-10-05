import { expect, it } from "vitest";
import {
  claimedArtifactTask,
  interruptedDelegate,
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
