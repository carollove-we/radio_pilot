import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { expect, it, vi } from "vitest";
import { collectUsage, usageHeader } from "../../.opencode/lib/llm-usage";

const begin = {
  root_session_id: "ses_root",
  session_id: "ses_child",
  conversation_id: "task-1234567890abcdef",
  task_id: "task-aaaaaaaaaaaaaaaa",
  task_name: "Finite offline design",
  epoch: 6,
  stage: "experiment_design",
  role: "simulation-analyst",
  provider: "test",
  model: "reasoning-model",
  user_message_id: "msg_test",
  context_limit: 1048576,
  output_limit: 65536,
};

it("records each retry, joins split finish and usage, and preserves request and SSE bytes", async () => {
  const directory = await mkdtemp(path.join(tmpdir(), "gra-llm-usage-"));
  try {
    const calls = collectUsage(directory);
    const body = JSON.stringify({
      max_tokens: 8192,
      messages: [{ content: "private" }],
    });
    const first = JSON.stringify({
      error: { type: "rate_limit", message: "private response" },
    });
    const sse = [
      'data: {"choices":[{"finish_reason":"length"}]}\r\n\r\n',
      'data: {"choices":[],"usage":{"prompt_tokens":110,"completion_tokens":20,"completion_tokens_details":{"reasoning_tokens":17}}}\n\n',
      "data: [DONE]\n\n",
    ].join("");
    const data = new TextEncoder().encode(sse);
    const fetcher = vi
      .fn()
      .mockResolvedValueOnce(new Response(first, { status: 429 }))
      .mockResolvedValueOnce(
        new Response(
          new ReadableStream({
            start(controller) {
              controller.enqueue(data.slice(0, 11));
              controller.enqueue(data.slice(11, 75));
              controller.enqueue(data.slice(75));
              controller.close();
            },
          }),
          { headers: { "Content-Type": "text/event-stream" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            choices: [{ finish_reason: "stop" }],
            usage: { prompt_tokens: 4, completion_tokens: 2 },
          }),
        ),
      );
    const send = calls.fetchFor(fetcher);
    const id = calls.begin(begin);
    const init = {
      method: "POST",
      headers: { [usageHeader]: id, Authorization: "Bearer local" },
      body,
    };
    const a = await send("https://provider.test/v1/chat/completions", init);
    expect(a.status).toBe(429);
    expect(await a.text()).toBe(first);
    expect(
      await (
        await send("https://provider.test/v1/chat/completions", init)
      ).text(),
    ).toBe(sse);
    calls.retry("ses_child", {
      attempt: 2,
      message: "rate limit",
      next: 12345,
    });
    const next = calls.begin({ ...begin, epoch: 7 });
    await (
      await send("https://provider.test/v1/chat/completions", {
        ...init,
        headers: { [usageHeader]: next },
      })
    ).json();

    expect(fetcher.mock.calls[0][1].body).toBe(body);
    expect(fetcher.mock.calls[0][1].headers.get("Authorization")).toBe(
      "Bearer local",
    );
    expect(
      fetcher.mock.calls.every(
        ([, request]) => !request.headers.has(usageHeader),
      ),
    ).toBe(true);
    const raw = await readFile(
      path.join(
        directory,
        ".cache/gnu-radio-usage",
        begin.conversation_id + ".jsonl",
      ),
      "utf8",
    );
    expect(raw).not.toMatch(/private|Bearer/);
    const records = raw
      .trim()
      .split("\n")
      .map((line) => JSON.parse(line));
    expect(records).toHaveLength(3);
    expect(new Set(records.map((record) => record.call_id)).size).toBe(3);
    expect(records[0]).toMatchObject({ ...begin, output_limit: 8192 });
    expect(records[0]).toMatchObject({
      invocation_id: id,
      attempt: 1,
      finish_reason: "http_error",
      error_code: "rate_limit",
      input_tokens: null,
      reasoning_tokens: null,
    });
    expect(records[1]).toMatchObject({
      invocation_id: id,
      attempt: 2,
      retry: { sdk_retry: 1, host_retry: 0, reason: "rate_limit" },
      input_tokens: 110,
      output_tokens: 20,
      reasoning_tokens: 17,
      other_output_tokens: 3,
      total_tokens: 130,
      finish_reason: "length",
    });
    expect(records[2]).toMatchObject({
      invocation_id: next,
      epoch: 7,
      attempt: 1,
      finish_reason: "stop",
      total_tokens: 6,
      reasoning_tokens: null,
      other_output_tokens: null,
      retry: { sdk_retry: 0, host_retry: 2, next_at_ms: 12345 },
    });
    expect(
      records.every(
        (record) =>
          Number.isInteger(record.latency_ms) && record.latency_ms >= 0,
      ),
    ).toBe(true);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

it("logs explicit context overflow and cancellation once even without a finish frame", async () => {
  const directory = await mkdtemp(path.join(tmpdir(), "gra-llm-cancel-"));
  try {
    const calls = collectUsage(directory);
    const overflow = new Response(
      JSON.stringify({
        error: {
          code: "context_length_exceeded",
          message: "maximum context length",
        },
      }),
      { status: 400 },
    );
    const transport = vi
      .fn()
      .mockResolvedValueOnce(overflow)
      .mockResolvedValueOnce(
        new Response(new ReadableStream(), {
          headers: { "Content-Type": "text/event-stream" },
        }),
      );
    const send = calls.fetchFor(transport);
    const first = await send("https://provider.test", {
      headers: { [usageHeader]: calls.begin(begin) },
    });
    expect((await first.json()).error.code).toBe("context_length_exceeded");
    const signal = new AbortController();
    const second = await send("https://provider.test", {
      signal: signal.signal,
      headers: { [usageHeader]: calls.begin(begin) },
    });
    signal.abort();
    await second.body?.cancel();
    const raw = await readFile(
      path.join(
        directory,
        ".cache/gnu-radio-usage",
        begin.conversation_id + ".jsonl",
      ),
      "utf8",
    );
    const records = raw
      .trim()
      .split("\n")
      .map((line) => JSON.parse(line));
    expect(records.map((record) => record.finish_reason)).toEqual([
      "context_overflow",
      "aborted",
    ]);
    expect(records.every((record) => record.total_tokens === null)).toBe(true);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});
