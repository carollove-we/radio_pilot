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
import { AgentActivity, CurrentAgent } from "../src/AgentActivity";
import { api } from "../src/api";
import type { AgentMessage } from "../src/types";
vi.mock("../src/api", () => ({
  api: vi.fn(),
  taskPath: (id: string) => "/tasks/" + id,
}));
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});
const part: AgentMessage["parts"][number] = {
  id: "delegate",
  type: "tool",
  tool: "task",
  state: {
    status: "running",
    input: { subagent_type: "dsp-reviewer", description: "Review experiment" },
    metadata: { sessionId: "child" },
    time: { start: 1000 },
  },
};
function show(p = part) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const view = render(
    <QueryClientProvider client={client}>
      <AgentActivity
        id="task-test"
        part={p}
        activity={{
          session_id: "child",
          agent: "dsp-reviewer",
          status: "running",
          tool: { name: "gnu-radio-context_read", status: "running" },
        }}
      />
    </QueryClientProvider>,
  );
  return { client, ...view };
}
it("loads a child's live timeline only when its Planner delegation is expanded", async () => {
  vi.mocked(api).mockResolvedValue({
    events: [
      { id: "a", type: "text", text: "Checking the experiment" },
      {
        id: "b",
        type: "tool",
        tool: "gnu-radio-context_read",
        status: "running",
      },
    ],
    next_before: null,
  });
  show();
  expect(api).not.toHaveBeenCalled();
  const toggle = screen.getByRole("button", { name: /Reviewer/ });
  expect(toggle.getAttribute("aria-expanded")).toBe("false");
  expect(screen.getByText("读取阶段资料")).toBeTruthy();
  fireEvent.click(toggle);
  expect(await screen.findByText("Checking the experiment")).toBeTruthy();
  expect(api).toHaveBeenCalledWith("/tasks/task-test/agents/child?since=1000");
  expect(screen.getByText("gnu-radio-context_read")).toBeTruthy();
  expect(screen.getByText("动态持续更新")).toBeTruthy();
});
it("renders Markdown inside child dynamics without formatting tool errors", async () => {
  vi.mocked(api).mockResolvedValue({
    events: [
      {
        id: "report",
        type: "text",
        text: "### 实验核对\n\n1. 读取输入\n2. **通过**\n\n```text\n16000 Hz\n```",
      },
      {
        id: "error",
        type: "tool",
        tool: "gnu-radio-context_read",
        status: "error",
        error: "**context changed**",
      },
    ],
    next_before: null,
  });
  show();
  fireEvent.click(screen.getByRole("button", { name: /Reviewer/ }));
  expect(await screen.findByRole("heading", { name: "实验核对" })).toBeTruthy();
  expect(
    document.querySelector(".agent-event.text .markdown-body ol")?.textContent,
  ).toContain("读取输入");
  expect(
    document.querySelector(".agent-event.text pre code")?.textContent,
  ).toBe("16000 Hz\n");
  expect(
    screen.getByText("**context changed**").querySelector("strong"),
  ).toBeNull();
});
it("updates an expanded timeline and keeps it collapsed after a live refresh", async () => {
  let events = [
    {
      id: "call",
      type: "tool",
      tool: "gnu-radio-context_read",
      status: "running",
      error: "",
    },
  ];
  vi.mocked(api).mockImplementation(async () => ({
    events,
    next_before: null,
  }));
  const { client } = show();
  fireEvent.click(screen.getByRole("button", { name: /Reviewer/ }));
  await screen.findByText("gnu-radio-context_read");
  events = [
    { ...events[0], status: "error", error: "Context changed; reload index" },
  ];
  await client.invalidateQueries({
    queryKey: ["agent-events", "task-test", "child"],
  });
  expect(await screen.findByText("Context changed; reload index")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: /Reviewer/ }));
  expect(screen.queryByText("gnu-radio-context_read")).toBeNull();
  vi.mocked(api).mockClear();
  await client.invalidateQueries({
    queryKey: ["agent-events", "task-test", "child"],
  });
  expect(api).not.toHaveBeenCalled();
  expect(
    screen
      .getByRole("button", { name: /Reviewer/ })
      .getAttribute("aria-expanded"),
  ).toBe("false");
});
it("keeps resumed handoffs separate and prepends earlier dynamic entries", async () => {
  vi.mocked(api).mockImplementation(async (path) =>
    path.includes("before=")
      ? {
          events: [
            { id: "old", type: "text", text: "Earlier in this invocation" },
          ],
          next_before: null,
        }
      : {
          events: [{ id: "new", type: "text", text: "Latest activity" }],
          next_before: "msg-before",
        },
  );
  show({
    ...part,
    state: {
      ...part.state!,
      status: "completed",
      time: { start: 2000, end: 3000 },
    },
  });
  fireEvent.click(screen.getByRole("button", { name: /Reviewer/ }));
  await screen.findByText("Latest activity");
  fireEvent.click(screen.getByRole("button", { name: "加载更早动态" }));
  await screen.findByText("Earlier in this invocation");
  await waitFor(() =>
    expect(screen.queryByRole("button", { name: "加载更早动态" })).toBeNull(),
  );
  const log = screen.getByRole("list", { name: "子 Agent 动态" }).textContent!;
  expect(log.indexOf("Earlier")).toBeLessThan(log.indexOf("Latest"));
  expect(api).toHaveBeenCalledWith(
    "/tasks/task-test/agents/child?before=msg-before&since=2000&until=3000",
  );
});
it("follows Planner switching from Reviewer to Analyst", () => {
  const view = render(
    <CurrentAgent
      delegation={part}
      activity={{
        session_id: "child",
        agent: "dsp-reviewer",
        status: "running",
        tool: { name: "gnu-radio-context_read", status: "running" },
      }}
    />,
  );
  expect(screen.getByRole("status").textContent).toContain(
    "Planner → Reviewer",
  );
  expect(screen.getByRole("status").textContent).toContain("读取阶段资料");
  view.rerender(
    <CurrentAgent
      delegation={{
        ...part,
        state: {
          ...part.state!,
          input: {
            subagent_type: "simulation-analyst",
            description: "Design experiment",
          },
        },
      }}
      activity={{
        session_id: "next",
        agent: "simulation-analyst",
        status: "running",
      }}
    />,
  );
  expect(screen.getByRole("status").textContent).toContain("Planner → Analyst");
  expect(screen.getByText("Design experiment")).toBeTruthy();
  expect(screen.queryByText(/Planner → Reviewer/)).toBeNull();
  view.rerender(
    <CurrentAgent
      plannerTool={{
        id: "compile",
        type: "tool",
        tool: "gnu-radio-dsp-experiment_compile",
        state: { status: "running" },
      }}
    />,
  );
  expect(screen.getByRole("status").textContent).toContain("当前：Planner");
  expect(screen.getByRole("status").textContent).toContain("编译流图");
});

it("shows live model phases and gives an active tool priority", () => {
  const progress = { phase: "reasoning" as const, started_at_ms: Date.now(),
    updated_at_ms: Date.now(), received_characters: 5 };
  const { rerender } = render(<CurrentAgent modelActivity={progress} />);
  expect(screen.getByText("模型正在推理")).toBeTruthy();
  rerender(<CurrentAgent modelActivity={{ ...progress, phase: "responding" }} />);
  expect(screen.getByText("模型正在生成回复")).toBeTruthy();
  rerender(<CurrentAgent activity={{
    session_id: "child", agent: "simulation-analyst", status: "running",
    model_activity: progress, tool: { name: "gnu-radio-dsp-experiment_execute", status: "running" },
  }} />);
  expect(screen.queryByText("模型正在推理")).toBeNull();
});
