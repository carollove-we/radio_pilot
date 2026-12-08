import { jsonTool } from "../lib/json-schema";
import type { ToolContext } from "@opencode-ai/plugin";

async function callRunner(
  taskID: string,
  request: { action: "preflight" | "run" | "stop" | "get"; run_id?: string },
  context: ToolContext,
) {
  const url = new URL(process.env.GRA_WEB_URL ?? "http://127.0.0.1:8010");
  if (
    url.protocol !== "http:" ||
    !["127.0.0.1", "localhost"].includes(url.hostname) ||
    url.username || url.password
  )
    throw new Error("GRA_WEB_URL must point to the local Web Runner");
  const options = {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...request, session_id: context.sessionID }),
    redirect: "error" as const,
    signal: context.abort,
    // Bun's idle timer would otherwise cut off long waits for Runner cleanup.
    ...(request.action === "preflight" ? {} : { timeout: false }),
  };
  const response = await fetch(new URL("/api/tasks/" + taskID + "/agent/run", url), options).catch((error) => {
    context.abort.throwIfAborted();
    throw new Error("Cannot reach the local Web Runner. Start gra-web and check GRA_WEB_URL.", { cause: error });
  });
  const result = await response.json();
  if (!response.ok)
    throw new Error(result.message ?? "Web Runner rejected the request (HTTP " + response.status + ")");
  return JSON.stringify(result);
}

export const run = jsonTool("gnu-radio-runner_run", {
  description:
    "Run the selected delivered flowgraph on direct user request. Call action=preflight first to verify bound files and show the direct output paths and overwrite/append modes, with duration_seconds if requested. Starting replaces this task’s previous logs/report; files are written directly to IR destinations and partial files are kept on failure. Pass question_args verbatim to the native question tool. After approval, call action=run with confirmation_id. wait_policy=auto waits for finite graphs or a duration, otherwise waits for the flowgraph to start and returns running with run_id, or the final report if it ends first. Use background for interactive listening or viewing, even with a duration, so the user can send follow-ups. Report successful startup and end the turn. A startup timeout returns input validation, graph construction, and device readback status. completion_policy controls GUI EOF versus window close. Duration is an independent maximum. Finished calls return logs and verified outputs (including inline content or bounded preview for JSON/CSV/text outputs). Query background results with runner_get.",

  async execute({ task_id, ...request }, context) {
    return callRunner(task_id, request, context);
  },
});

export const stop = jsonTool("gnu-radio-runner_stop", {
  description:
    "Stop a specific run_id on direct request; the latest finished run returns its result. Once a newer run starts, old run IDs return RUN_EXPIRED and cannot stop the new run. Waits for Runner cleanup and returns that run's outcome, output status, stdout and stderr tail, and log paths.",

  async execute({ task_id, run_id }, context) {
    return callRunner(task_id, { action: "stop", run_id }, context);
  },
});

export const get = jsonTool("gnu-radio-runner_get", {
  description:
    "Read a flowgraph run without restarting it. Supply the current run_id, or omit it to discover the active/latest run. Old IDs return RUN_EXPIRED after a newer run starts. Returns starting/running/awaiting_window_close with current logs, or the persisted outcome, verified outputs (with inline content or bounded preview for JSON/CSV/text outputs) and log tails after completion. No output files is a valid result.",
  async execute({ task_id, ...request }, context) {
    return callRunner(task_id, { action: "get", ...request }, context);
  },
});
