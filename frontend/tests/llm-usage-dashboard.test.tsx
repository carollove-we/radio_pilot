// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "../src/api";
import { LlmUsage } from "../src/LlmUsage";

vi.mock("../src/api", () => ({
  api: vi.fn(),
  taskPath: (id: string) => "/tasks/" + id,
}));
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

it("displays conversation usage as comparable bars by role and preserves missing counts", async () => {
  const tokens = {
    calls: 2,
    missing_usage: 0,
    missing_output_breakdown: 0,
    input_tokens: 200,
    output_tokens: 50,
    reasoning_tokens: 40,
    other_output_tokens: 10,
    total_tokens: 250,
    known: {
      input_tokens: 2,
      output_tokens: 2,
      reasoning_tokens: 2,
      other_output_tokens: 2,
      total_tokens: 2,
    },
  };
  vi.mocked(api).mockResolvedValue({
    ...tokens,
    calls: 3,
    missing_output_breakdown: 1,
    total_tokens: 360,
    roles: [
      { role: "simulation-analyst", ...tokens },
      {
        role: "dsp-reviewer",
        ...tokens,
        calls: 1,
        missing_output_breakdown: 1,
        input_tokens: 100,
        output_tokens: 10,
        reasoning_tokens: 0,
        other_output_tokens: 0,
        total_tokens: 110,
        known: { ...tokens.known, reasoning_tokens: 0, other_output_tokens: 0 },
      },
    ],
  });
  render(
    <QueryClientProvider client={new QueryClient()}>
      <LlmUsage id="task-any-design" active={false} />
    </QueryClientProvider>,
  );
  const bars = await screen.findByRole("list", { name: "Tokens by role" });
  expect(screen.getByText("360")).toBeTruthy();
  expect(screen.getByText(/1 calls lack an output split/)).toBeTruthy();
  const [analyst, reviewer] = within(bars).getAllByRole("listitem");
  expect(
    within(analyst).getByRole("heading", { name: /Analyst/ }),
  ).toBeTruthy();
  expect(within(analyst).getByText("40")).toBeTruthy();
  expect(
    within(reviewer).getByRole("heading", { name: /Reviewer/ }),
  ).toBeTruthy();
  expect(within(reviewer).getAllByText("—")).toHaveLength(2);
  expect(
    (reviewer.querySelector(".usage-bar.input") as HTMLElement).style.width,
  ).toBe("50%");
  expect(api).toHaveBeenCalledWith("/tasks/task-any-design/llm-usage");
});
