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

it("stops automatic paging after failure and lets the user retry the opaque cursor", async () => {
  const message = (id: string) => ({
    info: { id, role: "assistant" },
    parts: [{ id: id + "-text", type: "text", text: id }],
  });
  let attempts = 0;
  vi.mocked(api).mockImplementation(async (path) => {
    if (path.includes("&before=")) {
      expect(path).toBe(
        "/tasks/task-test/messages?limit=20&before=opaque-cursor%3D%3D",
      );
      attempts++;
      if (attempts === 1) throw new Error("History request failed");
      return { messages: [message("msg-019")], next_before: null };
    }
    if (path.includes("/messages?"))
      return { messages: [message("msg-020")], next_before: "opaque-cursor==" };
    return [];
  });
  render(
    <QueryClientProvider
      client={
        new QueryClient({ defaultOptions: { queries: { retry: false } } })
      }
    >
      <Chat id="task-test" state={{ agent_status: "idle" }} onError={vi.fn()} />
    </QueryClientProvider>,
  );
  const list = (await screen.findByText("msg-020")).closest(
    ".messages",
  ) as HTMLElement;
  fireEvent.scroll(list);
  await screen.findByText("History request failed");
  fireEvent.scroll(list);
  fireEvent.scroll(list);
  expect(attempts).toBe(1);
  fireEvent.click(
    screen.getByRole("button", { name: "Load earlier messages" }),
  );
  await screen.findByText("msg-019");
  await waitFor(() => expect(attempts).toBe(2));
});
