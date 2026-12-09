// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { Experiment, ExperimentResults } from "../src/Experiment";
import type { State } from "../src/types";

const { canvas } = vi.hoisted(() => ({ canvas: vi.fn() }));
vi.mock("../src/Canvas", () => ({
  Canvas: (props: any) => {
    canvas(props);
    return <div>{props.ir.nodes.map((n: any) => n.id).join(" → ")}</div>;
  },
}));
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  location.hash = "";
});

it("shows every experiment node in a read-only canvas without edit callbacks", () => {
  const state = {
    context: {
      experiment: {
        simulation_flowgraph: {
          artifact: { ir_id: "experiment" },
          nodes: [{ id: "fixture" }, { id: "processing" }, { id: "capture" }],
          connections: [],
        },
      },
      simulation_ports: { fixture: { inputs: [], outputs: [] } },
    },
  } as unknown as State;
  render(<Experiment state={state} blocks={[]} />);
  expect(screen.getByText("fixture → processing → capture")).toBeTruthy();
  const props = canvas.mock.calls[0][0];
  expect(props.readOnly).toBe(true);
  expect(props.mutate).toBeUndefined();
  expect(props.saveLayout).toBeUndefined();
  expect(props.ports).toBe(state.context?.simulation_ports);
});

it("shows simulation observations and frozen expectations in the experiment results", () => {
  const state = {
    stages: { experiment_review: { status: "approved" } },
    simulation: {
      outcome: "passed",
      report_id: "simulation-1",
      prediction_checks: [
        {
          observed: 0.24998,
          passed: true,
          prediction: {
            asset_id: "output",
            metric: "mean",
            expected: 0.25,
            derivation: "Known magnitude",
          },
        },
      ],
    },
  } as unknown as State;
  render(<ExperimentResults state={state} />);
  expect(
    screen.getByRole("heading", { name: "Experiment results" }),
  ).toBeTruthy();
  expect(screen.getByText("0.24998")).toBeTruthy();
  expect(screen.getByText("0.25")).toBeTruthy();
  expect(screen.getByText("Known magnitude")).toBeTruthy();
  expect(screen.queryByRole("button")).toBeNull();
});

it("groups multi-case simulation outputs and failure diagnostics per case", () => {
  const state = {
    stages: { experiment_review: { status: "approved" } },
    context: {
      rerun_fallback: {
        failed_stage: "prediction",
        failed_case_ids: ["noise-only"],
        reason: "Derived rerun failed 1/2 frozen predictions in case(s) noise-only.",
      },
    },
    simulation: {
      outcome: "measurement_failed",
      report_id: "dsp-simulation-report-multi",
      runtime: { execution_mode: "bubblewrap" },
      prediction_checks: [
        {
          case_id: "ideal",
          observed: 0.25,
          passed: true,
          prediction: {
            asset_id: "wav_output",
            metric: "mean",
            expected: 0.25,
            abs_tolerance: 0.001,
            derivation: "Tone magnitude",
          },
        },
        {
          case_id: "noise-only",
          observed: null,
          passed: false,
          prediction: {
            asset_id: "wav_output",
            metric: "mean",
            expected: 0.02,
            derivation: "Noise floor",
          },
        },
      ],
      cases: [
        {
          id: "ideal",
          report: {
            outcome: "passed",
            runtime: { exit_code: 0, timed_out: false },
            outputs: [{ asset_id: "wav_output", exists: true, bytes: 512 }],
            prediction_checks: [
              {
                observed: 0.25,
                passed: true,
                prediction: {
                  asset_id: "wav_output",
                  metric: "mean",
                  expected: 0.25,
                  abs_tolerance: 0.001,
                  derivation: "Tone magnitude",
                },
              },
            ],
          },
        },
        {
          id: "noise-only",
          report: {
            outcome: "measurement_failed",
            runtime: { exit_code: 0, timed_out: false },
            outputs: [{ asset_id: "wav_output", exists: false, bytes: 0 }],
            measurement: { status: "failed", error: "noise case error" },
            prediction_checks: [
              {
                observed: null,
                passed: false,
                prediction: {
                  asset_id: "wav_output",
                  metric: "mean",
                  expected: 0.02,
                  derivation: "Noise floor",
                },
              },
            ],
          },
        },
      ],
    },
  } as unknown as State;
  render(<ExperimentResults state={state} />);
  expect(screen.getByText("1 / 2 checks passed · 2 cases · 1 failed · bubblewrap")).toBeTruthy();
  expect(screen.getByText("ideal")).toBeTruthy();
  expect(screen.getAllByText("noise-only").length).toBeGreaterThanOrEqual(1);
  expect(screen.getByText("512 B")).toBeTruthy();
  expect(screen.getByText("noise case error")).toBeTruthy();
  expect(screen.getByText("0.25 (±0.001)")).toBeTruthy();
  expect(screen.getByText(/Method rerun fell back to experiment design/)).toBeTruthy();
  expect(screen.queryByRole("button")).toBeNull();
});
