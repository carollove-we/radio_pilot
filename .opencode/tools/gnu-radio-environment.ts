import path from "node:path";
import { tool } from "@opencode-ai/plugin";
import { spawnPython } from "../lib/agent-process";

export const scan = tool({
  description:
    "Run bounded, read-only GNU Radio, SDR, and audio hardware discovery. Raw hardware serial numbers are never returned; only fingerprints are retained.",
  args: {
    timeout_seconds: tool.schema.number().min(1).max(30).optional(),
  },
  async execute(args, context) {
    const output = path.join(
      context.worktree,
      ".cache/gnu-radio-environment/snapshot.json",
    );
    const child = spawnPython(
      [
        path.join(context.worktree, ".venv/bin/python"),
        "-m",
        "gnu_radio_environment",
        "scan",
        "--output",
        output,
        "--timeout",
        String(args.timeout_seconds ?? 10),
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
      context.abort,
    );
    const [stdout, stderr, exitCode] = await Promise.all([
      new Response(child.stdout).text(),
      new Response(child.stderr).text(),
      child.exited,
    ]);
    if (exitCode !== 0) {
      throw new Error(
        stderr.trim() || `gra-environment exited with ${exitCode}`,
      );
    }
    return stdout.trim();
  },
});
