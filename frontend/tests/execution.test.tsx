// @vitest-environment jsdom
import {
  fireEvent,
  render,
  screen,
  cleanup,
  waitFor,
} from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import { Execution } from "../src/Execution";
import { api } from "../src/api";
import type { State } from "../src/types";
vi.mock("../src/api", () => ({
  api: vi.fn(),
  taskPath: (id: string) => "/tasks/" + id,
}));
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});
const state = {
  active_ir: { flowgraph_ir_id: "ir-current" },
  stages: { delivery: { status: "passed" } },
  context: {
    experiment: { artifact: { experiment_id: "experiment-current" } },
    review: { review_id: "review-current" },
  },
  analysis: { document: { route: "release" } },
} as unknown as State;
function show(value: State) {
  return render(
    <QueryClientProvider
      client={
        new QueryClient({ defaultOptions: { queries: { retry: false } } })
      }
    >
      <Execution id="task-test" state={value} />
    </QueryClientProvider>,
  );
}
it.each(["", "12.5"])("executes the current delivered identities with optional duration %s", async (duration) => {
  vi.mocked(api).mockResolvedValue({ running: false, report: null });
  show(state);
  const durationInput = screen.getByRole("spinbutton", { name: "Run duration (seconds)" });
  if (duration) {
    fireEvent.change(durationInput, { target: { value: "0" } });
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Run final flowgraph" }).disabled).toBe(true);
    fireEvent.change(durationInput, { target: { value: duration } });
  }
  fireEvent.click(screen.getByText("Run final flowgraph"));
  await waitFor(() =>
    expect(api).toHaveBeenCalledWith("/tasks/task-test/execution", "POST", {
      base_ir_id: "ir-current",
      completion_policy: "auto",
      experiment_id: "experiment-current",
      review_id: "review-current",
      ...(duration ? { duration_seconds: Number(duration) } : {}),
    }),
  );
});
it("requires a persisted Analyst release after delivery", () => {
  vi.mocked(api).mockResolvedValue({ running: false, report: null });
  show({ ...state, analysis: null });
  expect(
    (screen.getByText("Run final flowgraph") as HTMLButtonElement).disabled,
  ).toBe(true);
});
it("does not display or request screenshots from historical reports", async () => {
  vi.mocked(api).mockResolvedValue({
    running: false,
    report: {
      run_id: "execution-current",
      flowgraph_ir_id: "ir-current",
      outcome: "executed",
      screenshot: "/host/private/screenshot.png",
      outputs: [],
      runtime: {
        exit_code: 0,
        elapsed_seconds: 4,
        execution_mode: "host_direct",
      },
    },
  });
  show(state);
  await screen.findByText(/Exit 0/);
  expect(screen.queryByRole("img")).toBeNull();
  expect(api).toHaveBeenCalledTimes(1);
});
it("renders a starting record before a process result exists", async () => {
  vi.mocked(api).mockResolvedValue({
    running: true,
    active_run_id: "execution-current",
    active_run: { status: "starting" },
    report: {
      run_id: "execution-current", flowgraph_ir_id: "ir-current",
      outcome: "starting", process_outcome: "not_started", output_status: "not_run",
      runtime: null, outputs: [],
    },
  });
  show(state);
  await screen.findByText(/Process: not_started/);
  expect(screen.getByText(/Outputs: not_run/)).toBeTruthy();
  expect(screen.queryByText(/Exit /)).toBeNull();
});
it("shows the direct destination and append mode before starting", async () => {
  vi.mocked(api).mockResolvedValue({ running: false, report: null });
  show({ ...state, ir: {
    assets: [{ id: "output", direction: "output", path: "tasks/result.cf32" }],
    variables: [{ id: "append_mode", value: true }],
    nodes: [{ id: "sink", block_id: "blocks_file_sink", parameters: {
      file: { kind: "asset_ref", asset_id: "output" },
      append: { kind: "variable_ref", variable_id: "append_mode" },
    } }],
  } } as unknown as State);
  expect(screen.getByText("tasks/result.cf32")).toBeTruthy();
  expect(screen.getByText(/· append/)).toBeTruthy();
  expect(screen.getByText(/previous run logs and report/)).toBeTruthy();
});
it("does not offer final Stop while only a DSP simulation is running", async () => {
  vi.mocked(api).mockResolvedValue({ running: false, report: null });
  show({ ...state, runtime_running: true });
  expect(
    (screen.getByText("Run final flowgraph") as HTMLButtonElement).disabled,
  ).toBe(true);
  expect(
    (screen.getByText("Stop execution") as HTMLButtonElement).disabled,
  ).toBe(true);
});

it("passes the chosen EOF/window policy to the delivered execution", async () => {
  vi.mocked(api).mockResolvedValue({ running: false, report: null });
  show(state);
  fireEvent.change(screen.getByRole("combobox", { name: "Completion" }), {
    target: { value: "window_close" },
  });
  fireEvent.click(screen.getByText("Run final flowgraph"));
  await waitFor(() => expect(api).toHaveBeenCalledWith(
    "/tasks/task-test/execution", "POST", expect.objectContaining({ completion_policy: "window_close" }),
  ));
});
