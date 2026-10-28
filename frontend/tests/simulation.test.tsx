// @vitest-environment jsdom
import { afterEach, expect, it } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { Simulation } from "../src/ArtifactViewer";
import type { State } from "../src/types";
afterEach(cleanup);
it("shows unavailable measurements as failed while retaining the frozen range", () => {
  render(
    <Simulation
      state={
        {
          context: null,
          stages: {
            simulation: { status: "failed" },
            experiment_review: { status: "approved" },
          },
          simulation: {
            outcome: "prediction_mismatch",
            report_id: "report-current",
            runtime: { execution_mode: "host_direct" },
            prediction_checks: [
              {
                observed: null,
                passed: false,
                prediction: {
                  asset_id: "capture",
                  metric: "dominant_frequency_hz",
                  minimum: 990,
                  maximum: 1010,
                },
              },
            ],
          },
        } as unknown as State
      }
    />,
  );
  expect(screen.getByText("0 / 1 predictions matched")).toBeTruthy();
  expect(
    screen.getByRole("table", { name: "Prediction comparisons" }).textContent,
  ).toContain("Unavailable");
  expect(screen.getByText("990 … 1010")).toBeTruthy();
  expect(screen.getByText(/Simulation validates the approved complete experiment/)).toBeTruthy();
});
it("shows Analyst-defined arrays and booleans with expected and actual values", () => {
  render(
    <Simulation
      state={
        {
          context: null,
          stages: {
            simulation: { status: "passed" },
            experiment_review: { status: "approved" },
          },
          simulation: {
            outcome: "passed",
            report_id: "custom",
            runtime: { execution_mode: "host_direct" },
            prediction_checks: [
              {
                observed: [0.5, 0.2],
                passed: true,
                prediction: {
                  asset_id: "capture",
                  metric: "first_two_values",
                  value_type: "array",
                  expected: [0.5, 0.2],
                },
              },
              {
                observed: true,
                passed: true,
                prediction: {
                  asset_id: "capture",
                  metric: "all_positive",
                  value_type: "boolean",
                  expected: true,
                },
              },
            ],
          },
        } as unknown as State
      }
    />,
  );
  const table = screen.getByRole("table", { name: "Prediction comparisons" });
  expect(table.textContent).toContain("first_two_valuesarray");
  expect(table.textContent).toContain("all_positiveboolean");
  expect(table.textContent).toContain("[0.5,0.2]");
  expect(table.textContent).toContain("true");
  expect(screen.getByText("2 / 2 predictions matched")).toBeTruthy();
});
