import path from "node:path"
import { tool } from "@opencode-ai/plugin"

export const emit = tool({
  description:
    "Record a candidate GNU Radio flowgraph IR after block search and environment scan. This checks snapshot identity and block existence only; it deliberately does not validate ports, rates, parameters, connectivity, or runtime safety.",
  args: {
    document_json: tool.schema
      .string()
      .describe("Complete JSON object using schema_version gnu-radio-candidate-ir/v0"),
  },
  async execute(args, context) {
    const child = Bun.spawn(
      [
        "/usr/bin/python3",
        "-m",
        "gnu_radio_candidate_ir",
        "--document",
        args.document_json,
      ],
      {
        cwd: context.worktree,
        env: {
          ...process.env,
          PYTHONPATH: path.join(context.worktree, "src"),
        },
        stdout: "pipe",
        stderr: "pipe",
      },
    )
    const [stdout, stderr, exitCode] = await Promise.all([
      new Response(child.stdout).text(),
      new Response(child.stderr).text(),
      child.exited,
    ])
    if (exitCode !== 0) {
      throw new Error(stderr.trim() || `gra-candidate-ir exited with ${exitCode}`)
    }
    return stdout.trim()
  },
})
