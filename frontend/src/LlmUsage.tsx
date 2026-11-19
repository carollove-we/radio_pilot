import { useQuery } from "@tanstack/react-query";
import { api, taskPath } from "./api";

type Tokens = {
  calls: number;
  missing_usage: number;
  incomplete_reasons?: Record<string, number>;
  missing_output_breakdown: number;
  input_tokens: number;
  output_tokens: number;
  reasoning_tokens: number;
  other_output_tokens: number;
  total_tokens: number;
  known: Record<
    | "input_tokens"
    | "output_tokens"
    | "reasoning_tokens"
    | "other_output_tokens"
    | "total_tokens",
    number
  >;
};

type UsageSummary = Tokens & { roles: Array<Tokens & { role: string }> };

const roles: Record<string, string> = {
  "gnu-radio-block-planner": "Planner",
  "dsp-reviewer": "Reviewer",
  "simulation-analyst": "Analyst",
  title: "Title generation",
  compaction: "Context compaction",
  summary: "Summary",
};
const series = [
  ["input_tokens", "Input", "input"],
  ["reasoning_tokens", "Reasoning", "reasoning"],
  ["other_output_tokens", "Other output", "output"],
] as const;
const format = (value: number) => value.toLocaleString();

export function LlmUsage({ id, active }: { id: string; active: boolean }) {
  const usage = useQuery({
    queryKey: ["llm-usage", id, active],
    queryFn: () => api<UsageSummary>(taskPath(id) + "/llm-usage"),
    refetchOnMount: "always",
    refetchInterval: active ? 2000 : false,
  });
  const result = usage.data;
  const max = Math.max(
    1,
    ...(result?.roles ?? []).flatMap((role) =>
      series.map(([key]) => role[key]),
    ),
  );
  return (
    <section className="llm-usage" aria-label="Conversation token usage">
      <header>
        <h2>Conversation token usage</h2>
        {result && result.calls > 0 && (
          <p>
            <strong>
              {result.known.total_tokens ? format(result.total_tokens) : "—"}
            </strong>{" "}
            recorded tokens
            <span> · {format(result.calls)} model {result.calls === 1 ? "call" : "calls"}</span>
          </p>
        )}
      </header>
      {usage.isPending && <p>Loading usage…</p>}
      {usage.error && (
        <p className="error" role="alert">
          {usage.error.message}
        </p>
      )}
      {result?.calls === 0 && (
        <p>Usage is recorded for new model calls. This conversation has no usage records yet.</p>
      )}
      {result && result.calls > 0 && (
        <>
          {(result.missing_usage > 0 ||
            result.missing_output_breakdown > 0) && (
            <p className="notice">
              {result.missing_usage > 0 &&
                `${format(result.missing_usage)} calls have incomplete usage because the provider did not return token counts. `}
              {result.missing_output_breakdown > 0 &&
                `${format(result.missing_output_breakdown)} calls lack an output split.`}
            </p>
          )}
          {result.missing_usage > 0 && result.incomplete_reasons && (
            <p className="notice">
              {Object.entries(result.incomplete_reasons).map(([reason, count]) =>
                `${({ aborted: "Cancelled", transport_error: "Transport error", timeout: "Timed out",
                  stream_incomplete: "Incomplete stream", http_error: "HTTP error", context_overflow: "Context overflow",
                  provider_error: "Provider error", unknown: "Unspecified" } as Record<string, string>)[reason] ?? reason}: ${format(count)}`
              ).join(" · ")}
              . Totals include only reported usage; missing counts are unknown.
            </p>
          )}
          <ul className="usage-roles" aria-label="Tokens by role">
            {result.roles.map((role) => {
              const name = roles[role.role] ?? role.role;
              return (
                <li key={role.role} className="usage-role">
                  <h3>
                    {name} <small>{format(role.calls)} calls</small>
                  </h3>
                  {series.map(([key, label, kind]) => {
                    const unknown = role.known[key] === 0;
                    return (
                      <div className="usage-bar-row" key={key}>
                        <span>{label}</span>
                        <div className="usage-bar-track" aria-hidden="true">
                          <div
                            className={"usage-bar " + kind}
                            style={{ width: (role[key] / max) * 100 + "%" }}
                          />
                        </div>
                        <span className="usage-value">
                          {unknown ? "—" : format(role[key])}
                        </span>
                      </div>
                    );
                  })}
                </li>
              );
            })}
          </ul>
        </>
      )}
    </section>
  );
}
