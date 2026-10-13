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
  ir: {
    hardware_binding: { required: true },
    nodes: [{ block_id: "uhd_usrp_source" }],
  },
  active_ir: { flowgraph_ir_id: "ir-current" },
  stages: { delivery: { status: "passed" } },
  context: {
    experiment: { artifact: { experiment_id: "experiment-current" } },
    review: { review_id: "review-current" },
  },
  analysis: { document: { route: "release" } },
} as unknown as State;
const preflight = {
  preflight_id: "preflight-current",
  passed: true,
  contains_tx: false,
  expires_at: Date.now() / 1000 + 300,
  checks: [
    {
      name: "frequency_supported",
      status: "passed",
      evidence: { range: [88e6, 108e6] },
    },
  ],
  binding: {
    flowgraph_ir_id: "ir-current",
    duration_seconds: 10,
    devices: [{ frequency_hz: 100e6 }],
  },
};
const status = { running: false, approval: null, runtime: null, preflight };
function show(value = state) {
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
it("does not auto-approve hardware after a passing preflight", async () => {
  vi.mocked(api).mockResolvedValue(status);
  show();
  await screen.findByText("Explicit Hardware Execution Approval");
  expect(
    (screen.getByText("Approve and run hardware") as HTMLButtonElement)
      .disabled,
  ).toBe(true);
  expect(api).toHaveBeenCalledTimes(1);
  expect(screen.queryByText("Run final flowgraph")).toBeNull();
});
it("explicitly binds approval and execution to the displayed preflight", async () => {
  vi.mocked(api).mockImplementation(async (_path, method) =>
    method === "POST" ? { approval_id: "approval-current" } : status,
  );
  show();
  fireEvent.click(
    await screen.findByLabelText(
      "I approve this hardware configuration and execution duration.",
    ),
  );
  fireEvent.click(screen.getByText("Approve and run hardware"));
  await waitFor(() =>
    expect(api).toHaveBeenCalledWith(
      "/tasks/task-test/hardware/execution",
      "POST",
      {
        base_ir_id: "ir-current",
        experiment_id: "experiment-current",
        review_id: "review-current",
        duration_seconds: 10,
        timeout_seconds: 30,
        preflight_id: "preflight-current",
        approval_id: "approval-current",
      },
    ),
  );
  expect(api).toHaveBeenCalledWith(
    "/tasks/task-test/hardware/approval",
    "POST",
    {
      base_ir_id: "ir-current",
      experiment_id: "experiment-current",
      review_id: "review-current",
      duration_seconds: 10,
      timeout_seconds: 30,
      preflight_id: "preflight-current",
      confirmed: true,
      transmit_confirmed: false,
    },
  );
});
it("requires separate RF transmit confirmation for TX", async () => {
  vi.mocked(api).mockResolvedValue({
    ...status,
    preflight: { ...preflight, contains_tx: true },
  });
  show();
  fireEvent.click(
    await screen.findByLabelText(
      "I approve this hardware configuration and execution duration.",
    ),
  );
  expect(
    (screen.getByText("Approve and run hardware") as HTMLButtonElement)
      .disabled,
  ).toBe(true);
  fireEvent.click(
    screen.getByLabelText(
      "I explicitly approve RF transmission with this configuration.",
    ),
  );
  expect(
    (screen.getByText("Approve and run hardware") as HTMLButtonElement)
      .disabled,
  ).toBe(false);
});
it.each([
  { ...preflight, passed: false },
  { ...preflight, expires_at: 0 },
  {
    ...preflight,
    binding: { ...preflight.binding, flowgraph_ir_id: "ir-old" },
  },
])("blocks failed, expired and stale preflight %#", async (value) => {
  vi.mocked(api).mockResolvedValue({ ...status, preflight: value });
  show();
  expect(
    (
      (await screen.findByLabelText(
        "I approve this hardware configuration and execution duration.",
      )) as HTMLInputElement
    ).disabled,
  ).toBe(true);
  expect(
    (screen.getByText("Approve and run hardware") as HTMLButtonElement)
      .disabled,
  ).toBe(true);
});
it("changing duration invalidates preflight and resets confirmation", async () => {
  vi.mocked(api).mockResolvedValue(status);
  show();
  fireEvent.click(
    await screen.findByLabelText(
      "I approve this hardware configuration and execution duration.",
    ),
  );
  fireEvent.change(screen.getByLabelText("Hardware run duration"), {
    target: { value: "20" },
  });
  expect(
    (screen.getByText("Approve and run hardware") as HTMLButtonElement)
      .disabled,
  ).toBe(true);
  expect(
    (
      screen.getByLabelText(
        "I approve this hardware configuration and execution duration.",
      ) as HTMLInputElement
    ).checked,
  ).toBe(false);
});
it("stops a running hardware process", async () => {
  vi.mocked(api).mockResolvedValue({ ...status, running: true });
  show();
  await waitFor(() =>
    expect(
      (screen.getByText("Stop hardware") as HTMLButtonElement).disabled,
    ).toBe(false),
  );
  fireEvent.click(screen.getByText("Stop hardware"));
  await waitFor(() =>
    expect(api).toHaveBeenCalledWith(
      "/tasks/task-test/hardware/execution/stop",
      "POST",
    ),
  );
});
