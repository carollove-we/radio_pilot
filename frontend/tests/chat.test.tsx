// @vitest-environment jsdom
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ComponentProps } from "react";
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

function show(state: ComponentProps<typeof Chat>["state"]) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const onError = vi.fn();
  const withState = (next: typeof state) => (
    <QueryClientProvider client={client}>
      <Chat id="task-test" state={next} onError={onError} />
    </QueryClientProvider>
  );
  const view = render(withState(state));
  return (next: typeof state) => view.rerender(withState(next));
}

it("opens Agent at the latest message and preserves the scroll position while reading history", async () => {
  const scrollHeight = vi
    .spyOn(Element.prototype, "scrollHeight", "get")
    .mockReturnValue(900);
  const clientHeight = vi
    .spyOn(Element.prototype, "clientHeight", "get")
    .mockReturnValue(200);
  const first = {
    info: { id: "first", role: "assistant" },
    parts: [{ id: "first-text", type: "text", text: "First reply" }],
  };
  const next = {
    info: { id: "next", role: "assistant" },
    parts: [{ id: "next-text", type: "text", text: "Latest reply" }],
  };
  vi.mocked(api).mockImplementation(async (path) =>
    path.endsWith("/messages") ? [first] : [],
  );
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
  const view = (visible: boolean, open = true) => (
    <QueryClientProvider client={client}>
      {open && (
        <Chat
          id="task-test"
          state={{ agent_status: "idle" }}
          onError={vi.fn()}
          visible={visible}
        />
      )}
    </QueryClientProvider>
  );

  try {
    const { rerender } = render(view(true));
    const messages = (await screen.findByText("First reply")).closest(
      ".messages",
    ) as HTMLDivElement;
    expect(messages.scrollTop).toBe(900);

    messages.scrollTop = 100;
    fireEvent.scroll(messages);
    act(() => client.setQueryData(["messages", "task-test"], [first, next]));
    await screen.findByText("Latest reply");
    expect(messages.scrollTop).toBe(100);

    rerender(view(false));
    rerender(view(true));
    expect(messages.scrollTop).toBe(900);

    rerender(view(false, false));
    rerender(view(true));
    expect(
      screen.getByText("Latest reply").closest(".messages")?.scrollTop,
    ).toBe(900);
  } finally {
    scrollHeight.mockRestore();
    clientHeight.mockRestore();
  }
});

it("stops a running Agent and disables sending until cancellation finishes", async () => {
  let finish!: (value: unknown) => void;
  vi.mocked(api).mockImplementation(async (path, method) => {
    if (method === "POST")
      return await new Promise((resolve) => {
        finish = resolve;
      });
    return [];
  });
  show({ agent_running: true, agent_status: "running" });
  expect(screen.getByRole("status").textContent).toContain("正在规划下一步");
  expect(screen.queryByText(/流图运行中/)).toBeNull();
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

it("shows flowgraph execution with an idle Agent and sends the draft after it stops", async () => {
  vi.mocked(api).mockResolvedValue([]);
  const update = show({ agent_status: "idle", runtime_running: true });
  expect(screen.getByRole("status").textContent).toContain("流图运行中");
  expect(screen.queryByText("正在规划下一步")).toBeNull();
  expect(
    (screen.getByRole("button", { name: "Stop Agent" }) as HTMLButtonElement)
      .disabled,
  ).toBe(true);

  const input = screen.getByLabelText("Agent message");
  fireEvent.change(input, { target: { value: "Explain the result" } });
  const send = screen.getByRole("button", {
    name: "Send to Planner",
  }) as HTMLButtonElement;
  expect(send.disabled).toBe(true);
  fireEvent.submit(input.closest("form")!);
  expect(api).not.toHaveBeenCalledWith("/tasks/task-test/messages", "POST", {
    text: "Explain the result",
  });

  update({ agent_status: "idle", runtime_running: false });
  expect(screen.queryByText(/流图运行中/)).toBeNull();
  expect(send.disabled).toBe(false);
  fireEvent.click(send);
  await waitFor(() =>
    expect(api).toHaveBeenCalledWith("/tasks/task-test/messages", "POST", {
      text: "Explain the result",
    }),
  );
});

it("sends a follow-up to the same task after Stop", async () => {
  vi.mocked(api).mockResolvedValue([]);
  show({ agent_status: "stopped" });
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

it("submits both explicit run and RF transmission choices from the native question", async () => {
  const options = (label: string) => [
    { label, description: "Allow" },
    { label: "Cancel", description: "Stay stopped" },
  ];
  vi.mocked(api).mockImplementation(async (path) =>
    path.endsWith("/questions")
      ? [{ id: "q-run", questions: [
          { question: "Start the flowgraph?", custom: false, options: options("Approve run") },
          { question: "Authorize RF transmission?", custom: false, options: options("Approve RF transmit") },
        ] }]
      : [],
  );
  show({ agent_running: true, agent_status: "running" });
  const run = await screen.findByRole("combobox", { name: "Start the flowgraph?" });
  const transmit = screen.getByRole("combobox", { name: "Authorize RF transmission?" });
  const submit = screen.getByRole<HTMLButtonElement>("button", { name: "Submit answers" });
  fireEvent.change(run, { target: { value: "Approve run" } });
  expect(submit.disabled).toBe(true);
  fireEvent.change(transmit, { target: { value: "Approve RF transmit" } });
  fireEvent.click(submit);
  await waitFor(() =>
    expect(api).toHaveBeenCalledWith("/tasks/task-test/questions/q-run", "POST", {
      answers: [["Approve run"], ["Approve RF transmit"]],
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
  show({ agent_status: "stopped" });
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
  show({ agent_status: "idle" });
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
  show({ agent_running: true, agent_status: "running" });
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
