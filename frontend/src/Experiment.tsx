import { Canvas } from "./Canvas";
import { Badge } from "./Status";
import type { Block, State } from "./types";

type PredictionCheck = {
  case_id?: string;
  observed: unknown;
  passed: boolean;
  prediction: {
    metric: string;
    asset_id: string;
    expected?: unknown;
    minimum?: number;
    maximum?: number;
    abs_tolerance?: number;
    rel_tolerance?: number;
    units?: string;
    derivation?: string;
  };
};

type SimulationOutput = {
  case_id?: string;
  asset_id: string;
  exists?: boolean;
  bytes?: number;
  allow_empty?: boolean;
  measurement_error?: string;
};

type CaseReport = {
  outcome: string;
  runtime?: {
    exit_code?: number | null;
    timed_out?: boolean;
    execution_mode?: string;
    failure_kind?: string;
  };
  outputs?: SimulationOutput[];
  measurement?: {
    status?: string;
    error?: string;
    reason?: string;
  };
  prediction_checks?: PredictionCheck[];
};

type SimulationReport = {
  outcome: string;
  report_id: string;
  runtime?: { execution_mode?: string; exit_code?: number | null };
  outputs?: SimulationOutput[];
  measurement?: { status?: string; error?: string };
  prediction_checks: PredictionCheck[];
  cases?: Array<{ id: string; report: CaseReport }>;
};

type CaseGroup = {
  id: string;
  outcome: string;
  exitCode?: number | null;
  timedOut?: boolean;
  failureKind?: string;
  measurementError?: string;
  outputs: SimulationOutput[];
  checks: PredictionCheck[];
};

