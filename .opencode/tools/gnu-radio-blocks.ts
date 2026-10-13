import path from "node:path";
import { tool, type ToolContext } from "@opencode-ai/plugin";
import { spawnPython } from "../lib/agent-process";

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

export const search = tool({
  description:
    "Search installed GNU Radio GRC blocks by natural-language DSP intent and optional port/module filters. Returns ranked candidates with match evidence and a catalog snapshot ID.",
  args: {
    query: tool.schema
      .string()
      .describe("DSP operation or desired block behavior"),
    limit: tool.schema.number().int().min(1).max(30).optional(),
    module: tool.schema.string().optional(),
    input_type: tool.schema.string().optional(),
    output_type: tool.schema.string().optional(),
    domain: tool.schema.enum(["stream", "message"]).optional(),
    concept: tool.schema.string().optional(),
  },
  async execute(args, context) {
    const command = ["search", args.query, "--limit", String(args.limit ?? 10)];
    if (args.module) command.push("--module", args.module);
    if (args.input_type) command.push("--input-type", args.input_type);
    if (args.output_type) command.push("--output-type", args.output_type);
    if (args.domain) command.push("--domain", args.domain);
    if (args.concept) command.push("--concept", args.concept);
    return runBlockTool(command, context);
  },
});

export const describe = tool({
  description:
    "Return the complete normalized parameter, port, documentation, semantic, and provenance record for one installed GNU Radio block ID.",
  args: {
    block_id: tool.schema
      .string()
      .describe("Exact block ID returned by gnu-radio-blocks_search"),
  },
  async execute(args, context) {
    return runBlockTool(["describe", args.block_id], context);
  },
});
