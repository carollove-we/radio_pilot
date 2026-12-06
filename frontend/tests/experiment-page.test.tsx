// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { Experiment, ExperimentResults } from "../src/Experiment";
import type { State } from "../src/types";

const { canvas } = vi.hoisted(() => ({ canvas: vi.fn() }));
vi.mock("../src/Canvas", () => ({
  Canvas: (props: any) => {
    canvas(props);
    return <div>{props.ir.nodes.map((n: any) => n.id).join(" → ")}</div>;
  },
}));
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  location.hash = "";
});

it("shows every experiment node in a read-only canvas without edit callbacks", () => {
  const state = {
    context: {
      experiment: {
        simulation_flowgraph: {
          artifact: { ir_id: "experiment" },
          nodes: [{ id: "fixture" }, { id: "processing" }, { id: "capture" }],
          connections: [],
        },
      },
      simulation_ports: { fixture: { inputs: [], outputs: [] } },
    },
  } as unknown as State;
  render(<Experiment state={state} blocks={[]} />);
  expect(screen.getByText("fixture → processing → capture")).toBeTruthy();
  const props = canvas.mock.calls[0][0];
  expect(props.readOnly).toBe(true);
  expect(props.mutate).toBeUndefined();
  expect(props.saveLayout).toBeUndefined();
  expect(props.ports).toBe(state.context?.simulation_ports);
});

it("shows simulation observations and frozen expectations in the experiment results", () => {
  const state = {
    stages: { experiment_review: { status: "approved" } },
    simulation: {
      outcome: "passed",
      report_id: "simulation-1",
      prediction_checks: [
        {
          observed: 0.24998,
          passed: true,
          prediction: {
            asset_id: "output",
            metric: "mean",
            expected: 0.25,
            derivation: "Known magnitude",
          },
        },
      ],
    },
  } as unknown as State;
  render(<ExperimentResults state={state} />);
  expect(
    screen.getByRole("heading", { name: "Experiment results" }),
  ).toBeTruthy();
  expect(screen.getByText("0.24998")).toBeTruthy();
  expect(screen.getByText("0.25")).toBeTruthy();
  expect(screen.getByText("Known magnitude")).toBeTruthy();
  expect(screen.queryByRole("button")).toBeNull();
});
