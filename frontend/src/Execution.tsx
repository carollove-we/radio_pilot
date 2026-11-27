import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api, taskPath } from "./api";
import type { State } from "./types";
import { Badge } from "./Status";
import { HardwareExecution } from "./HardwareExecution";
import { OutputTargets, graphOutputs } from "./OutputTargets";
import { RunDuration } from "./RunDuration";
import { RunCompletion, type CompletionPolicy } from "./RunCompletion";

type ExecutionReport = {
  run_id: string;
  flowgraph_ir_id: string;
  outcome: string;
  duration_seconds?: number | null;
  process_outcome?: string;
  output_status?: string;
  runtime: {
    elapsed_seconds: number;
    exit_code: number;
    execution_mode: string;
  } | null;
  outputs: unknown[];
};

export function Execution({ id, state }: { id: string; state: State }) {
  if (
    state.ir?.hardware_binding?.required ||
    state.ir?.nodes.some((n) =>
      /^(uhd_|soapy_|osmosdr_|iio_|audio_)/.test(n.block_id),
    )
  ) {
    return <HardwareExecution id={id} state={state} />;
  }
  return <OfflineExecution id={id} state={state} />;
}

function OfflineExecution({ id, state }: { id: string; state: State }) {
  const path = taskPath(id) + "/execution";
  const [completion, setCompletion] = useState<CompletionPolicy>("auto");
  const [duration, setDuration] = useState<number | null | undefined>(null);
  const current = useQuery({
    queryKey: ["task", id, "execution"],
    queryFn: () =>
      api<{ running: boolean; active_run_id?: string; active_run?: {status: string}; report: ExecutionReport | null }>(path),
    refetchInterval: 2000,
  });
  const start = useMutation({
    mutationFn: () =>
      api(path, "POST", {
        completion_policy: completion,
        base_ir_id: state.active_ir?.flowgraph_ir_id,
        ...(state.active_ir?.epoch === undefined
          ? {}
          : { expected_epoch: state.active_ir.epoch }),
        experiment_id: state.context?.experiment?.artifact.experiment_id,
        review_id: state.context?.review?.review_id,
        ...(typeof duration === "number" ? { duration_seconds: duration } : {}),
      }),
    onSuccess: () => {
      void current.refetch();
    },
  });
  const stop = useMutation({
    mutationFn: () => api(path + "/stop", "POST", { run_id: current.data?.active_run_id }),
    onSuccess: () => {
      void current.refetch();
    },
  });
  const report = current.data?.report;
  const running = current.data?.running;
  const busy = Boolean(running || state.runtime_running || state.agent_running || start.isPending);
  const ready =
    state.stages.delivery.status === "passed" &&
    state.analysis?.document.route === "release";
  return (
    <div className="execution-panel">
      <small className="eyebrow">DELIVERED FLOWGRAPH</small>
      <h2>Execute the final graph</h2>
      <p>
        Runs the delivered Python with its original input files and outputs on
        this computer. It stops at EOF, window close, Stop or the selected time
        limit. Finite graphs close their Qt window at EOF in Auto mode; keep
        the window open with the completion setting. All reviews, passing DSP predictions and the release report are
        required.
      </p>
      <OutputTargets outputs={graphOutputs(state.ir)} />
      <RunCompletion value={completion} disabled={!!busy} onChange={setCompletion} />
      <RunDuration disabled={busy} invalid={duration === undefined} onChange={setDuration} />
      <div className="execution-actions">
        <button
          className="primary"
          disabled={!ready || busy || duration === undefined}
          onClick={() => start.mutate()}
        >
          Run final flowgraph
        </button>
        <button
          disabled={!running || stop.isPending}
          onClick={() => stop.mutate()}
        >
          Stop execution
        </button>
        <Badge status={running ? (current.data?.active_run?.status ?? "running") : (report?.outcome ?? "pending")} />
      </div>
      {current.data?.active_run_id && <p>Active run: <code>{current.data.active_run_id}</code></p>}
      {report && current.data?.active_run_id && report.run_id !== current.data.active_run_id && (
        <p className="notice">The report below is from a previous run; the active run has not finished.</p>
      )}
      {!ready && (
        <p>Complete the reviewed experiment and delivery before execution.</p>
      )}
      {(start.error || stop.error || current.error) && (
        <p role="alert" className="error">
          {(start.error || stop.error || current.error)?.message}
        </p>
      )}
      {report && (
        <>
          <p>Report run: <code>{report.run_id}</code></p>
          <p>Process: {report.process_outcome ?? report.outcome} · Outputs: {report.output_status ?? "unknown"}</p>
          {report.runtime && <p>
            Exit {report.runtime.exit_code} ·{" "}
            {report.runtime.elapsed_seconds.toFixed(2)} s ·{" "}
            {report.runtime.execution_mode}
            {report.duration_seconds != null && <> · Run limit {report.duration_seconds} s</>}
          </p>}
          {report.flowgraph_ir_id !== state.active_ir?.flowgraph_ir_id && (
            <p className="warning">This report belongs to an earlier IR.</p>
          )}
          <details>
            <summary>Output measurements</summary>
            <pre>{JSON.stringify(report.outputs, null, 2)}</pre>
          </details>
          <p>Logs and the execution report are available in Artifacts.</p>
        </>
      )}
    </div>
  );
}
