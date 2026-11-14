import { constants, closeSync, mkdirSync, openSync, writeSync } from "node:fs";
import { randomUUID } from "node:crypto";
import path from "node:path";

export const usageHeader = "x-gnu-radio-local-call";
const token = (value: unknown): number | null =>
  typeof value === "number" && Number.isSafeInteger(value) && value >= 0
    ? value
    : null;
export const declaredLimit = (value: unknown) => token(value) || null;

export type CallContext = {
  root_session_id: string;
  session_id: string;
  conversation_id: string;
  task_id: string;
  task_name: string;
  epoch: number | null;
  stage: string;
};

type Begin = CallContext & {
  role: string;
  provider: string;
  model: string;
  user_message_id: string;
  context_limit: number | null;
  output_limit: number | null;
};

type Retry = { attempt: number; reason: string; next_at_ms: number | null };
type Invocation = {
  id: string;
  begin: Begin;
  attempt: number;
  ended: string | null;
  error: string | null;
  touched: number;
  retry: Retry | null;
};

type ProviderEvent = {
  model?: unknown;
  usage?: {
    prompt_tokens?: unknown;
    completion_tokens?: unknown;
    total_tokens?: unknown;
    completion_tokens_details?: { reasoning_tokens?: unknown };
  } | null;
  choices?: { finish_reason?: unknown }[];
  error?: { code?: unknown; type?: unknown; message?: unknown };
};

const brief = (value: unknown) =>
  typeof value === "string" &&
  /^[a-zA-Z0-9_][a-zA-Z0-9_.:/-]{0,127}$/.test(value)
    ? value
    : null;

export function providerError(event: ProviderEvent, status: number | null) {
  const error = event?.error;
  const code = brief(error?.code) ?? brief(error?.type);
  const message = typeof error?.message === "string" ? error.message : "";
  if (
    /context[_ -]?(?:length|window)[_ -]?(?:exceeded|overflow)|contextoverflow/i.test(
      code ?? "",
    ) ||
    /maximum context length|context (?:length|window) (?:exceeded|is)|context overflow|prompt is too (?:long|large)|input is too long/i.test(
      message,
    )
  )
    return "context_overflow";
  if (status === 429 || /rate.?limit/i.test(code ?? "")) return "rate_limit";
  if (status !== null && status >= 500) return "provider_unavailable";
  return code ?? (status === null ? "provider_error" : "http_" + status);
}

export function responseMetrics(event: ProviderEvent) {
  const usage = event?.usage;
  const input = token(usage?.prompt_tokens);
  const output = token(usage?.completion_tokens);
  const reportedReasoning = token(
    usage?.completion_tokens_details?.reasoning_tokens,
  );
  const reasoning = output === 0 ? 0 : reportedReasoning;
  return {
    model: brief(event?.model),
    finish:
      (Array.isArray(event?.choices)
        ? event.choices
            .map((choice) => brief(choice?.finish_reason))
            .find(Boolean)
        : null) ?? null,
    usage: {
      input_tokens: input,
      output_tokens: output,
      reasoning_tokens: reasoning,
      other_output_tokens:
        output !== null && reasoning !== null && reasoning <= output
          ? output - reasoning
          : null,
      total_tokens:
        token(usage?.total_tokens) ??
        (input !== null && output !== null ? input + output : null),
    },
  };
}

function append(worktree: string, conversation: string, record: object) {
  if (!/^task-[0-9a-f]{16}$/.test(conversation)) return;
  const directory = path.join(worktree, ".cache", "gnu-radio-usage");
  mkdirSync(directory, { recursive: true, mode: 0o700 });
  // One short O_APPEND write per attempt, independent of design locks.
  const file = openSync(
    path.join(directory, conversation + ".jsonl"),
    constants.O_NOFOLLOW |
      constants.O_WRONLY |
      constants.O_CREAT |
      constants.O_APPEND,
    0o600,
  );
  try {
    const line = Buffer.from(JSON.stringify(record) + "\n");
    if (writeSync(file, line) !== line.length)
      throw new Error("Incomplete usage write");
  } finally {
    closeSync(file);
  }
}

