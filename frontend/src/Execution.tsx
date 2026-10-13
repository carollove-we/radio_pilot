import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api, taskPath } from "./api";
import type { State } from "./types";
import { Badge } from "./Status";
import { HardwareExecution } from "./HardwareExecution";

type ExecutionReport = {
  run_id: string;
  flowgraph_ir_id: string;
  outcome: string;
  screenshot: string | null;
  runtime: {
    elapsed_seconds: number;
    exit_code: number;
    execution_mode: string;
  };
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
  const [duration, setDuration] = useState(10);
  const path = taskPath(id) + "/execution";
  const current = useQuery({
    queryKey: ["task", id, "execution"],
    queryFn: () =>
      api<{ running: boolean; report: ExecutionReport | null }>(path),
  });
  const start = useMutation({
    mutationFn: () =>
      api(path, "POST", {
        base_ir_id: state.active_ir?.flowgraph_ir_id,
        experiment_id: state.context?.experiment?.artifact.experiment_id,
        review_id: state.context?.review?.review_id,
        timeout_seconds: Math.max(30, duration + 10),
        gui_duration_seconds: duration,
      }),
    onSuccess: () => {
      void current.refetch();
    },
  });
  const stop = useMutation({
    mutationFn: () => api(path + "/stop", "POST"),
    onSuccess: () => {
      void current.refetch();
    },
  });
  const report = current.data?.report;
  const running = current.data?.running;
  const ready =
    state.stages.delivery.status === "passed" &&
    state.analysis?.document.route === "release";
  return (
    <div className="execution-panel">
      <small className="eyebrow">DELIVERED FLOWGRAPH</small>
      <h2>Execute the final graph</h2>
      <p>
        Runs the delivered Python with its original input files and outputs on
        this computer. All reviews, passing DSP predictions and the release
        report are required.
      </p>
      <label>
        QtGUI observation duration (seconds)
        <input
          aria-label="QtGUI observation duration"
          type="number"
          min={1}
          max={300}
          value={duration}
          onChange={(e) => setDuration(Number(e.target.value))}
        />
      </label>
      <div className="execution-actions">
        <button
          className="primary"
          disabled={
            !ready ||
            Boolean(running) ||
            state.runtime_running ||
            state.agent_running ||
            start.isPending ||
            duration < 1 ||
            duration > 300
          }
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
        <Badge status={running ? "running" : (report?.outcome ?? "pending")} />
      </div>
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
          <p>
            Exit {report.runtime.exit_code} ·{" "}
            {report.runtime.elapsed_seconds.toFixed(2)} s ·{" "}
            {report.runtime.execution_mode}
          </p>
          {report.flowgraph_ir_id !== state.active_ir?.flowgraph_ir_id && (
            <p className="warning">This report belongs to an earlier IR.</p>
          )}
          {report.screenshot && (
            <img
              className="execution-screenshot"
              alt="Rendered QtGUI frequency spectrum"
              src={"/api" + path + "/" + report.run_id + "/screenshot"}
            />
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
