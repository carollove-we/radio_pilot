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
    "Search installed GNU Radio GRC blocks by DSP intent and port/module filters (supports single query or batch queries). Custom EPBs are declared directly in the original IR.",

  async execute(args, context) {
    const runOne = async (q: string) => {
      if (epbQueries.has(q.trim().toLowerCase())) return epbGuidance;
      const command = ["search", q, "--limit", String(args.limit ?? 5)];
      if (args.module) command.push("--module", args.module);
      if (args.input_type) command.push("--input-type", args.input_type);
      if (args.output_type) command.push("--output-type", args.output_type);
      if (args.domain) command.push("--domain", args.domain);
      if (args.concept) command.push("--concept", args.concept);
      return runBlockTool(command, context);
    };
    if (Array.isArray(args.queries) && !args.query) {
      if (args.queries.length === 1) return runOne(args.queries[0]);
      const searches = [];
      for (const q of args.queries) {
        searches.push(JSON.parse(await runOne(q)));
      }
      return JSON.stringify({ searches });
    }
    return runOne(args.query);
  },
});

export const describe = jsonTool("gnu-radio-blocks_describe", {
  description:
    "Return the complete normalized parameter, port, documentation, semantic, and provenance record for one installed GNU Radio block_id (or batch block_ids).",

  async execute(args, context) {
    const state = stateForToolSession(context.worktree, context.sessionID);
    const runOne = async (blockId: string) => {
      if (epbQueries.has(blockId.trim().toLowerCase())) return epbGuidance;
      return readContext(
        state.taskID,
        undefined,
        context,
        undefined,
        undefined,
        undefined,
        args.reread,
        ["--block-id", blockId.trim()],
      );
    };
    if (Array.isArray(args.block_ids) && !args.block_id) {
      if (args.block_ids.length === 1) return runOne(args.block_ids[0]);
      const blocks = [];
      for (const id of args.block_ids) {
        blocks.push(JSON.parse(await runOne(id)));
      }
      return JSON.stringify({ task_id: state.taskID, blocks });
    }
    return runOne(args.block_id);
  },
});
