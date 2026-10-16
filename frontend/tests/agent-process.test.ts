import { afterEach, expect, it, vi } from "vitest";
import { spawnPython } from "../../.opencode/lib/agent-process";

afterEach(() => vi.unstubAllGlobals());

it("connects the host abort signal to the Python supervisor", async () => {
  let exit!: (code: number) => void;
  const child = {
    kill: vi.fn(),
    exited: new Promise<number>((resolve) => {
      exit = resolve;
    }),
  };
  const spawn = vi.fn((_command: string[], _options: unknown) => child);
  vi.stubGlobal("Bun", { spawn });
  const controller = new AbortController();
  const command = [
    "/project/.venv/bin/python",
    "-m",
    "gnu_radio_dsp_experiment",
    "run",
  ];
  spawnPython(
    command,
    { cwd: "/project", env: {}, stdout: "pipe", stderr: "pipe" },
    controller.signal,
  );
  expect(spawn.mock.calls[0][0]).toEqual([
    command[0],
    "-m",
    "gnu_radio_web.agent_process",
    "--",
    ...command,
  ]);
  controller.abort();
  expect(child.kill).toHaveBeenCalledWith("SIGTERM");
  exit(130);
  await child.exited;
});

it("does not start a tool after cancellation was already requested", () => {
  const spawn = vi.fn();
  vi.stubGlobal("Bun", { spawn });
  const controller = new AbortController();
  controller.abort();
  expect(() =>
    spawnPython(
      ["python"],
      { cwd: "/project", env: {}, stdout: "pipe", stderr: "pipe" },
      controller.signal,
    ),
  ).toThrow();
  expect(spawn).not.toHaveBeenCalled();
});
