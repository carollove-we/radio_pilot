import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, taskPath } from "./api";
import type { State } from "./types";
import type { Tab } from "./store";
import { Badge } from "./Status";
export function ArtifactViewer({
  id,
  tab,
  state,
}: {
  id: string;
  tab: Tab;
  state: State;
}) {
  const files = useQuery({
    queryKey: ["artifacts", id],
    queryFn: () =>
      api<{ path: string; bytes: number }[]>(taskPath(id) + "/artifacts"),
  });
  const [selected, setSelected] = useState("");
  const expected: Record<string, string> = {
    TaskSpec: "task-spec.json",
    IR: "flowgraph-ir.json",
    "DSP Core": "dsp-core.json",
    Experiment: "dsp-experiment.json",
  };
  const available =
    files.data?.filter((f) =>
      tab === "Generated GRC"
        ? f.path.endsWith(".grc")
        : tab === "Generated Python"
          ? f.path.endsWith(".py")
          : tab === "Logs"
            ? f.path.endsWith(".log")
            : true,
    ) ?? [];
  useEffect(() => {
    const preferred =
      expected[tab] ??
      (tab === "Generated GRC"
        ? available.find((f) =>
            f.path.startsWith("generated/" + state.active_ir?.flowgraph_ir_id),
          )?.path
        : tab === "Generated Python"
          ? available.find((f) =>
              f.path.startsWith(
                "compilations/" + state.active_ir?.flowgraph_ir_id,
              ),
            )?.path
          : undefined);
    setSelected(preferred ?? available[0]?.path ?? "");
  }, [tab, files.data, state.active_ir?.flowgraph_ir_id]);
  const content = useQuery({
    queryKey: ["artifact", id, selected, state.active_ir?.epoch],
    queryFn: () =>
      api<{ content: string; sha256: string; read_only: boolean }>(
        taskPath(id) + "/artifact?path=" + encodeURIComponent(selected),
      ),
    enabled: !!selected,
  });
  return (
    <div className="artifact-viewer">
      <div className="artifact-toolbar">
        <select
          aria-label="Artifact path"
          value={selected}
          onChange={(e) => setSelected(e.target.value)}
        >
          {available.map((f) => (
            <option key={f.path} value={f.path}>
              {f.path}
            </option>
          ))}
        </select>
        <span className="badge">Read only</span>
      </div>
      {["Generated Python", "Generated GRC"].includes(tab) && (
        <p className="notice">
          Generated Python / GRC is an artifact. Flowgraph IR is the source of
          truth.
        </p>
      )}
      {content.data && (
        <>
          <div className="artifact-identity">
            <strong>SHA-256</strong> <code>{content.data.sha256}</code>
          </div>
          <pre className="code-viewer" tabIndex={0}>
            {content.data.content}
          </pre>
        </>
      )}
      {content.error && <p className="error">{content.error.message}</p>}
      {!selected && (
        <div className="empty">
          <h3>No artifact yet</h3>
          <p>Continue the reviewed workflow to produce this artifact.</p>
        </div>
      )}
    </div>
  );
}
export function Simulation({ state }: { state: State }) {
  const report = state.simulation as {
    outcome: string;
    report_id: string;
    runtime: { execution_mode: string };
    prediction_checks: {
      observed: unknown;
      passed: boolean;
      prediction: {
        asset_id: string;
        metric: string;
        minimum?: number;
        maximum?: number;
        expected?: unknown;
        value_type?: string;
        units?: string;
      };
    }[];
  } | null;
  const checks = report?.prediction_checks ?? [];
  const experiment = state.context?.experiment as
    | {
        document?: { simulation_plan?: Record<string, unknown> };
        artifact?: Record<string, unknown>;
        simulation_flowgraph?: { assets: unknown[] };
      }
    | undefined;
  const plan = experiment?.document?.simulation_plan;
  return (
    <div className="simulation-page">
      <h2>DSP core simulation</h2>
      <p className="notice">
        Simulation validates only the approved DSP core under the frozen test
        condition.
      </p>
      <p className="muted">
        Hardware, SDR drivers, RF behavior, real-time timing and QT windows
        require separate validation.
      </p>
      <section className="simulation-summary">
        <Badge status={state.stages.simulation.status} />
        <strong>
          {checks.filter((c) => c.passed).length} / {checks.length} predictions
          matched
        </strong>
        <small>
          {report?.runtime.execution_mode ?? "Awaiting execution"} ·{" "}
          {report?.report_id ?? "No current simulation report"}
        </small>
      </section>
      {checks.length > 0 && (
        <table className="comparison-table" aria-label="Prediction comparisons">
          <thead>
            <tr>
              <th>Output / metric</th>
              <th>Frozen range</th>
              <th>Observed</th>
              <th>Result</th>
            </tr>
          </thead>
          <tbody>
            {checks.map((c, index) => (
              <tr key={index}>
                <td>
                  <small>{c.prediction.asset_id}</small>
                  <strong>{c.prediction.metric}</strong>
                  <small>
                    {c.prediction.value_type ?? "number"} {c.prediction.units}
                  </small>
                </td>
                <td>
                  {"expected" in c.prediction
                    ? JSON.stringify(c.prediction.expected)
                    : `${c.prediction.minimum} … ${c.prediction.maximum}`}
                </td>
                <td>
                  {c.observed === undefined ||
                  (c.observed === null && c.prediction.value_type !== "null")
                    ? "Unavailable"
                    : JSON.stringify(c.observed)}
                </td>
                <td>
                  <Badge status={c.passed ? "passed" : "failed"} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <div className="result-grid">
        <section>
          <h4>Experiment identity</h4>
          <pre>{JSON.stringify(experiment?.artifact ?? {}, null, 2)}</pre>
        </section>
        <section>
          <h4>Core and experiment approval</h4>
          <pre>
            {JSON.stringify(
              {
                core_id: state.stages.dsp_core?.artifact_id,
                experiment_review: state.stages.experiment_review,
                ...(state.stages.core_review?.artifact_id
                  ? { additional_core_review: state.stages.core_review }
                  : {}),
              },
              null,
              2,
            )}
          </pre>
        </section>
      </div>
      {[
        "input_basis",
        "fixtures",
        "assets",
        "adapter_nodes",
        "measurement_program",
        "predictions",
      ].map((key) => (
        <details key={key}>
          <summary>
            {key === "predictions"
              ? "Frozen prediction and tolerances"
              : key.replaceAll("_", " ")}
          </summary>
          <pre>{JSON.stringify(plan?.[key] ?? null, null, 2)}</pre>
        </details>
      ))}
      <details>
        <summary>Frozen fixture hashes</summary>
        <pre>
          {JSON.stringify(
            experiment?.simulation_flowgraph?.assets ?? [],
            null,
            2,
          )}
        </pre>
      </details>
      <h3>Captured output and comparison</h3>
      <pre>
        {JSON.stringify(
          state.simulation ?? { status: state.stages.simulation.status },
          null,
          2,
        )}
      </pre>
      <details>
        <summary>Runtime log</summary>
        <pre>{state.simulation_log ?? "No current runtime log"}</pre>
      </details>
      {Boolean(state.delivery) && (
        <>
          <h3>Delivery</h3>
          <pre>{JSON.stringify(state.delivery, null, 2)}</pre>
        </>
      )}
    </div>
  );
}
