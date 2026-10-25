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
import { Chat } from "../src/Chat";
import { api } from "../src/api";

vi.mock("../src/api", () => ({
  api: vi.fn(),
  taskPath: (id: string) => "/tasks/" + id,
}));
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function show(busy: boolean, agentStatus: string, onError = vi.fn()) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <Chat
        id="task-test"
        busy={busy}
        agentStatus={agentStatus}
        onError={onError}
      />
    </QueryClientProvider>,
  );
  return client;
}

it("stops a running Agent and disables sending until cancellation finishes", async () => {
  let finish!: (value: unknown) => void;
  vi.mocked(api).mockImplementation(async (path, method) => {
    if (method === "POST")
      return await new Promise((resolve) => {
        finish = resolve;
      });
    return [];
  });
  show(true, "running");
  expect(
    screen.getByRole("button", { name: "Stop Agent" }).closest("form"),
  ).toBe(screen.getByLabelText("Agent message").closest("form"));
  fireEvent.change(screen.getByLabelText("Agent message"), {
    target: { value: "Continue" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Stop Agent" }));
  await waitFor(() =>
    expect(api).toHaveBeenCalledWith("/tasks/task-test/agent/stop", "POST"),
  );
  expect(
    (
      (await screen.findByRole("button", {
        name: "Stopping Agent…",
      })) as HTMLButtonElement
    ).disabled,
  ).toBe(true);
  expect(
    (
      screen.getByRole("button", {
        name: "Send to Planner",
      }) as HTMLButtonElement
    ).disabled,
  ).toBe(true);
  finish({ stopped: true });
});

it("keeps final execution separate from Agent cancellation", () => {
  vi.mocked(api).mockResolvedValue([]);
  show(true, "idle");
  expect(
    (screen.getByRole("button", { name: "Stop Agent" }) as HTMLButtonElement)
      .disabled,
  ).toBe(true);
});

it("sends a follow-up to the same task after Stop", async () => {
  vi.mocked(api).mockResolvedValue([]);
  show(false, "stopped");
  expect(screen.getByText(/conversation history/)).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Agent message"), {
    target: { value: "Continue with a new rate" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Send to Planner" }));
  await waitFor(() =>
    expect(api).toHaveBeenCalledWith("/tasks/task-test/messages", "POST", {
      text: "Continue with a new rate",
    }),
  );
});

it("presents an aborted historical turn as stopped without a failure alert", async () => {
  vi.mocked(api).mockImplementation(async (path) =>
    path.endsWith("/messages")
      ? [
          {
            info: {
              id: "message",
              role: "assistant",
              error: { name: "MessageAbortedError" },
            },
            parts: [],
          },
        ]
      : [],
  );
  show(false, "stopped");
  expect(await screen.findByText("Turn stopped.")).toBeTruthy();
  expect(screen.queryByText(/MessageAbortedError/)).toBeNull();
});

it("renders assistant Markdown while preserving user text and hiding synthetic prompts", async () => {
  vi.mocked(api).mockImplementation(async (path) =>
    path.endsWith("/messages")
      ? [
          {
            info: { id: "user", role: "user" },
            parts: [{ id: "request", type: "text", text: "**literal input**" }],
          },
          {
            info: { id: "assistant", role: "assistant" },
            parts: [
              {
                id: "bridge",
                type: "text",
                synthetic: true,
                text: "Hidden host prompt",
              },
              {
                id: "reply",
                type: "text",
                text: "## 转换结果\n\n**通过**\n\n| 输出 | 格式 |\n|---|---|\n| output.wav | PCM16 |",
              },
            ],
          },
        ]
      : [],
  );
  show(false, "idle");
  expect(await screen.findByRole("heading", { name: "转换结果" })).toBeTruthy();
  expect(screen.getByRole("cell", { name: "PCM16" })).toBeTruthy();
  expect(screen.getByText("**literal input**").closest(".user")).toBeTruthy();
  expect(screen.queryByText("Hidden host prompt")).toBeNull();
  expect(
    document.querySelector(".assistant .markdown-body strong")?.textContent,
  ).toBe("通过");
});

it("keeps child dynamics at the exact point where Planner delegated in conversation order", async () => {
  vi.mocked(api).mockImplementation(async (path) => {
    if (path.endsWith("/messages"))
      return [
        {
          info: {
            id: "planner-message",
            role: "assistant",
            agent: "gnu-radio-block-planner",
          },
          parts: [
            {
              id: "before",
              type: "text",
              text: "Delegating the experiment review now",
            },
            {
              id: "task-call",
              type: "tool",
              tool: "task",
              state: {
                status: "running",
                metadata: { sessionId: "child" },
                input: {
                  subagent_type: "dsp-reviewer",
                  description: "Check experiment",
                },
                time: { start: 1000 },
              },
            },
            {
              id: "after",
              type: "text",
              text: "Planner will continue after the handoff",
            },
          ],
        },
      ];
    if (path.endsWith("/agents"))
      return [
        {
          session_id: "child",
          agent: "dsp-reviewer",
          status: "running",
          tool: { name: "gnu-radio-context_read", status: "running" },
        },
      ];
    if (path.includes("/agents/child"))
      return {
        events: [
          {
            id: "child-text",
            type: "text",
            text: "Inspecting frozen predictions",
          },
        ],
        next_before: null,
      };
    return [];
  });
  show(true, "running");
  const toggle = await screen.findByRole("button", {
    name: /Reviewer.*Check experiment/,
  });
  const content = document.querySelector(".messages")!.textContent!;
  expect(content.indexOf("Delegating the experiment")).toBeLessThan(
    content.indexOf("Check experiment"),
  );
  expect(content.indexOf("Check experiment")).toBeLessThan(
    content.indexOf("Planner will continue"),
  );
  fireEvent.click(toggle);
  expect(await screen.findByText("Inspecting frozen predictions")).toBeTruthy();
  expect(screen.queryByText("Subagent progress")).toBeNull();
});
