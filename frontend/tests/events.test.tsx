// @vitest-environment jsdom
import { act, cleanup, renderHook } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { ReactNode } from "react";
import { useEvents } from "../src/api";

class EventSocket {
  static sockets: EventSocket[] = [];
  onmessage: ((event: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  close = vi.fn();

  constructor(readonly url: string) {
    EventSocket.sockets.push(this);
  }

  receive(event: Record<string, unknown>) {
    act(() => this.onmessage?.({ data: JSON.stringify(event) }));
  }
}

beforeEach(() => {
  EventSocket.sockets = [];
  vi.stubGlobal("WebSocket", EventSocket);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function subscribe() {
  const client = new QueryClient({
    defaultOptions: { queries: { staleTime: 30000, retry: false } },
  });
  const previous = {
    project: { task_id: "task-test", updated_at: "2026-10-12T03:00:00+00:00" },
    status: "pending",
  };
  client.setQueryData(["projects"], [previous.project]);
  client.setQueryData(["task", "task-test"], previous);
  const onEvent = vi.fn();
  renderHook(() => useEvents("task-test", onEvent), {
    wrapper: ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    ),
  });
  return { client, previous, onEvent, socket: EventSocket.sockets[0] };
}

it("keeps the server's activity time and refreshes the project list after state updates", () => {
  const { client, socket } = subscribe();
  const state = {
    project: { task_id: "task-test", updated_at: "2026-10-12T04:15:00+00:00" },
    status: "passed",
  };
  socket.receive({
    type: "state_updated",
    time: "2026-10-13T12:00:00+00:00",
    state,
  });

  expect(client.getQueryData(["task", "task-test"])).toEqual(state);
  expect(client.getQueryState(["projects"])?.isInvalidated).toBe(true);
});

it.each(["connected", "project_updated"])(
  "refreshes cached project metadata on %s without inventing a task timestamp",
  (type) => {
    const { client, previous, socket } = subscribe();
    socket.receive({ type, time: "2026-10-13T12:00:00+00:00" });

    expect(client.getQueryState(["projects"])?.isInvalidated).toBe(true);
    expect(client.getQueryData(["task", "task-test"])).toEqual(previous);
    expect(client.getQueryData(["projects"])).toEqual([previous.project]);
  },
);

it("does not change task times or invalidate the project list for heartbeats", () => {
  const { client, previous, onEvent, socket } = subscribe();
  const event = { type: "heartbeat", time: "2026-10-13T12:00:00+00:00" };
  socket.receive(event);

  expect(onEvent).toHaveBeenCalledWith(event);
  expect(client.getQueryData(["task", "task-test"])).toEqual(previous);
  expect(client.getQueryData(["projects"])).toEqual([previous.project]);
  expect(client.getQueryState(["projects"])?.isInvalidated).toBe(false);
});

it("refreshes child progress on subagent events", () => {
  const { client, socket } = subscribe();
  client.setQueryData(["agents", "task-test"], []);
  socket.receive({ type: "agent_activity", session_id: "child" });
  expect(client.getQueryState(["agents", "task-test"])?.isInvalidated).toBe(
    true,
  );
});

it("refreshes chat questions forwarded from the design's conversation", () => {
  const { client, socket } = subscribe();
  const key = ["questions", "task-test"];
  client.setQueryData(key, []);
  socket.receive({ type: "design_activity", source_type: "agent_question" });
  expect(client.getQueryState(key)?.isInvalidated).toBe(true);
});

it("refreshes the expanded child stream and Planner's delegation metadata", () => {
  const { client, socket } = subscribe();
  client.setQueryData(["agent-events", "task-test", "child", 1000], {});
  client.setQueryData(["messages", "task-test"], []);
  socket.receive({
    type: "agent_activity",
    session_id: "child",
    delegation: true,
  });
  expect(
    client.getQueryState(["agent-events", "task-test", "child", 1000])
      ?.isInvalidated,
  ).toBe(true);
  expect(client.getQueryState(["messages", "task-test"])?.isInvalidated).toBe(
    true,
  );
});
