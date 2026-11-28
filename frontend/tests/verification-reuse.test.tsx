// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { Workflow } from "../src/Status";
import { Experiment, ExperimentResults } from "../src/Experiment";
import type { State } from "../src/types";

afterEach(cleanup);

it("explains retained evidence without presenting it as a current experiment", () => {
  render(
    <Experiment
      state={
        { stages: { experiment: { status: "retained" } } } as unknown as State
      }
      blocks={[]}
    />,
  );
  expect(screen.getByText("Previous experiment evidence")).toBeTruthy();
  expect(
    screen.getByText(/Original review must confirm its applicability/),
  ).toBeTruthy();
  expect(screen.queryByText("No experiment yet")).toBeNull();
});

it("distinguishes reused validation from current design review", () => {
  render(
    <Workflow
      state={
        {
          ir: {},
          stages: {
            original_ir: { status: "passed", artifact_id: "current-ir" },
            original_review: {
              status: "approved",
              artifact_id: "current-review",
            },
            experiment: { status: "reused", artifact_id: "prior-experiment" },
            experiment_review: {
              status: "reused",
              artifact_id: "prior-review",
            },
            simulation: { status: "reused", artifact_id: "prior-simulation" },
            delivery: { status: "passed", artifact_id: "current-compile" },
          },
        } as unknown as State
      }
    />,
  );
  expect(screen.getAllByText("Reused")).toHaveLength(3);
  expect(screen.getByText("approved")).toBeTruthy();
});

it.each(["remeasured", "rejudged"] as const)(
  "labels %s results with their source execution",
  (mode) => {
    render(
      <ExperimentResults
        state={
          {
            stages: { experiment_review: { status: "approved" } },
            context: {
              experiment: {
                verification_reuse: { source_flowgraph_ir_id: "source-ir" },
              },
            },
            simulation: {
              outcome: "passed",
              report_id: "derived-report",
              prediction_checks: [],
              execution_reuse: { mode, report_id: "source-execution" },
            },
          } as unknown as State
        }
      />,
    );
    expect(screen.getByText("source-execution")).toBeTruthy();
    expect(screen.getByText("source-ir")).toBeTruthy();
    expect(
      screen.getByText(
        mode === "remeasured"
          ? /Remeasured saved captures/
          : /Rejudged saved observations/,
      ),
    ).toBeTruthy();
  },
);
