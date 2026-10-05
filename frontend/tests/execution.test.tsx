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
it("executes only the current delivered identities", async () => {
  vi.mocked(api).mockResolvedValue({ running: false, report: null });
  show(state);
  fireEvent.click(screen.getByText("Run final flowgraph"));
  await waitFor(() =>
    expect(api).toHaveBeenCalledWith("/tasks/task-test/execution", "POST", {
      base_ir_id: "ir-current",
      experiment_id: "experiment-current",
      review_id: "review-current",
      timeout_seconds: 30,
      gui_duration_seconds: 10,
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
it("loads the verified QtGUI screenshot through the API route", async () => {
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
  const image = await screen.findByAltText("Rendered QtGUI frequency spectrum");
  expect(image.getAttribute("src")).toBe(
    "/api/tasks/task-test/execution/execution-current/screenshot",
  );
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
