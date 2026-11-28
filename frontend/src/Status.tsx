import { useState, type ReactNode } from "react";
import type { State } from "./types";

export function executionRunning(state: State) {
  return (
    state.agent_running || state.runtime_running || state.status === "running"
  );
}

const labels: Record<string, string> = {
  original_ir: "Design",
  original_review: "Original review",
  experiment: "Experiment design",
  experiment_review: "Experiment review",
  simulation: "Simulation",
  delivery: "Delivery",
};
export function Badge({ status }: { status: string }) {
  return (
    <span className={"badge " + status}>
      {status === "reused"
        ? "Reused"
        : status === "retained"
          ? "Previous evidence"
          : status === "duration_reached"
            ? "Duration reached"
            : status === "awaiting_window_close"
              ? "Waiting for window close"
              : status}
    </span>
  );
}
export function Workflow({ state }: { state: State }) {
  if (!state.designs?.active_design_id && !state.ir && !state.active_ir)
    return null;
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
    </div>
  );
}

function DismissibleNotice({
  label,
  tone,
  role,
  children,
}: {
  label: string;
  tone?: "warning" | "error";
  role?: "alert" | "status";
  children: ReactNode;
}) {
  const [dismissed, setDismissed] = useState(false);
  if (dismissed) return null;
  return (
    <div className={`notice dismissible-notice ${tone ?? ""}`}>
      <div className="notice-content" role={role}>
        {children}
      </div>
      <button
        className="close"
        type="button"
        aria-label={`Dismiss ${label} notice`}
        onClick={() => setDismissed(true)}
      >
        ×
      </button>
    </div>
  );
}

export function GateNotice({
  state,
  onOpenAgent,
}: {
  state: State;
  onOpenAgent?: () => void;
}) {
  const revision = state.active_ir
    ? `${state.active_ir.flowgraph_ir_id}:${state.active_ir.epoch}`
    : state.ir?.artifact?.ir_id;
  const agentError = state.agent_error
    ? JSON.stringify(state.agent_error, null, 2)
    : null;
  const hardwareBlocked = state.hardware.status === "blocked";
  const hardwareIssues =
    hardwareBlocked || state.hardware.status === "invalid"
      ? JSON.stringify(state.hardware.issues)
      : null;
  return (
    <>
      {state.artifact_diagnostics?.map((d) => (
        <DismissibleNotice
          key={JSON.stringify([d.path, d.error])}
          label="artifact unavailable"
          tone="error"
        >
          Artifact unavailable: {d.path}: {d.error}
        </DismissibleNotice>
      ))}
      {state.snapshot_stale && (
        <DismissibleNotice key="busy" label="task busy" role="status">
          Task is busy. Showing the last available state; it will refresh when
          the current operation finishes.
        </DismissibleNotice>
      )}
      {state.analysis?.document.route === "blocked" && (
        <DismissibleNotice
          key={`experiment-blocked:${state.analysis.analysis_id ?? revision}`}
          label="experiment blocked"
          tone="warning"
          role="status"
        >
          Experiment blocked. See the Planner’s report in Agent.
          {onOpenAgent && (
            <>
              {" "}
              <button type="button" onClick={onOpenAgent}>
                Open Agent
              </button>
            </>
          )}
        </DismissibleNotice>
      )}
      {state.status === "blocked" && !state.ir && !state.agent_error && (
        <DismissibleNotice
          key="design-blocked"
          label="design blocked"
          tone="warning"
        >
          The Agent stopped before recording an original IR. Check Agent
          messages for the missing requirement or hardware evidence.
        </DismissibleNotice>
      )}
      {agentError && (
        <DismissibleNotice
          key={`agent-error:${agentError}`}
          label="OpenCode blocked"
          tone="error"
        >
          OpenCode blocked: <pre>{agentError}</pre>
        </DismissibleNotice>
      )}
      {hardwareIssues !== null && (
        <DismissibleNotice
          key={`hardware:${revision}:${state.hardware.status}:${hardwareIssues}`}
          label="hardware binding"
          tone={hardwareBlocked ? "error" : "warning"}
          role="alert"
        >
          <strong>
            {hardwareBlocked
              ? "BLOCKED · Hardware binding is invalid for the design snapshot."
              : "Design hardware configuration requires revision."}
          </strong>
          <p>{hardwareIssues}</p>
        </DismissibleNotice>
      )}
      {state.integrity_error && (
        <DismissibleNotice
          key={`integrity:${revision}:${state.integrity_error}`}
          label="artifact verification"
          tone="error"
        >
          Artifact verification blocked: {state.integrity_error}
        </DismissibleNotice>
      )}
      {Object.values(state.stages).some((s) => s.status === "invalidated") && (
        <DismissibleNotice
          key={`design-changed:${revision}`}
          label="design changed"
          tone="warning"
        >
          Design changed. Previous review is stale. Simulation clearance
          invalidated.
        </DismissibleNotice>
      )}
    </>
  );
}
