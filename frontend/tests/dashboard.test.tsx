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
import { App } from "../src/App";
import { api } from "../src/api";

vi.mock("../src/api", async () => ({
  ...(await vi.importActual<typeof import("../src/api")>("../src/api")),
  api: vi.fn(),
  useEvents: vi.fn(),
}));
vi.mock("../src/Canvas", () => ({
  Canvas: ({ ir }: { ir: { nodes: { id: string }[] } }) => (
    <div>{ir.nodes.map((node) => node.id).join(" → ")}</div>
  ),
}));
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  location.hash = "";
});

function showDashboard() {
  location.hash = "";
  render(
    <QueryClientProvider
      client={
        new QueryClient({ defaultOptions: { queries: { retry: false } } })
      }
    >
      <App />
    </QueryClientProvider>,
  );
}

it("creates a blank conversation directly without requesting a name or requirement", async () => {
  vi.mocked(api).mockImplementation(async (path, method) =>
    method === "POST" ? new Promise(() => {}) : [],
  );
  showDashboard();
  fireEvent.click(screen.getByRole("button", { name: /New conversation/ }));
  await waitFor(() =>
    expect(api).toHaveBeenCalledWith("/projects", "POST", {}),
  );
  expect(screen.queryByLabelText("Flowgraph name")).toBeNull();
  expect(screen.queryByLabelText("Requirement")).toBeNull();
});

it("accepts a first question without title or design constraints", async () => {
  vi.mocked(api).mockImplementation(async (path, method) =>
    method === "POST" ? new Promise(() => {}) : [],
  );
  showDashboard();
  fireEvent.change(screen.getByLabelText("First message"), {
    target: { value: "What does GNU Radio do?" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  await waitFor(() =>
    expect(api).toHaveBeenCalledWith("/projects", "POST", {
      prompt: "What does GNU Radio do?",
      template: "blank",
    }),
  );
});

it("opens empty conversations in chat without claiming the Planner is designing", async () => {
  location.hash = "task-empty";
  vi.mocked(api).mockImplementation(async (path) => {
    if (path === "/tasks/task-empty")
      return {
        project: { title: "New conversation" },
        ir: null,
        active_ir: null,
        stages: {},
        validation: { errors: [] },
        hardware: { status: "pending" },
        status: "pending",
        layout: null,
      };
    if (path === "/registry") return { blocks: [] };
    return [];
  });
  render(
    <QueryClientProvider
      client={
        new QueryClient({ defaultOptions: { queries: { retry: false } } })
      }
    >
      <App />
    </QueryClientProvider>,
  );
  expect(
    await screen.findByRole("heading", {
      name: "What can I help you explore?",
    }),
  ).toBeTruthy();
  expect(screen.queryByText(/Planner is designing/)).toBeNull();
  expect(screen.queryByLabelText("Workflow stages")).toBeNull();
  expect(screen.getByRole("button", { name: "Graph" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Experiment" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Graph" }));
  expect(
    screen.getByRole("heading", { name: "No flowgraph yet" }),
  ).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Experiment" }));
  expect(
    screen.getByRole("heading", { name: "No experiment yet" }),
  ).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Open Agent" }));
  expect(screen.queryByRole("button", { name: "DSP Core" })).toBeNull();
  expect(document.title).toBe("New conversation · GNU Radio");
  expect(screen.getByLabelText("Agent message")).toBeTruthy();
});

it("shows Unknown for historical tasks without a trustworthy activity time", async () => {
  location.hash = "";
  const knownTime = "2026-10-12T04:15:00+00:00";
  vi.mocked(api).mockImplementation(async (path) =>
    path === "/projects"
      ? [
          {
            task_id: "task-unknown",
            title: "Historical task",
            archived: 0,
            status: "pending",
            updated_at: "",
            simulation: "pending",
            delivery: "pending",
          },
          {
            task_id: "task-known",
            title: "Recorded task",
            archived: 0,
            status: "pending",
            updated_at: knownTime,
            simulation: "pending",
            delivery: "pending",
          },
        ]
      : [],
  );
  render(
    <QueryClientProvider
      client={
        new QueryClient({ defaultOptions: { queries: { retry: false } } })
      }
    >
      <App />
    </QueryClientProvider>,
  );

  expect(await screen.findByText("Unknown")).toBeTruthy();
  expect(screen.getByText(new Date(knownTime).toLocaleString())).toBeTruthy();
  expect(screen.queryByText("Invalid Date")).toBeNull();
});

it("opens a conversation's active design and exposes its original graph", async () => {
  location.hash = "task-conversation";
  const designs = {
    conversation_id: "task-conversation",
    active_design_id: "task-design",
    designs: [{ design_id: "task-design", title: "FM receiver" }],
  };
  vi.mocked(api).mockImplementation(async (path) => {
    if (path === "/registry") return { blocks: [] };
    if (path === "/tasks/task-conversation" || path === "/tasks/task-design") {
      const active = path.endsWith("task-design");
      return {
        project: { title: active ? "FM receiver" : "Conversation" },
        designs,
        ir: active
          ? {
              artifact: { ir_id: "ir-current" },
              nodes: [{ id: "receiver-source" }],
              variables: [],
              connections: [],
            }
          : null,
        active_ir: active ? { flowgraph_ir_id: "ir-current", epoch: 2 } : null,
        stages: {},
        validation: { errors: [] },
        hardware: { status: "pending", issues: [] },
        status: "pending",
        layout: null,
        context: null,
      };
    }
    return [];
  });
  render(
    <QueryClientProvider
      client={
        new QueryClient({ defaultOptions: { queries: { retry: false } } })
      }
    >
      <App />
    </QueryClientProvider>,
  );
  await waitFor(() => expect(location.hash).toBe("#task-design"));
  expect(await screen.findByText("receiver-source")).toBeTruthy();
  expect(
    (screen.getByLabelText("Current design") as HTMLSelectElement).value,
  ).toBe("task-design");
  fireEvent.click(screen.getByRole("button", { name: "Experiment" }));
  expect(
    screen.getByRole("heading", { name: "No experiment yet" }),
  ).toBeTruthy();
});
