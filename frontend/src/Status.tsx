import type { State } from "./types";
export function executionRunning(state: State) {
  return (
    state.agent_running || state.runtime_running || state.status === "running"
  );
}

const labels: Record<string, string> = {
  task_spec: "TaskSpec",
  original_ir: "Original IR",
  original_review: "Original review",
  dsp_core: "DSP core",
  core_review: "Core review (optional)",
  experiment: "Experiment",
  experiment_review: "Experiment review",
  simulation: "Simulation",
  delivery: "Delivery",
};
export function Badge({ status }: { status: string }) {
  return <span className={"badge " + status}>{status}</span>;
}
export function Workflow({ state }: { state: State }) {
  return (
    <div className="workflow" aria-label="Workflow stages">
      {Object.entries(state.stages).map(([id, s]) => (
        <div
          className="stage"
          key={id}
          title={s.artifact_id ?? "No current artifact"}
        >
          <span>{labels[id]}</span>
          <Badge status={s.status} />
        </div>
      ))}
    </div>
  );
}
export function GateNotice({ state }: { state: State }) {
  return (
    <>
      {state.artifact_diagnostics?.map(d => <p className="notice error" key={d.path}>Artifact unavailable: {d.path}: {d.error}</p>)}
      {state.snapshot_stale && <p className="notice">Task is busy. Showing the last available state; it will refresh when the current operation finishes.</p>}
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
