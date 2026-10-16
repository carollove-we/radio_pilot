// The cancellation tests execute a Bun host helper with a mocked runtime.
declare const Bun: {
  spawn(command: string[], options: unknown): {
    kill(signal: string): void;
    exited: Promise<number>;
    stdout: ReadableStream;
    stderr: ReadableStream;
    stdin: { write(value: string): void; end(): void };
  };
  file(path: string): { exists(): Promise<boolean> };
};