function formatBytes(bytes?: number) {
  if (typeof bytes !== "number" || !Number.isFinite(bytes)) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function formatExpected(prediction: PredictionCheck["prediction"]) {
  if ("expected" in prediction) {
    const base = JSON.stringify(prediction.expected);
    const tolerances: string[] = [];
    if (typeof prediction.abs_tolerance === "number") {
      tolerances.push(`±${prediction.abs_tolerance}`);
    }
    if (typeof prediction.rel_tolerance === "number") {
      tolerances.push(`±${(prediction.rel_tolerance * 100).toFixed(2)}%`);
    }
    return tolerances.length ? `${base} (${tolerances.join(", ")})` : base;
  }
  return `${prediction.minimum} … ${prediction.maximum}`;
}

function buildCaseGroups(report: SimulationReport): CaseGroup[] | null {
  if (Array.isArray(report.cases) && report.cases.length > 0) {
    return report.cases.map((item) => ({
      id: item.id,
      outcome: item.report.outcome,
      exitCode: item.report.runtime?.exit_code,
      timedOut: item.report.runtime?.timed_out,
      failureKind: item.report.runtime?.failure_kind,
      measurementError: item.report.measurement?.error,
      outputs: item.report.outputs ?? [],
      checks: item.report.prediction_checks ?? [],
    }));
  }
  const checks = report.prediction_checks ?? [];
  const hasCaseIds = checks.some((check) => Boolean(check.case_id));
  if (!hasCaseIds) return null;
  const groups = new Map<string, CaseGroup>();
  for (const check of checks) {
    const caseId = check.case_id || "default";
    let group = groups.get(caseId);
    if (!group) {
      group = {
        id: caseId,
        outcome: "passed",
        outputs: [],
        checks: [],
      };
      groups.set(caseId, group);
    }
    group.checks.push(check);
    if (!check.passed) group.outcome = "prediction_mismatch";
  }
  for (const output of report.outputs ?? []) {
    if (!output.case_id) continue;
    const group = groups.get(output.case_id);
    if (group) group.outputs.push(output);
  }
  return [...groups.values()];
}

function PredictionItem({
  check,
  showCase = false,
}: {
  check: PredictionCheck;
  showCase?: boolean;
}) {
  return (
    <section className="prediction-result">
      <div className="prediction-head">
        <strong>{check.prediction.metric}</strong>
        <Badge status={check.passed ? "passed" : "failed"} />
      </div>
      <small>
        {showCase && check.case_id && `Case ${check.case_id} · `}
        {check.prediction.asset_id}
        {check.prediction.units ? ` · ${check.prediction.units}` : ""}
      </small>
      <p>
        Observed: <code>{JSON.stringify(check.observed)}</code>
      </p>
      <p>
        Expected: <code>{formatExpected(check.prediction)}</code>
      </p>
      {check.prediction.derivation && (
        <details>
          <summary>Derivation</summary>
          <p>{check.prediction.derivation}</p>
        </details>
      )}
    </section>
  );
}

export function Experiment({
  state,
  blocks,
  onOpenAgent,
  onInspect,
}: {
  state: State;
  blocks: Block[];
  onOpenAgent?: () => void;
  onInspect?: (id: string | null) => void;
}) {
  const graph = state.context?.experiment?.simulation_flowgraph;
  const retained = state.stages?.experiment?.status === "retained";
  const retainedReason = state.context?.retained_reason;
  if (!graph)
    return (
      <div className="empty">
        <h2>
          {retained ? "Previous experiment evidence" : "No experiment yet"}
        </h2>
        <p>
          {retained
            ? typeof retainedReason === "string"
              ? retainedReason
              : "Previous evidence is retained. Original review must confirm its applicability before it can be used for the current design."
            : "No experiment has been submitted for this design. Its complete simulation graph will appear here after Analyst submits it."}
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
      onInspect={onInspect}
      ports={state.context?.simulation_ports}
    />
  );
}

export function ExperimentResults({ state }: { state: State }) {
  const report = state.simulation as SimulationReport | null;
  const groups = report ? buildCaseGroups(report) : null;
  const checks = report?.prediction_checks ?? [];
  const passedChecks = checks.filter((check) => check.passed).length;
  const failedCases = groups
    ? groups.filter((group) => group.outcome !== "passed")
    : [];
  const rerunFallback = state.context?.rerun_fallback as
    | {
        reason?: string;
        failed_stage?: string;
        failed_case_ids?: string[];
      }
    | undefined;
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
      {rerunFallback && (
        <div className="notice warning">
          <strong>Method rerun fell back to experiment design</strong>
          {rerunFallback.failed_case_ids?.length ? (
            <p>
              Failed cases:{" "}
              <code>{rerunFallback.failed_case_ids.join(", ")}</code>
            </p>
          ) : null}
          {rerunFallback.reason && <p>{rerunFallback.reason}</p>}
        </div>
      )}
      {!report ? (
        <p className="muted">
          {state.stages.simulation?.status === "retained"
            ? "Previous results await an applicability decision."
            : "No simulation result yet."}
        </p>
      ) : (
        <>
          <div className="simulation-overview">
            <p>
              Simulation <Badge status={report.outcome} />
            </p>
            {checks.length > 0 && (
              <small className="simulation-metrics-summary">
                {passedChecks} / {checks.length} checks passed
                {groups ? ` · ${groups.length} cases` : ""}
                {failedCases.length > 0
                  ? ` · ${failedCases.length} failed`
                  : ""}
                {report.runtime?.execution_mode
                  ? ` · ${report.runtime.execution_mode}`
                  : ""}
              </small>
            )}
            <small className="muted">{report.report_id}</small>
          </div>
          {state.context?.experiment?.verification_reuse && (
            <p className="notice">
              Existing experiment evidence applies to the current design after
              Original review. Source IR:{" "}
              <code>
                {
                  state.context.experiment.verification_reuse
                    .source_flowgraph_ir_id
                }
              </code>
              .
            </p>
          )}
          {groups ? (
            <div className="case-results-list" aria-label="Simulation cases">
              {groups.map((group) => {
                const groupPassed = group.checks.filter((c) => c.passed).length;
                const missingOutputs = group.outputs
                  .filter(
                    (output) =>
                      output.exists === false ||
                      (!output.bytes && !output.allow_empty),
                  )
                  .map((output) => output.asset_id);
                const failed = group.outcome !== "passed";
                return (
                  <details
                    className={
                      "case-card " + (failed ? "case-failed" : "case-passed")
                    }
                    key={group.id}
                    open
                  >
                    <summary className="case-card-summary">
                      <span className="case-card-title">
                        <strong>{group.id}</strong>
                        <small className="muted">
                          {groupPassed}/{group.checks.length}
                        </small>
                      </span>
                      <Badge status={group.outcome} />
                    </summary>
                    <div className="case-card-body">
                      {failed &&
                        (group.exitCode !== undefined ||
                          group.timedOut ||
                          group.failureKind) && (
                          <p className="case-diagnostic">
                            {group.exitCode !== undefined &&
                              group.exitCode !== null && (
                                <span>
                                  Exit code <code>{group.exitCode}</code>
                                </span>
                              )}
                            {group.timedOut && <span>Timed out</span>}
                            {group.failureKind && (
                              <span>
                                Kind <code>{group.failureKind}</code>
                              </span>
                            )}
                          </p>
                        )}
                      {missingOutputs.length > 0 && (
                        <p className="case-diagnostic error">
                          Missing outputs:{" "}
                          <code>{missingOutputs.join(", ")}</code>
                        </p>
                      )}
                      {group.measurementError && (
                        <pre className="case-error error">
                          {group.measurementError}
                        </pre>
                      )}
                      {group.outputs.length > 0 && (
                        <div className="case-outputs">
                          {group.outputs.map((output) => {
                            const missing =
                              output.exists === false ||
                              (!output.bytes && !output.allow_empty);
                            return (
                              <span
                                className={
                                  "case-output-pill" +
                                  (missing ? " missing" : "")
                                }
                                key={output.asset_id}
                              >
                                <code>{output.asset_id}</code>
                                <small>
                                  {missing
                                    ? "missing"
                                    : formatBytes(output.bytes)}
                                </small>
                              </span>
                            );
                          })}
                        </div>
                      )}
                      {group.checks.map((check, index) => (
                        <PredictionItem key={index} check={check} />
                      ))}
                    </div>
                  </details>
                );
              })}
            </div>
          ) : (
            checks.map((check, index) => (
              <PredictionItem key={index} check={check} showCase />
            ))
          )}
        </>
      )}
    </div>
  );
}
