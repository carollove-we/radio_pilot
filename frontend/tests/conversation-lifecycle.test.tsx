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
import { Sidebar } from "../src/Sidebar";
import { Chat } from "../src/Chat";
import { api } from "../src/api";
vi.mock("../src/api", async () => ({
  ...(await vi.importActual<typeof import("../src/api")>("../src/api")),
  api: vi.fn(),
  useEvents: vi.fn(),
}));
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  location.hash = "";
});
function show(element: React.ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 30000 } },
  });
  return render(
    <QueryClientProvider client={client}>{element}</QueryClientProvider>,
  );
}

it("uses the same unsaved draft for the brand and New conversation, creating only on send", async () => {
  vi.mocked(api).mockImplementation(async (_, method) =>
    method === "POST" ? new Promise(() => {}) : [],
  );
  show(<App />);
  const input = screen.getByLabelText("First message") as HTMLTextAreaElement;
  fireEvent.change(input, { target: { value: "Discard this draft" } });
  fireEvent.click(screen.getByRole("button", { name: /New conversation/ }));
  expect(
    (screen.getByLabelText("First message") as HTMLTextAreaElement).value,
  ).toBe("");
  fireEvent.change(screen.getByLabelText("First message"), {
    target: { value: "Another draft" },
  });
  fireEvent.click(
    within(
      screen.getByRole("complementary", { name: "Conversation sidebar" }),
    ).getByRole("button", {
      name: "RadioPilot",
    }),
  );
  expect(
    (screen.getByLabelText("First message") as HTMLTextAreaElement).value,
  ).toBe("");
  expect(
    vi.mocked(api).mock.calls.filter((call) => call[1] === "POST"),
  ).toHaveLength(0);
  fireEvent.change(screen.getByLabelText("First message"), {
    target: { value: "Actual question" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  await waitFor(() =>
    expect(api).toHaveBeenCalledWith("/projects", "POST", {
      prompt: "Actual question",
    }),
  );
});

it("does not render empty, whitespace or synthetic message bubbles", async () => {
  const user = (id: string, text: string, synthetic = false) => ({
    info: { id, role: "user" },
    parts: [{ id: id + "-part", type: "text", text, synthetic }],
  });
  vi.mocked(api).mockImplementation(async (path) =>
    path.includes("/messages?")
      ? [
          user("1", "Real request"),
          user("2", ""),
          user("3", "   \n"),
          user("4", "hidden", true),
          {
            info: { id: "5", role: "assistant" },
            parts: [{ id: "reason", type: "reasoning", text: "hidden" }],
          },
        ]
      : [],
  );
  const view = show(
    <Chat id="task-root" state={{ agent_status: "idle" }} onError={vi.fn()} />,
  );
  await screen.findByText("Real request");
  expect(view.container.querySelectorAll(".message")).toHaveLength(1);
  expect(view.container.querySelector(".chat-heading")).toBeNull();
});

it("shows the square stop control only while a submitted turn is pending", async () => {
  let finish!: (value: unknown) => void;
  vi.mocked(api).mockImplementation(async (path, method) => {
    if (method === "POST" && path.endsWith("/messages"))
      return await new Promise((resolve) => {
        finish = resolve;
      });
    return [];
  });
  show(
    <Chat id="task-root" state={{ agent_status: "idle" }} onError={vi.fn()} />,
  );
  expect(screen.queryByRole("button", { name: "Stop Agent" })).toBeNull();
  fireEvent.change(screen.getByLabelText("Agent message"), {
    target: { value: "Question" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Send to Planner" }));
  const stop = await screen.findByRole("button", { name: "Stop Agent" });
  expect(stop.querySelector(".stop-icon")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Send to Planner" })).toBeNull();
  fireEvent.click(stop);
  await waitFor(() =>
    expect(api).toHaveBeenCalledWith("/tasks/task-root/agent/stop", "POST"),
  );
  finish({ accepted: true });
});

it("never treats an unavailable existing conversation as a new welcome page", async () => {
  vi.mocked(api).mockImplementation(async (path) => {
    if (path.includes("/messages?"))
      throw new Error("Saved history unavailable");
    return [];
  });
  show(
    <Chat
      id="task-existing"
      state={{ agent_status: "offline", agent_available: false }}
      hasDesign
      loading
      onError={vi.fn()}
    />,
  );
  await screen.findByText("Saved history unavailable");
  expect(screen.queryByRole("heading", { name: /What can I help/ })).toBeNull();
  expect(screen.getByRole("status").textContent).toContain(
    "OpenCode is offline",
  );
  expect(
    (
      screen.getByRole("button", {
        name: "Send to Planner",
      }) as HTMLButtonElement
    ).disabled,
  ).toBe(true);
});

it("renames, archives, restores and deletes conversations through the options menu", async () => {
  let title = "Original",
    archived = false,
    deleted = false;
  const onRemoved = vi.fn();
  vi.mocked(api).mockImplementation(async (path, method, body) => {
    if (method === "PATCH") {
      const edit = body as { title?: string; archived?: boolean };
      if (edit.title) title = edit.title;
      if (edit.archived !== undefined) archived = edit.archived;
      return {};
    }
    if (method === "DELETE") {
      deleted = true;
      return {};
    }
    if (path.startsWith("/projects?"))
      return {
        projects:
          !deleted && path.includes("archived=true") === archived
            ? [{ task_id: "task-root", title }]
            : [],
        next_before: null,
      };
    return [];
  });
  show(
    <Sidebar
      open
      active="task-root"
      onClose={vi.fn()}
      onNew={vi.fn()}
      onRemoved={onRemoved}
      pending={false}
    />,
  );
  await screen.findByRole("link", { name: "Original" });
  fireEvent.click(screen.getByRole("button", { name: "Options for Original" }));
  fireEvent.click(
    screen.getByRole("menuitem", { name: "Rename conversation" }),
  );
  fireEvent.change(screen.getByLabelText("Conversation title"), {
    target: { value: "Updated" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Rename" }));
  await screen.findByRole("link", { name: "Updated" });
  expect(api).toHaveBeenCalledWith("/projects/task-root", "PATCH", {
    title: "Updated",
  });
  fireEvent.click(screen.getByRole("button", { name: "Options for Updated" }));
  fireEvent.click(
    screen.getByRole("menuitem", { name: "Archive conversation" }),
  );
  await waitFor(() =>
    expect(screen.queryByRole("link", { name: "Updated" })).toBeNull(),
  );
  fireEvent.click(screen.getByRole("button", { name: /Archived/ }));
  await screen.findByRole("link", { name: "Updated" });
  fireEvent.click(screen.getByRole("button", { name: "Options for Updated" }));
  fireEvent.click(
    screen.getByRole("menuitem", { name: "Restore conversation" }),
  );
  await waitFor(() =>
    expect(screen.queryByRole("link", { name: "Updated" })).toBeNull(),
  );
  fireEvent.click(screen.getByRole("button", { name: /Recent/ }));
  await screen.findByRole("link", { name: "Updated" });
  fireEvent.click(screen.getByRole("button", { name: "Options for Updated" }));
  fireEvent.click(
    screen.getByRole("menuitem", { name: "Delete conversation" }),
  );
  fireEvent.click(
    within(screen.getByRole("dialog")).getByRole("button", {
      name: "Delete",
    }),
  );
  await waitFor(() =>
    expect(screen.queryByRole("link", { name: "Updated" })).toBeNull(),
  );
  expect(api).toHaveBeenCalledWith("/projects/task-root", "DELETE");
  expect(onRemoved).toHaveBeenCalledTimes(2);
});

it("puts the conversation title in the header and seeds the selected design without a second state load", async () => {
  location.hash = "task-owner";
  const state = {
    project: {
      task_id: "task-design",
      title: "Design A",
      conversation_title: "My conversation",
    },
    designs: {
      conversation_id: "task-owner",
      active_design_id: "task-design",
      designs: [{ design_id: "task-design", title: "Design A" }],
    },
    ir: null,
    active_ir: { flowgraph_ir_id: "ir", epoch: 1 },
    stages: {},
    validation: { schema: "passed", semantic: "passed", errors: [] },
    hardware: { status: "pending", issues: [] },
    status: "pending",
    layout: null,
  };
  vi.mocked(api).mockImplementation(async (path) => {
    if (path === "/tasks/task-owner" || path === "/tasks/task-design")
      return state;
    if (path.includes("/messages?"))
      return [
        {
          info: { id: "msg-1", role: "user" },
          parts: [{ id: "text-1", type: "text", text: "Existing question" }],
        },
      ];
    return [];
  });
  show(<App />);
  await screen.findByText("Existing question");
  await waitFor(() => expect(location.hash).toBe("#task-design"));
  expect(
    within(screen.getByRole("banner")).getByText("My conversation"),
  ).toBeTruthy();
  expect(
    within(
      screen.getByRole("complementary", { name: "Conversation sidebar" }),
    ).getByRole("button", { name: "RadioPilot" }),
  ).toBeTruthy();
  expect(
    within(screen.getByRole("banner")).queryByText("RadioPilot"),
  ).toBeNull();
  expect(api).not.toHaveBeenCalledWith("/tasks/task-design");
  fireEvent.click(screen.getByRole("button", { name: /New conversation/ }));
  expect(
    screen.getByRole("heading", { name: "What would you like to explore?" }),
  ).toBeTruthy();
  expect(
    vi.mocked(api).mock.calls.filter((call) => call[1] === "POST"),
  ).toHaveLength(0);
});

it("keeps RadioPilot in the sidebar and New conversation in the header while a title is loading", () => {
  location.hash = "task-loading";
  vi.mocked(api).mockImplementation(async (path) =>
    path === "/tasks/task-loading" ? new Promise(() => {}) : [],
  );
  show(<App />);
  expect(
    within(screen.getByRole("banner")).getByText("New conversation"),
  ).toBeTruthy();
  expect(
    within(
      screen.getByRole("complementary", { name: "Conversation sidebar" }),
    ).getByRole("button", { name: "RadioPilot" }),
  ).toBeTruthy();
});

it("uses New conversation when a design has no conversation title", async () => {
  location.hash = "task-untitled-design";
  vi.mocked(api).mockImplementation(async (path) => {
    if (path === "/tasks/task-untitled-design")
      return {
        project: {
          task_id: "task-untitled-design",
          title: "Internal design name",
          conversation_title: "  ",
        },
        designs: {
          conversation_id: "task-owner",
          active_design_id: "task-untitled-design",
          designs: [],
        },
        ir: null,
        active_ir: null,
        stages: {},
        validation: { errors: [] },
        hardware: { status: "pending", issues: [] },
        status: "pending",
        layout: null,
      };
    return [];
  });
  show(<App />);
  await waitFor(() =>
    expect(api).toHaveBeenCalledWith("/tasks/task-untitled-design"),
  );
  expect(
    within(screen.getByRole("banner")).getByText("New conversation"),
  ).toBeTruthy();
  expect(
    within(screen.getByRole("banner")).queryByText("Internal design name"),
  ).toBeNull();
});
