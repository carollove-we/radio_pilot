// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { api } from "../src/api";

vi.mock("../src/api", async () => ({
  ...(await vi.importActual<typeof import("../src/api")>("../src/api")),
  api: vi.fn(),
}));
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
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
