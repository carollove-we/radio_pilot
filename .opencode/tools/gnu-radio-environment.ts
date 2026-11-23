import { jsonTool } from "../lib/json-schema";
import path from "node:path";
import { spawnPython } from "../lib/agent-process";

export const scan = jsonTool("gnu-radio-environment_scan", {
  description:
    "Run bounded, read-only GNU Radio, SDR, IIO, and audio discovery. IIO auto-discovers USB/network contexts; supply iio_uris (e.g. ip:192.168.2.1) to connect explicit contexts without mDNS. Returns read-only IIO rf_capabilities (frequency_available, sampling_frequency_available, and FIR enable/decimation-interpolation/taps/group-delay status) alongside exact URI and hardware serial. Bind IIO blocks to the returned exact URI and choose frequencies/rates within rf_capabilities. No tuning or streaming.",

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
        ...(args.iio_uris ?? []).flatMap((uri: string) => ["--iio-uri", uri]),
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
