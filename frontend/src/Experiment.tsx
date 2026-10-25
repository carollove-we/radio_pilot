import { Canvas } from "./Canvas";
import { Badge } from "./Status";
import type { Block, IR, InstancePorts, State } from "./types";

export function Experiment({
  state,
  blocks,
  onOpenAgent,
}: {
  state: State;
  blocks: Block[];
  onOpenAgent?: () => void;
}) {
  const experiment = state.context?.experiment as
    { simulation_flowgraph?: IR } | undefined;
  const graph = experiment?.simulation_flowgraph;
  if (!graph)
    return (
      <div className="empty">
        <h2>No experiment yet</h2>
        <p>
          No experiment has been submitted for this design. Its complete
          simulation graph will appear here after Analyst submits it.
        </p>
        {state.agent_status === "stopped" && (
          <p>
            The Agent is stopped. Continue in Agent to finish experiment design.
          </p>
        )}
        {onOpenAgent && <button onClick={onOpenAgent}>Open Agent</button>}
      </div>
    );
  return (
    <Canvas
      ir={graph}
      registry={blocks}
      layout={null}
      readOnly
      ports={state.context?.simulation_ports as InstancePorts | undefined}
    />
  );
}

export function ExperimentResults({ state }: { state: State }) {
  const report = state.simulation as {
    outcome: string;
    report_id: string;
    prediction_checks: {
      observed: unknown;
      passed: boolean;
      prediction: {
        metric: string;
        asset_id: string;
        expected?: unknown;
        minimum?: number;
        maximum?: number;
        derivation: string;
      };
    }[];
  } | null;
  return (
    <div className="experiment-results">
      <h3>Experiment results</h3>
      <p className="notice">
        Read only · Complete simulation graph. Execution requires independent
        experiment approval.
      </p>
      <p>
        Review{" "}
        <Badge status={state.stages.experiment_review?.status ?? "pending"} />
      </p>
      {!report ? (
        <p className="muted">No simulation result yet.</p>
      ) : (
        <>
          <p>
            Simulation <Badge status={report.outcome} />
          </p>
          <small>{report.report_id}</small>
          {report.prediction_checks.map((check, index) => (
            <section className="prediction-result" key={index}>
              <strong>{check.prediction.metric}</strong>{" "}
              <Badge status={check.passed ? "passed" : "failed"} />
              <small>{check.prediction.asset_id}</small>
              <p>
                Observed: <code>{JSON.stringify(check.observed)}</code>
              </p>
              <p>
                Expected:{" "}
                <code>
                  {"expected" in check.prediction
                    ? JSON.stringify(check.prediction.expected)
                    : `${check.prediction.minimum} … ${check.prediction.maximum}`}
                </code>
              </p>
              <details>
                <summary>Derivation</summary>
                <p>{check.prediction.derivation}</p>
              </details>
            </section>
          ))}
        </>
      )}
    </div>
  );
}
