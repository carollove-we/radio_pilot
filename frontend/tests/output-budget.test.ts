import { expect, it } from "vitest";
import { applyOutputBudget } from "../../.opencode/lib/output-budget";

it("raises the host default only for an explicit agent budget and removes the local option", () => {
  const params = {
    maxOutputTokens: 32000,
    options: { outputTokenBudget: 65536, reasoningEffort: "high" },
  };
  applyOutputBudget({ limit: { output: 0 } }, params);
  expect(params.maxOutputTokens).toBe(65536);
  expect(params.options).toEqual({ reasoningEffort: "high" });
  const unchanged = { maxOutputTokens: 32000, options: {} };
  applyOutputBudget({ limit: { output: 393216 } }, unchanged);
  expect(unchanged.maxOutputTokens).toBe(32000);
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
