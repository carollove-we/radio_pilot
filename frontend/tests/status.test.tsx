// @vitest-environment jsdom
import { describe, it, expect } from "vitest";
import { render, screen, cleanup } from "@testing-library/react";
import { afterEach } from "vitest";
import { GateNotice, Workflow, executionRunning } from "../src/Status";
import type { State } from "../src/types";
afterEach(cleanup);
const state = {
  hardware: { status: "blocked", issues: [{ code: "HARDWARE_UNBOUND" }] },
  stages: {
    original_review: { status: "invalidated", artifact_id: null },
    simulation: { status: "running", artifact_id: "simulation-current" },
  },
} as unknown as State;
describe("trust status presentation", () => {
  it("keeps Agent messaging busy even when a task already has a terminal verdict", () => {
    expect(
      executionRunning({ ...state, status: "blocked", agent_running: true }),
    ).toBe(true);
    expect(
      executionRunning({
        ...state,
        status: "completed",
        runtime_running: true,
      }),
    ).toBe(true);
    expect(
      executionRunning({
        ...state,
        status: "completed",
        agent_running: false,
        runtime_running: false,
      }),
    ).toBe(false);
  });
  it("renders missing hardware and stale approval explicitly", () => {
    render(<GateNotice state={state} />);
    expect(screen.getByRole("alert").textContent).toContain(
      "Required hardware not available",
    );
    expect(screen.getByText(/Previous review is stale/)).toBeTruthy();
  });
  it("renders running status and artifact identity without claiming a pass", () => {
    render(<Workflow state={state} />);
    expect(screen.getByText("running")).toBeTruthy();
    expect(screen.getByText("Simulation").parentElement?.title).toBe(
      "simulation-current",
    );
    expect(screen.queryByText("passed")).toBeNull();
  });
  it("shows exactly two default reviews and preserves optional historical core review", () => {
    render(
      <Workflow
        state={{
          ...state,
          ir: {} as State["ir"],
          stages: {
            original_ir: { status: "passed", artifact_id: "ir" },
            original_review: {
              status: "approved",
              artifact_id: "original-review",
            },
            dsp_core: { status: "passed", artifact_id: "core" },
            core_review: { status: "optional", artifact_id: null },
            experiment: { status: "passed", artifact_id: "experiment" },
            experiment_review: {
              status: "running",
              artifact_id: "experiment-review",
            },
          },
        }}
      />,
    );
    expect(screen.getByText("1 · Original review")).toBeTruthy();
    expect(screen.getByText("2 · Full experiment review")).toBeTruthy();
    expect(screen.queryByText("Additional core review")).toBeNull();
    expect(screen.getByText("Core & experiment design")).toBeTruthy();
    cleanup();
    render(
      <Workflow
        state={{
          ...state,
          stages: {
            core_review: {
              status: "approved",
              artifact_id: "legacy-core-review",
            },
          },
        }}
      />,
    );
    expect(screen.getByText("Additional core review")).toBeTruthy();
    expect(screen.getByText("legacy-core-review")).toBeTruthy();
  });
});
