// @vitest-environment jsdom
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import { Experiment, ExperimentResults } from "../src/Experiment";
import { DesignSelector } from "../src/DesignSelector";
import { api } from "../src/api";
import type { State } from "../src/types";

const { canvas } = vi.hoisted(() => ({ canvas: vi.fn() }));
vi.mock("../src/Canvas", () => ({
  Canvas: (props: any) => {
    canvas(props);
    return <div>{props.ir.nodes.map((n: any) => n.id).join(" → ")}</div>;
  },
}));
vi.mock("../src/api", () => ({
  api: vi.fn(),
  taskPath: (id: string) => "/tasks/" + id,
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

it("selects an explicit design with the active design concurrency token", async () => {
  vi.mocked(api).mockResolvedValue({});
  const state = {
    designs: {
      conversation_id: "conversation",
      active_design_id: "design-a",
      designs: [
        { design_id: "design-a", title: "AM" },
        { design_id: "design-b", title: "FM" },
      ],
    },
  } as unknown as State;
  render(
    <QueryClientProvider client={new QueryClient()}>
      <DesignSelector id="design-a" state={state} onError={vi.fn()} />
    </QueryClientProvider>,
  );
  fireEvent.change(screen.getByLabelText("Current design"), {
    target: { value: "design-b" },
  });
  await waitFor(() =>
    expect(api).toHaveBeenCalledWith("/tasks/design-a/designs/select", "POST", {
      design_id: "design-b",
      expected_active_design_id: "design-a",
    }),
  );
  await waitFor(() => expect(location.hash).toBe("#design-b"));
});
