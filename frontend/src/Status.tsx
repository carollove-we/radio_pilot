import type { State } from "./types";
export function executionRunning(state: State) {
  return (
    state.agent_running || state.runtime_running || state.status === "running"
  );
}

const labels: Record<string, string> = {
  original_ir: "Design",
  original_review: "1 · Original review",
  experiment: "Core & experiment design",
  experiment_review: "2 · Full experiment review",
  simulation: "Simulation",
  delivery: "Delivery",
};
export function Badge({ status }: { status: string }) {
  return <span className={"badge " + status}>{status}</span>;
}
export function Workflow({ state }: { state: State }) {
  if (state.ir === null && !state.active_ir) return null;
  const additional = state.stages.core_review;
  return (
    <div className="workflow" aria-label="Workflow stages">
      {Object.entries(labels)
        .filter(([id]) => state.stages[id])
        .map(([id, label]) => {
          const s = state.stages[id];
          return (
            <div
              className="stage"
              key={id}
              title={s.artifact_id ?? "No current artifact"}
            >
              <span>{label}</span>
              <Badge status={s.status} />
            </div>
          );
        })}
      {additional?.artifact_id && (
        <details className="additional-review">
          <summary>Additional core review</summary>
          <Badge status={additional.status} />
          <small>{additional.artifact_id}</small>
        </details>
      )}
    </div>
  );
}
export function GateNotice({ state }: { state: State }) {
  return (
    <>
      {state.artifact_diagnostics?.map((d) => (
        <p className="notice error" key={d.path}>
          Artifact unavailable: {d.path}: {d.error}
        </p>
      ))}
      {state.snapshot_stale && (
        <p className="notice">
          Task is busy. Showing the last available state; it will refresh when
          the current operation finishes.
        </p>
      )}
      {state.analysis?.document.route === "blocked" && (
        <div className="notice error">
          Analyst blocked this workflow:
          <pre>{JSON.stringify(state.analysis.document, null, 2)}</pre>
        </div>
      )}
      {state.status === "blocked" && !state.ir && !state.agent_error && (
        <div className="notice warning">
          The Agent stopped before recording an original IR. Check Agent
          messages for the missing requirement or hardware evidence.
        </div>
      )}
      {Boolean(state.agent_error) && (
        <div className="notice error">
          OpenCode blocked:{" "}
          <pre>{JSON.stringify(state.agent_error, null, 2)}</pre>
        </div>
      )}
      {state.hardware.status === "blocked" && (
        <div className="notice error" role="alert">
          <strong>BLOCKED · Required hardware not available.</strong>
          <p>{JSON.stringify(state.hardware.issues)}</p>
        </div>
      )}
      {state.integrity_error && (
        <div className="notice error">
          Artifact verification blocked: {state.integrity_error}
        </div>
      )}
      {Object.values(state.stages).some((s) => s.status === "invalidated") && (
        <div className="notice warning">
          Design changed. Previous review is stale. Simulation clearance
          invalidated.
        </div>
      )}
    </>
  );
}
