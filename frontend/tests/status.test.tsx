// @vitest-environment jsdom
import { afterEach, describe, it, expect } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { GateNotice, Workflow, executionRunning } from "../src/Status";
import type { State } from "../src/types";

afterEach(cleanup);

const state = {
  project: { task_id: "task-design", conversation_id: "task-conversation" },
  ir: {} as State["ir"],
  hardware: { status: "blocked", issues: [{ code: "HARDWARE_UNBOUND" }] },
  stages: {
    original_review: { status: "invalidated", artifact_id: null },
    simulation: { status: "running", artifact_id: "simulation-current" },
  },
} as unknown as State;

describe("trust status presentation", () => {
  it.each(["pending", "running", "stopped", "blocked"])(
    "shows the conversation's design before IR emission with Design %s",
    (phase) => {
      const stages = Object.fromEntries(
        [
          "original_ir",
          "original_review",
          "experiment",
          "experiment_review",
          "simulation",
          "delivery",
        ].map((key) => [
          key,
          {
            status: key === "original_ir" ? phase : "pending",
            artifact_id: null,
          },
        ]),
      );
      render(
        <Workflow
          state={{
            ...state,
            ir: null,
            active_ir: null,
            stages,
            task_spec: { task_spec_id: "task-spec-current" },
          }}
        />,
      );
      const workflow = screen.getByLabelText("Workflow stages");
      expect(workflow.querySelectorAll(".stage")).toHaveLength(6);
      const design = screen.getByText("Design").parentElement;
      expect(design?.querySelector(".badge")?.textContent).toBe(phase);
      expect(
        [...workflow.querySelectorAll(".stage")]
          .slice(1)
          .every(
            (stage) => stage.querySelector(".badge")?.textContent === "pending",
          ),
      ).toBe(true);
      expect(screen.queryByText("passed")).toBeNull();
    },
  );

  it.each([
    { kind: "ordinary chat", ir: null, taskSpec: null },
    {
      kind: "a legacy TaskSpec",
      ir: null,
      taskSpec: { schema_version: "task-spec/v3", task_spec_id: "legacy" },
    },
    { kind: "a legacy flowgraph", ir: state.ir, taskSpec: null },
  ])("hides workflow stages without a design binding for $kind", ({ ir, taskSpec }) => {
    render(
      <Workflow
        state={{
          ...state,
          project: { ...state.project, task_id: "task-conversation", conversation_id: undefined },
          ir,
          active_ir: null,
          task_spec: taskSpec,
          agent_running: true,
        }}
      />,
    );
    expect(screen.queryByLabelText("Workflow stages")).toBeNull();
  });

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
  it("renders an invalid snapshot binding and stale approval explicitly", () => {
    render(<GateNotice state={state} />);
    expect(screen.getByRole("alert").textContent).toContain(
      "Hardware binding is invalid for the design snapshot",
    );
    expect(screen.getByText(/Previous review is stale/)).toBeTruthy();
  });
  it("renders revisable hardware configuration issues as a warning without claiming BLOCKED", () => {
    render(
      <GateNotice
        state={{
          ...state,
          hardware: {
            status: "invalid",
            issues: [{ code: "IIO_SAMPLE_RATE_UNSUPPORTED" }],
          },
          stages: {
            original_ir: { status: "rejected", artifact_id: "ir" },
            simulation: { status: "pending", artifact_id: null },
          },
        }}
      />,
    );
    const alert = screen.getByRole("alert");
    expect(alert.textContent).toContain(
      "Design hardware configuration requires revision.",
    );
    expect(alert.textContent).not.toContain("BLOCKED");
  });
  it("dismisses a design notice until the design epoch changes", () => {
    const workspace = (epoch: number) => {
      const current = {
        ...state,
        active_ir: { flowgraph_ir_id: "flowgraph-ir-current", epoch },
        ir: null,
      };
      return (
        <>
          <Workflow state={current} />
          <GateNotice state={current} />
        </>
      );
    };
    const { rerender } = render(workspace(1));

    fireEvent.click(
      screen.getByRole("button", { name: "Dismiss design changed notice" }),
    );
    expect(screen.queryByText(/Previous review is stale/)).toBeNull();
    expect(screen.getByText("invalidated")).toBeTruthy();
    expect(screen.getByRole("alert").textContent).toContain("Hardware binding");

    rerender(workspace(1));
    expect(screen.queryByText(/Previous review is stale/)).toBeNull();
    rerender(workspace(2));
    expect(screen.getByText(/Previous review is stale/)).toBeTruthy();
  });
  it("shows a dismissed busy notice again for a later operation", () => {
    const { rerender } = render(
      <GateNotice state={{ ...state, snapshot_stale: true }} />,
    );

    fireEvent.click(
      screen.getByRole("button", { name: "Dismiss task busy notice" }),
    );
    expect(screen.queryByText(/Task is busy/)).toBeNull();

    rerender(<GateNotice state={{ ...state, snapshot_stale: false }} />);
    rerender(<GateNotice state={{ ...state, snapshot_stale: true }} />);
    expect(screen.getByText(/Task is busy/)).toBeTruthy();
  });
  it("renders running status and artifact identity without claiming a pass", () => {
    render(<Workflow state={state} />);
    expect(screen.getByText("running")).toBeTruthy();
    expect(screen.getByText("Simulation").parentElement?.title).toBe(
      "simulation-current",
    );
    expect(screen.queryByText("passed")).toBeNull();
  });
  it("shows the six workflow stages in order", () => {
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
            simulation: { status: "pending", artifact_id: null },
            delivery: { status: "pending", artifact_id: null },
          },
        }}
      />,
    );
    const workflow = screen.getByLabelText("Workflow stages");
    expect(
      Array.from(
        workflow.querySelectorAll(".stage"),
        (stage) => stage.firstElementChild?.textContent,
      ),
    ).toEqual([
      "Design",
      "Original review",
      "Experiment design",
      "Experiment review",
      "Simulation",
      "Delivery",
    ]);
  });
});
