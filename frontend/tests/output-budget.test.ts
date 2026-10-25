import { expect, it } from "vitest";
import { applyOutputBudget } from "../../.opencode/lib/output-budget";

it("applies an agent budget without forwarding the local option and retains fallback for unknown capacity", () => {
  const params = {
    maxOutputTokens: 32000,
    options: { outputTokenBudget: 65536, reasoningEffort: "high" },
  };
  applyOutputBudget({ limit: { output: 0 } }, params);
  expect(params.maxOutputTokens).toBe(65536);
  expect(params.options).toEqual({ reasoningEffort: "high" });
  const unchanged = { maxOutputTokens: 32000, options: {} };
  applyOutputBudget({ limit: { output: 0 } }, unchanged);
  expect(unchanged.maxOutputTokens).toBe(32000);
});

it("uses configured model capacity instead of silently retaining the host's 32000 default", () => {
  const params = { maxOutputTokens: 32000, options: {} };
  applyOutputBudget({ limit: { output: 393216 } }, params);
  expect(params.maxOutputTokens).toBe(393216);
  applyOutputBudget({ limit: { output: 393216 } }, params, "32000");
  expect(params.maxOutputTokens).toBe(32000);
});

it("honors declared model limits and an explicit operator ceiling", () => {
  for (const [output, ceiling, expected] of [
    [8192, undefined, 8192],
    [393216, "48000", 48000],
  ] as const) {
    const params = {
      maxOutputTokens: 32000,
      options: { outputTokenBudget: 65536 },
    };
    applyOutputBudget({ limit: { output } }, params, ceiling);
    expect(params.maxOutputTokens).toBe(expected);
  }
});

it("rejects invalid budgets before sending a model request", () => {
  for (const value of [0, -1, 1.2, "65536", NaN])
    expect(() =>
      applyOutputBudget(
        { limit: { output: 0 } },
        { options: { outputTokenBudget: value } },
      ),
    ).toThrow("positive integer");
  for (const ceiling of ["0", "-1", "Infinity", "not-a-number"])
    expect(() =>
      applyOutputBudget(
        { limit: { output: 393216 } },
        { options: { outputTokenBudget: 65536 } },
        ceiling,
      ),
    ).toThrow("Invalid OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX");
});
