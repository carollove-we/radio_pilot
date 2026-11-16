import { jsonTool } from "../lib/json-schema";
import type { ToolContext } from "@opencode-ai/plugin";

async function callRunner(
  taskID: string,
  request: { action: "preflight" | "run" | "stop" },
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
    "Run the selected delivered flowgraph on direct user request. Call action=preflight first, with duration_seconds if requested. Pass question_args verbatim to the native question tool. After approval, call action=run with confirmation_id. With an approved time limit, this waits for cleanup and returns runtime logs and outcome. Without a time limit, it returns started as soon as the Runner accepts the run.",

  async execute({ task_id, ...request }, context) {
    return callRunner(task_id, request, context);
  },
});

export const stop = jsonTool("gnu-radio-runner_stop", {
  description:
    "Stop the selected design's running flowgraph on direct request. Waits for Runner cleanup and returns that run's stdout and stderr, outcome and log paths. Long streams are returned as tails.",

  async execute({ task_id }, context) {
    return callRunner(task_id, { action: "stop" }, context);
  },
});
