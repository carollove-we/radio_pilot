import { afterEach, expect, it, vi } from "vitest";
import { scan } from "../../.opencode/tools/gnu-radio-environment";

const spawn = vi.hoisted(() => vi.fn());
vi.mock("../../.opencode/lib/agent-process", () => ({ spawnPython: spawn }));

const context = {
  worktree: new URL("../..", import.meta.url).pathname,
  sessionID: "iio-tools-test",
  agent: "gnu-radio-block-planner",
  abort: new AbortController().signal,
} as any;

afterEach(() => vi.clearAllMocks());

it("forwards explicit IIO contexts through the existing read-only scan tool", async () => {
  spawn.mockReturnValue({
    stdout: new Response('{"devices":[]}').body,
    stderr: new Response("").body,
    exited: Promise.resolve(0),
  });
  await scan.execute({ iio_uris: ["ip:192.0.2.1", "usb:1.2.3"], timeout_seconds: 5 } as never, context);
  expect(spawn).toHaveBeenCalledOnce();
  const args = spawn.mock.calls[0][0];
  expect(args).toContain("gnu_radio_environment");
  expect(args.slice(-6)).toEqual(["--timeout", "5", "--iio-uri", "ip:192.0.2.1", "--iio-uri", "usb:1.2.3"]);
});

it("rejects default, XML and control-character URI arguments before starting a process", async () => {
  for (const uri of ["", "ip:", "usb:", "xml:/tmp/fake.xml", "ip:host\n", "ip:host\0"])
    await expect(scan.execute({ iio_uris: [uri] } as never, context)).rejects.toThrow();
  expect(spawn).not.toHaveBeenCalled();
});
