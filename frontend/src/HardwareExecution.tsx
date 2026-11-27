import { useEffect, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api, taskPath } from "./api";
import type { State } from "./types";
import { Badge } from "./Status";
import { OutputTargets, type OutputTarget } from "./OutputTargets";
import { RunDuration } from "./RunDuration";
import { RunCompletion, type CompletionPolicy } from "./RunCompletion";

type Preflight = {
  preflight_id: string;
  passed: boolean;
  contains_tx: boolean;
  duration_seconds?: number | null;
  expires_at: number;
  checks: { name: string; status: string; evidence: unknown }[];
  binding: {
    flowgraph_ir_id: string;
    termination: string;
    completion_policy?: string;
    devices: unknown[];
    outputs?: OutputTarget[];
    hardware_configuration?: unknown;
  };
};
type HardwareStatus = {
  running: boolean;
  active_run_id?: string;
  active_run?: { status: string };
  preflight: Preflight | null;
  approval: { approval_id: string } | null;
  runtime: {
    run_id: string;
    flowgraph_ir_id: string;
    outcome: string;
    process_outcome?: string;
    output_status?: string;
    duration_seconds?: number | null;
    error: string | null;
    lifecycle: unknown;
    outputs: unknown[];
    runtime: { exit_code: number; elapsed_seconds: number } | null;
  } | null;
};
const labels: Record<string, string> = {
  driver_installed: "Driver installed?",
  device_accessible: "Device accessible?",
  frequency_supported: "Frequency supported?",
  sample_rate_supported: "Sample rate supported?",
  channel_supported: "Channel supported?",
  permissions_valid: "Permissions valid?",
  runtime_environment_ready: "Runtime environment ready?",
};
export function HardwareExecution({ id, state }: { id: string; state: State }) {
  const path = taskPath(id) + "/hardware";
  const [confirmed, setConfirmed] = useState(false);
  const [transmit, setTransmit] = useState(false);
  const [completion, setCompletion] = useState<CompletionPolicy>("auto");
  const [duration, setDuration] = useState<number | null | undefined>(null);
  const current = useQuery({
    queryKey: ["task", id, "hardware"],
    queryFn: () => api<HardwareStatus>(path),
    refetchInterval: 2000,
  });
  const preflight = current.data?.preflight;
  const report = current.data?.runtime;
  const running = current.data?.running;
  useEffect(() => {
    setConfirmed(false);
    setTransmit(false);
  }, [id, state.active_ir?.flowgraph_ir_id, preflight?.preflight_id, duration, completion]);
  const request = {
    completion_policy: completion,
    base_ir_id: state.active_ir?.flowgraph_ir_id,
    ...(state.active_ir?.epoch === undefined
      ? {}
      : { expected_epoch: state.active_ir.epoch }),
    experiment_id: state.context?.experiment?.artifact.experiment_id,
    review_id: state.context?.review?.review_id,
    ...(typeof duration === "number" ? { duration_seconds: duration } : {}),
  };
  const check = useMutation({
    mutationFn: () => api(path + "/preflight", "POST", request),
    onSuccess: () => {
      void current.refetch();
    },
  });
  const start = useMutation({
    mutationFn: async () => {
      const approval = await api<{ approval_id: string }>(
        path + "/approval",
        "POST",
        {
          ...request,
          preflight_id: preflight?.preflight_id,
          confirmed,
          transmit_confirmed: transmit,
        },
      );
      return api(path + "/execution", "POST", {
        ...request,
        preflight_id: preflight?.preflight_id,
        approval_id: approval.approval_id,
      });
    },
    onSuccess: () => {
      setConfirmed(false);
      setTransmit(false);
      void current.refetch();
    },
  });
  const stop = useMutation({
    mutationFn: () => api(path + "/execution/stop", "POST", { run_id: current.data?.active_run_id }),
    onSuccess: () => {
      void current.refetch();
    },
  });
  const ready =
    state.stages.delivery.status === "passed" &&
    state.analysis?.document.route === "release";
  const busy =
    running ||
    state.runtime_running ||
    state.agent_running ||
    check.isPending ||
    start.isPending;
  const completionMatches = (preflight?.binding.completion_policy ?? "auto") === completion || completion === "auto";
  const durationMatches = (preflight?.duration_seconds ?? null) === duration;
  const valid =
    preflight?.passed && durationMatches && completionMatches &&
    preflight.binding.flowgraph_ir_id === state.active_ir?.flowgraph_ir_id &&
    preflight.expires_at * 1000 > Date.now();
  const error = check.error || start.error || stop.error || current.error;
  return (
    <div className="execution-panel">
      <small className="eyebrow">HARDWARE EXECUTION</small>
      <h2>Hardware Preflight</h2>
      <p>
        Deterministic driver queries verify the exact bound device and each
        channel. Preflight opens the device without starting a stream. All seven
        checks must pass before approval.
      </p>
      <RunCompletion value={completion} disabled={!!busy} onChange={setCompletion} />
      <RunDuration disabled={!!busy} invalid={duration === undefined} onChange={setDuration} />
      <button disabled={!ready || !!busy || duration === undefined} onClick={() => check.mutate()}>
        {check.isPending ? "Checking hardware…" : "Run Hardware Preflight"}
      </button>
      {current.data?.active_run_id && <p>Active run: <code>{current.data.active_run_id}</code></p>}
      {report && current.data?.active_run_id && report.run_id !== current.data.active_run_id && (
        <p className="notice">The report below is from a previous run; the active run has not finished.</p>
      )}
      {!ready && (
        <p>
          Complete the reviewed experiment and delivery before hardware
          preflight.
        </p>
      )}
      {preflight && (
        <>
          <table>
            <thead>
              <tr>
                <th>Check</th>
                <th>Result</th>
              </tr>
            </thead>
            <tbody>
              {preflight.checks.map((c) => (
                <tr key={c.name}>
                  <td>{labels[c.name] ?? c.name}</td>
                  <td>
                    <Badge status={c.status} />
                    <details>
                      <summary>Evidence</summary>
                      <pre>{JSON.stringify(c.evidence, null, 2)}</pre>
                    </details>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <details open>
            <summary>Device configuration to approve</summary>
            <pre>{JSON.stringify(preflight.binding.devices, null, 2)}</pre>
          </details>
          {preflight.binding.hardware_configuration && (
            <details>
              <summary>All hardware parameters, defaults and variables</summary>
              <pre>
                {JSON.stringify(
                  preflight.binding.hardware_configuration,
                  null,
                  2,
                )}
              </pre>
            </details>
          )}
          {!valid && (
            <p className="warning">
              {durationMatches && completionMatches
                ? "Preflight is blocked, expired or differs from the current IR. Run preflight again."
                : "Run preflight again for the selected run settings."}
            </p>
          )}
          <OutputTargets outputs={preflight.binding.outputs ?? []} />
          <h3>Explicit Hardware Execution Approval</h3>
          <p>
            Approval is valid for one run. Permission to start expires with
            preflight after five minutes.
            The runner rechecks device capabilities before starting.
          </p>
          <label>
            <input
              type="checkbox"
              checked={confirmed}
              disabled={!valid || !!busy}
              onChange={(e) => setConfirmed(e.target.checked)}
            />
            {preflight.duration_seconds == null
              ? "I approve this hardware configuration until completion or Stop."
              : "I approve this hardware configuration for up to " + preflight.duration_seconds + " seconds."}
          </label>
          {preflight.contains_tx && (
            <label>
              <input
                type="checkbox"
                checked={transmit}
                disabled={!valid || !!busy}
                onChange={(e) => setTransmit(e.target.checked)}
              />
              I explicitly approve RF transmission with this configuration.
            </label>
          )}
          <button
            className="primary"
            disabled={
              !valid ||
              !confirmed ||
              (preflight.contains_tx && !transmit) ||
              !!busy
            }
            onClick={() => start.mutate()}
          >
            Approve and run hardware
          </button>
        </>
      )}
      <button
        disabled={!running || stop.isPending}
        onClick={() => stop.mutate()}
      >
        Stop hardware
      </button>
      <Badge status={running ? (current.data?.active_run?.status ?? "running") : (report?.outcome ?? "pending")} />
      {error && (
        <p role="alert" className="error">
          {error.message}
        </p>
      )}
      {report && (
        <>
          <h3>Hardware Runtime Report</h3>
          <p>Report run: <code>{report.run_id}</code></p>
          <p>Process: {report.process_outcome ?? report.outcome} · Outputs: {report.output_status ?? "unknown"}</p>
          {report.flowgraph_ir_id !== state.active_ir?.flowgraph_ir_id && (
            <p className="warning">This report belongs to an earlier IR.</p>
          )}
          {report.error && <p className="error">{report.error}</p>}
          {report.runtime && (
            <p>
              Exit {report.runtime.exit_code} ·{" "}
              {report.runtime.elapsed_seconds.toFixed(2)} s · host_direct
              {report.duration_seconds != null && <> · Run limit {report.duration_seconds} s</>}
            </p>
          )}
          <pre>
            {JSON.stringify(
              { lifecycle: report.lifecycle, outputs: report.outputs },
              null,
              2,
            )}
          </pre>
          <p>
            Probe evidence, logs and the runtime report are available in
            Artifacts.
          </p>
        </>
      )}
    </div>
  );
}
