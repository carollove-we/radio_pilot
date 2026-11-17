// @vitest-environment jsdom
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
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
    if (path === "/tasks/task-empty/llm-usage") return { calls: 0, roles: [] };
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
  const usage = screen.getByRole("button", { name: "Usage" });
  expect(usage.previousElementSibling).toBe(
    within(screen.getByRole("navigation", { name: "Workspace views" })).getByRole(
      "button",
      { name: "Agent" },
    ),
  );
  fireEvent.click(usage);
  expect(
    await screen.findByText(/This conversation has no usage records yet/),
  ).toBeTruthy();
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

it("keeps a blocked experiment navigable and accepts a follow-up after the Planner report", async () => {
  location.hash = "task-blocked";
  const task = "/tasks/task-blocked";
  const diagnostic = "Full diagnostic outside the workspace banner. ".repeat(
    1000,
  );
  vi.mocked(api).mockImplementation(async (path, method) => {
    if (path === task)
      return {
        project: { title: "Blocked experiment" },
        status: "blocked",
        ir: { artifact: { ir_id: "ir" }, nodes: [], variables: [], assets: [] },
        active_ir: null,
        stages: {},
        validation: { errors: [] },
        hardware: { status: "passed" },
        analysis: { document: { route: "blocked", self_check: [diagnostic] } },
        layout: null,
      };
    if (path === "/registry") return { blocks: [] };
    if (path === task + "/messages" && method !== "POST")
      return [
        {
          info: {
            id: "report",
            role: "assistant",
            agent: "gnu-radio-block-planner",
          },
          parts: [
            {
              id: "reply",
              type: "text",
              text: "Generation failed because the dependency is missing.",
            },
          ],
        },
      ];
    return method === "POST" ? { accepted: true } : [];
  });
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <App />
    </QueryClientProvider>,
  );
  const openAgent = await screen.findByRole("button", { name: "Open Agent" });
  expect(screen.queryByText(/Full diagnostic outside/)).toBeNull();
  fireEvent.click(openAgent);
  expect(await screen.findByText(/Generation failed because/)).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Agent message"), {
    target: { value: "How can I recover this design?" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Send to Planner" }));
  await waitFor(() =>
    expect(api).toHaveBeenCalledWith(task + "/messages", "POST", {
      text: "How can I recover this design?",
    }),
  );
});

it("refreshes cached Recent status and includes the finished conversation under Completed", async () => {
  location.hash = "";
  const project = {
    task_id: "task-finished",
    title: "Finished conversation",
    archived: 0,
    status: "pending",
    updated_at: "",
    simulation: "pending",
    delivery: "pending",
  };
  const client = new QueryClient({
    defaultOptions: { queries: { staleTime: 30000, retry: false } },
  });
  client.setQueryData(["projects"], [project]);
  vi.mocked(api).mockImplementation(async (path) =>
    path === "/projects"
      ? [
          {
            ...project,
            status: "completed",
            simulation: "passed",
            delivery: "passed",
          },
        ]
      : [],
  );
  render(
    <QueryClientProvider client={client}>
      <App />
    </QueryClientProvider>,
  );
  const row = await screen.findByRole("row", {
    name: /Finished conversation.*completed/,
  });
  expect(row.textContent?.match(/passed/g)).toHaveLength(2);
  fireEvent.click(screen.getByRole("button", { name: /^completed$/i }));
  expect(
    screen.getByRole("link", { name: /Finished conversation/ }),
  ).toBeTruthy();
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
