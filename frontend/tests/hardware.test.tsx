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
      "I approve this hardware configuration until completion or Stop.",
    ),
  );
  fireEvent.click(screen.getByText("Approve and run hardware"));
  await waitFor(() =>
    expect(api).toHaveBeenCalledWith(
      "/tasks/task-test/hardware/execution",
      "POST",
      {
        base_ir_id: "ir-current",
      completion_policy: "auto",
        experiment_id: "experiment-current",
        review_id: "review-current",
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
      completion_policy: "auto",
      experiment_id: "experiment-current",
      review_id: "review-current",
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
      "I approve this hardware configuration until completion or Stop.",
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
        "I approve this hardware configuration until completion or Stop.",
      )) as HTMLInputElement
    ).disabled,
  ).toBe(true);
  expect(
    (screen.getByText("Approve and run hardware") as HTMLButtonElement)
      .disabled,
  ).toBe(true);
});
it("omits a deadline when the duration is blank", async () => {
  vi.mocked(api).mockResolvedValue(status);
  show();
  await screen.findByText("Explicit Hardware Execution Approval");
  expect(screen.getByRole<HTMLInputElement>("spinbutton", { name: "Run duration (seconds)" }).value).toBe("");
  fireEvent.click(screen.getByText("Run Hardware Preflight"));
  await waitFor(() =>
    expect(api).toHaveBeenCalledWith(
      "/tasks/task-test/hardware/preflight",
      "POST",
      {
        base_ir_id: "ir-current",
      completion_policy: "auto",
        experiment_id: "experiment-current",
        review_id: "review-current",
      },
    ),
  );
});
it("requires a fresh preflight and confirmation when the hardware duration changes", async () => {
  let latest = { ...preflight, duration_seconds: null as number | null };
  vi.mocked(api).mockImplementation(async (path, method, payload) => {
    if (method !== "POST") return { ...status, preflight: latest };
    if (path.endsWith("/preflight")) {
      latest = {
        ...preflight,
        duration_seconds: (payload as { duration_seconds: number }).duration_seconds,
        preflight_id: "timed-preflight",
      };
      return latest;
    }
    return { approval_id: "timed-approval" };
  });
  show();
  const unbounded = await screen.findByLabelText<HTMLInputElement>(
    "I approve this hardware configuration until completion or Stop.",
  );
  fireEvent.click(unbounded);
  fireEvent.change(screen.getByRole("spinbutton", { name: "Run duration (seconds)" }), {
    target: { value: "20.5" },
  });
  expect(unbounded.checked).toBe(false);
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Approve and run hardware" }).disabled).toBe(true);
  fireEvent.click(screen.getByText("Run Hardware Preflight"));
  const timed = await screen.findByLabelText<HTMLInputElement>(
    "I approve this hardware configuration for up to 20.5 seconds.",
  );
  expect(timed.checked).toBe(false);
  fireEvent.click(timed);
  fireEvent.click(screen.getByText("Approve and run hardware"));
  await waitFor(() =>
    expect(api).toHaveBeenCalledWith(
      "/tasks/task-test/hardware/execution", "POST",
      expect.objectContaining({ preflight_id: "timed-preflight", duration_seconds: 20.5 }),
    ),
  );
  expect(api).toHaveBeenCalledWith(
    "/tasks/task-test/hardware/preflight", "POST", expect.objectContaining({ duration_seconds: 20.5 }),
  );
  expect(api).toHaveBeenCalledWith(
    "/tasks/task-test/hardware/approval", "POST", expect.objectContaining({ duration_seconds: 20.5 }),
  );
});
it("stops a running hardware process", async () => {
  vi.mocked(api).mockResolvedValue({ ...status, running: true, active_run_id: "hardware-run-1234567890abcdef" });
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
      { run_id: "hardware-run-1234567890abcdef" },
    ),
  );
});

it("revokes the approval checkbox when the GUI completion policy changes", async () => {
  vi.mocked(api).mockResolvedValue({ ...status,
    preflight: { ...preflight, binding: { ...preflight.binding, completion_policy: "eof" } },
  });
  show();
  const approval = await screen.findByLabelText("I approve this hardware configuration until completion or Stop.");
  fireEvent.click(approval);
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Approve and run hardware" }).disabled).toBe(false);
  fireEvent.change(screen.getByRole("combobox", { name: "Completion" }), { target: { value: "window_close" } });
  expect((approval as HTMLInputElement).checked).toBe(false);
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Approve and run hardware" }).disabled).toBe(true);
});