export function collectUsage(worktree: string) {
  const invocations = new Map<string, Invocation>();
  const retryBySession = new Map<string, Retry>();
  let warned = false;

  function warn() {
    if (warned) return;
    warned = true;
    console.warn(
      "GNU Radio LLM usage could not be recorded for at least one request",
    );
  }

  function begin(context: Begin) {
    const now = Date.now();
    for (const [id, current] of invocations) {
      if (now - current.touched > 3_600_000) invocations.delete(id);
    }
    const id = randomUUID();
    // A host retry creates a new LLM invocation. SDK retries reuse this invocation ID.
    const retry =
      context.role !== "title"
        ? (retryBySession.get(context.session_id) ?? null)
        : null;
    if (retry) retryBySession.delete(context.session_id);
    invocations.set(id, {
      id,
      begin: context,
      attempt: 0,
      ended: null,
      error: null,
      touched: now,
      retry,
    });
    return id;
  }

  function retry(
    session: string,
    status: { attempt: number; message?: string; next?: number },
  ) {
    if (!Number.isSafeInteger(status.attempt) || status.attempt < 1) return;
    const reason = providerError({ error: { message: status.message } }, null);
    retryBySession.set(session, {
      attempt: status.attempt,
      reason:
        reason !== "provider_error"
          ? reason
          : /429|rate limit/i.test(status.message ?? "")
            ? "rate_limit"
            : "host_retry",
      next_at_ms: token(status.next),
    });
  }

  function fetchFor(fetcher: typeof fetch): typeof fetch {
    return (async (input: RequestInfo | URL, init?: RequestInit) => {
      const headers = new Headers(
        init?.headers ?? (input instanceof Request ? input.headers : undefined),
      );
      const id = headers.get(usageHeader);
      if (!id) return fetcher(input, init);
      headers.delete(usageHeader);
      const pending = invocations.get(id);
      const requestInit = { ...init, headers };
      if (!pending) return fetcher(input, requestInit);
      const invocation = pending;

      const startedAt = Date.now();
      const clock = performance.now();
      const sdkSignal = requestInit.signal;
      const attempt = ++invocation.attempt;
      invocation.touched = startedAt;
      const previousFinish = invocation.ended;
      const previousError = invocation.error;
      let httpStatus: number | null = null;
      let providerModel: string | null = null;
      let finish: string | null = null;
      let errorCode: string | null = null;
      let used = responseMetrics({}).usage;
      let recorded = false;
      let outputLimit = invocation.begin.output_limit;
      if (typeof init?.body === "string") {
        try {
          const request = JSON.parse(init.body);
          outputLimit =
            declaredLimit(
              request.max_completion_tokens ??
                request.max_tokens ??
                request.max_output_tokens,
            ) ?? outputLimit;
        } catch {
          // Preserve the SDK's exact request body.
        }
      }

      function observe(raw: string) {
        try {
          const item = JSON.parse(raw) as ProviderEvent;
          if (!item || typeof item !== "object") return;
          const metrics = responseMetrics(item);
          providerModel = metrics.model ?? providerModel;
          finish = metrics.finish ?? finish;
          // Finish and usage can arrive in separate chunks.
          if (item.usage) used = metrics.usage;
          if (item.error) errorCode = providerError(item, httpStatus);
        } catch {
          // Keep-alives and unknown frames pass through to the SDK.
        }
      }

      const interrupted = () => {
        const reason = sdkSignal?.reason;
        return reason?.name === "TimeoutError" ||
          /timed out/i.test(reason?.message ?? "")
          ? "timeout"
          : sdkSignal?.aborted
            ? "aborted"
            : "transport_error";
      };
      const aborted = () => complete(finish ?? interrupted());
      function complete(result: string) {
        if (recorded) return;
        recorded = true;
        requestInit.signal?.removeEventListener("abort", aborted);
        invocation.ended = result;
        invocation.error = errorCode;
        invocation.touched = Date.now();
        try {
          append(worktree, invocation.begin.conversation_id, {
            schema_version: "llm-call/v1",
            call_id: randomUUID(),
            invocation_id: invocation.id,
            ...invocation.begin,
            output_limit: outputLimit,
            provider_model: providerModel,
            attempt,
            retry: {
              sdk_retry: attempt - 1,
              host_retry: invocation.retry?.attempt ?? 0,
              reason: previousError ?? invocation.retry?.reason ?? null,
              previous_finish_reason: previousFinish,
              next_at_ms: invocation.retry?.next_at_ms ?? null,
            },
            started_at_ms: startedAt,
            ended_at_ms: invocation.touched,
            latency_ms: Math.round(performance.now() - clock),
            http_status: httpStatus,
            finish_reason: result,
            error_code: errorCode,
            ...used,
          });
        } catch {
          warn();
        }
      }

      let response: Response;
      try {
        response = await fetcher(input, requestInit);
      } catch (error) {
        complete(interrupted());
        throw error;
      }
      httpStatus = response.status;
      if (requestInit.signal?.aborted) aborted();
      else
        requestInit.signal?.addEventListener("abort", aborted, { once: true });
      if (!response.body) {
        complete(response.ok ? "unknown" : "http_error");
        return response;
      }
      try {
        const stream = response.headers
          .get("content-type")
          ?.includes("text/event-stream");
        const decoder = new TextDecoder();
        let buffer = "";
        const reader = response.body.getReader();
        const wrapped = new ReadableStream<Uint8Array>(
          {
            async pull(controller) {
              try {
                const part = await reader.read();
                if (part.done) {
                  if (stream) {
                    consume(decoder.decode() + "\n");
                  } else if (buffer) {
                    observe(buffer + decoder.decode());
                  }
                  if (!response.ok)
                    errorCode ??= providerError({}, response.status);
                  complete(endReason());
                  controller.close();
                } else {
                  if (stream)
                    consume(decoder.decode(part.value, { stream: true }));
                  else if (buffer.length < 2_000_000)
                    buffer += decoder.decode(part.value, { stream: true });
                  controller.enqueue(part.value);
                }
              } catch (error) {
                complete(interrupted());
                controller.error(error);
              }
            },
            async cancel(reason) {
              complete(finish ?? "aborted");
              await reader.cancel(reason);
            },
          },
          { highWaterMark: 0 },
        );
        return new Response(wrapped, {
          status: response.status,
          statusText: response.statusText,
          headers: response.headers,
        });

        function endReason() {
          if (errorCode === "context_overflow") return errorCode;
          if (!response.ok) return "http_error";
          if (errorCode) return "provider_error";
          return finish ?? (stream ? "stream_incomplete" : "unknown");
        }

        function consume(chunk: string) {
          buffer += chunk;
          const lines = buffer.split(/\r?\n/);
          buffer = lines.pop() ?? "";
          for (const line of lines) {
            if (!line.startsWith("data:")) continue;
            const value = line.slice(5).trim();
            if (value === "[DONE]") complete(endReason());
            else if (value.length <= 2_000_000) observe(value);
          }
          if (buffer.length > 2_000_000) buffer = "";
        }
      } catch {
        warn();
        return response;
      }
    }) as typeof fetch;
  }

  return {
    begin,
    retry,
    idle: (session: string) => retryBySession.delete(session),
    fetchFor,
    warn,
  };
}
