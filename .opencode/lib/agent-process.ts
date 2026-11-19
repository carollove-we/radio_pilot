// Custom tools must connect OpenCode cancellation to their Python processes.
export function spawnPython(
  command: string[],
  options: {
    cwd: string;
    env: Record<string, string | undefined>;
    stdin?: "pipe";
    stdout: "pipe";
    stderr: "pipe";
  },
  abort: AbortSignal,
  document?: unknown,
) {
  abort.throwIfAborted();
  const child = Bun.spawn(
    [command[0], "-m", "gnu_radio_web.agent_process", "--", ...command,
      ...(document === undefined ? [] : ["--document", "-"])],
    document === undefined ? options : { ...options, stdin: new Blob([JSON.stringify(document)]) },
  );
  const stop = () => child.kill("SIGTERM");
  abort.addEventListener("abort", stop, { once: true });
  if (abort.aborted) stop();
  void child.exited.finally(() => abort.removeEventListener("abort", stop));
  return child;
}
