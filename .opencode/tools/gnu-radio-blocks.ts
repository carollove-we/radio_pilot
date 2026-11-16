import { jsonTool } from "../lib/json-schema";
import path from "node:path";
import type { ToolContext } from "@opencode-ai/plugin";
import { spawnPython } from "../lib/agent-process";
import { readContext } from "../lib/context-reader";
import { stateForToolSession } from "../lib/task-state";

const epbQueries = new Set(["epy_block", "embedded python block", "epb"]);
const epbGuidance = JSON.stringify({
  block_id: "epy_block",
  status: "embedded_python",
  message: "Declare the EPB in the original IR with embedded_python source and ports. Read an existing EPB from the current IR by its instance ID.",
  submit_tool: "gnu-radio-flowgraph-ir_emit",
});

async function runBlockTool(
  args: string[],
  context: ToolContext,
): Promise<string> {
  const worktree = context.worktree;
  const child = spawnPython(
    [
      path.join(worktree, ".venv/bin/python"),
      "-m",
      "gnu_radio_block_search",
      ...args,
    ],
    {
      cwd: worktree,
      env: {
        ...process.env,
        PYTHONPATH: path.join(worktree, "src"),
      },
      stdout: "pipe",
      stderr: "pipe",
    },
    context.abort,
  );
  const [stdout, stderr, exitCode] = await Promise.all([
    new Response(child.stdout).text(),
    new Response(child.stderr).text(),
    child.exited,
  ]);
  if (exitCode !== 0) {
    throw new Error(stderr.trim() || `gra-blocks exited with ${exitCode}`);
  }
  return stdout.trim();
}

export const search = jsonTool("gnu-radio-blocks_search", {
  description:
    "Search installed GNU Radio GRC blocks by DSP intent and port/module filters. Custom EPBs are declared directly in the original IR.",

  async execute(args, context) {
    if (epbQueries.has(args.query.trim().toLowerCase())) return epbGuidance;
    const command = ["search", args.query, "--limit", String(args.limit ?? 10)];
    if (args.module) command.push("--module", args.module);
    if (args.input_type) command.push("--input-type", args.input_type);
    if (args.output_type) command.push("--output-type", args.output_type);
    if (args.domain) command.push("--domain", args.domain);
    if (args.concept) command.push("--concept", args.concept);
    return runBlockTool(command, context);
  },
});

export const describe = jsonTool("gnu-radio-blocks_describe", {
  description:
    "Return the complete normalized parameter, port, documentation, semantic, and provenance record for one installed GNU Radio block ID.",

  async execute(args, context) {
    if (epbQueries.has(args.block_id.trim().toLowerCase())) return epbGuidance;
    const state = stateForToolSession(context.worktree, context.sessionID);
    return readContext(
      state.taskID,
      undefined,
      context,
      undefined,
      undefined,
      undefined,
      args.reread,
      ["--block-id", args.block_id],
    );
  },
});
