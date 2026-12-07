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
          project: { task_id: "task-design", conversation_id: "task-conversation" },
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

it("links whole-experiment reuse to its source design", () => {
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
          },
        } as unknown as State
      }
    />,
  );
  expect(screen.getByText("derived-report")).toBeTruthy();
  expect(screen.getByText("source-ir")).toBeTruthy();
});
