import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, taskPath } from "./api";
import { Badge } from "./Status";
import { AgentActivity, CurrentAgent, type Activity } from "./AgentActivity";
import { MessageMarkdown } from "./MessageMarkdown";
import type { AgentMessage, Question, State } from "./types";
function aborted(error: unknown) {
  return (
    typeof error === "object" &&
    error !== null &&
    "name" in error &&
    error.name === "MessageAbortedError"
  );
}
export function Chat({
  id,
  busy,
  agentStatus = busy ? "running" : "idle",
  onError,
  title = "OpenCode Agent",
}: {
  id: string;
  busy: boolean;
  agentStatus?: string;
  onError: (error: Error) => void;
  title?: string;
}) {
  const [text, setText] = useState("");
  const client = useQueryClient();
  const messages = useQuery({
    queryKey: ["messages", id],
    queryFn: () => api<AgentMessage[]>(taskPath(id) + "/messages"),
  });
  const agents = useQuery({
    queryKey: ["agents", id],
    queryFn: () => api<Activity[]>(taskPath(id) + "/agents"),
    refetchInterval: busy ? 2000 : false,
  });
  const latest = messages.data
    ?.filter((m) => m.info.role === "assistant")
    .at(-1);
  const delegation = latest?.parts
    .slice()
    .reverse()
    .find(
      (p) =>
        p.tool === "task" &&
        ["running", "pending"].includes(p.state?.status || ""),
    );
  const current = agents.data?.find((a) => a.status === "running");
  const plannerTool = latest?.parts
    .slice()
    .reverse()
    .find(
      (p) =>
        p.type === "tool" &&
        p.tool !== "task" &&
        ["running", "pending"].includes(p.state?.status || ""),
    );
  const questions = useQuery({
    queryKey: ["questions", id],
    queryFn: () => api<Question[]>(taskPath(id) + "/questions"),
  });
  const send = useMutation({
    mutationFn: () => api(taskPath(id) + "/messages", "POST", { text }),
    onSuccess: () => {
      setText("");
      void client.invalidateQueries({ queryKey: ["messages", id] });
      void client.invalidateQueries({ queryKey: ["task", id] });
    },
    onError,
  });
  const stop = useMutation({
    mutationFn: () => api(taskPath(id) + "/agent/stop", "POST"),
    onSuccess: () => {
      client.setQueryData<State>(["task", id], (state) =>
        state
          ? {
              ...state,
              agent_status: "stopped",
              agent_running: false,
              status:
                state.status === "running" && !state.runtime_running
                  ? "stopped"
                  : state.status,
            }
          : state,
      );
      for (const key of ["task", "messages", "questions"])
        void client.invalidateQueries({ queryKey: [key, id] });
    },
    onError,
  });
  const stopping = agentStatus === "stopping" || stop.isPending;
  return (
    <div className="chat">
      <div className="chat-heading">
        <div>
          <h3>{title}</h3>
          <small>Questions, explanations and flowgraph design</small>
        </div>
      </div>
      {agentStatus === "stopped" && (
        <p className="notice">
          Agent stopped. Send a message to continue in this project with its
          conversation history.
        </p>
      )}
      {busy && (
        <CurrentAgent
          activity={current}
          delegation={delegation}
          plannerTool={plannerTool}
        />
      )}
      {agents.error && (
        <p className="error">子 Agent 动态：{agents.error.message}</p>
      )}
      <div className="messages">
        {messages.data?.length === 0 && (
          <div className="conversation-welcome">
            <span className="big-icon">∿</span>
            <h2>What can I help you explore?</h2>
            <p>
              Ask a GNU Radio question, discuss a signal, or request a flowgraph
              when you are ready.
            </p>
          </div>
        )}
        {messages.data?.map((m) => (
          <article className={"message " + m.info.role} key={m.info.id}>
            {m.parts.some((p) => p.type === "text" && !p.synthetic) && (
              <small>
                {m.info.role === "user" ? "You" : (m.info.agent ?? "Agent")}
              </small>
            )}
            {m.parts.map((p) =>
              p.type === "text" && !p.synthetic ? (
                m.info.role === "assistant" ? (
                  <MessageMarkdown key={p.id}>{p.text ?? ""}</MessageMarkdown>
                ) : (
                  <p className="message-text" key={p.id}>
                    {p.text}
                  </p>
                )
              ) : p.type !== "tool" ? null : p.tool === "task" ? (
                <AgentActivity
                  key={p.id}
                  id={id}
                  part={p}
                  activity={agents.data?.find(
                    (a) => a.session_id === p.state?.metadata?.sessionId,
                  )}
                />
              ) : (
                <div className="tool-message" key={p.id}>
                  <code>{p.tool}</code>
                  <Badge status={p.state?.status ?? "pending"} />
                  {p.state?.error && <p>{p.state.error}</p>}
                </div>
              ),
            )}
            {aborted(m.info.error) && <small>Turn stopped.</small>}
            {Boolean(m.info.error) && !aborted(m.info.error) && (
              <pre className="error">
                {JSON.stringify(m.info.error, null, 2)}
              </pre>
            )}
          </article>
        ))}
      </div>
      {messages.error && <p className="error">{messages.error.message}</p>}
      {questions.data?.map((q) => (
        <QuestionForm key={q.id} question={q} id={id} onError={onError} />
      ))}
      <form
        className="chat-composer"
        onSubmit={(e) => {
          e.preventDefault();
          if (text.trim() && !busy && !stopping && !send.isPending)
            send.mutate();
        }}
      >
        <textarea
          aria-label="Agent message"
          placeholder="Ask a question or describe what you would like to do…"
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
        <div className="chat-composer-actions">
          <button
            type="button"
            disabled={agentStatus !== "running" || stopping}
            onClick={() => stop.mutate()}
          >
            {stopping ? "Stopping Agent…" : "Stop Agent"}
          </button>
          <button
            className="primary"
            disabled={!text.trim() || busy || stopping || send.isPending}
          >
            Send to Planner
          </button>
        </div>
        <small className="muted composer-note">
          Conversation history is saved. Requirements change only through an
          explicit workflow update.
        </small>
      </form>
    </div>
  );
}
function QuestionForm({
  question,
  id,
  onError,
}: {
  question: Question;
  id: string;
  onError: (e: Error) => void;
}) {
  const [answers, setAnswers] = useState(question.questions.map(() => ""));
  const client = useQueryClient();
  const reply = useMutation({
    mutationFn: () =>
      api(taskPath(id) + "/questions/" + question.id, "POST", {
        answers: answers.map((a) => [a]),
      }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["questions", id] });
      void client.invalidateQueries({ queryKey: ["task", id] });
    },
    onError,
  });
  return (
    <form
      className="question"
      onSubmit={(e) => {
        e.preventDefault();
        reply.mutate();
      }}
    >
      <h4>Planner needs your input</h4>
      {question.questions.map((q, index) => (
        <label key={index}>
          {q.question}
          <input
            list={"answers-" + question.id + index}
            value={answers[index]}
            onChange={(e) =>
              setAnswers((a) =>
                a.map((v, i) => (i === index ? e.target.value : v)),
              )
            }
          />
          <datalist id={"answers-" + question.id + index}>
            {q.options.map((o) => (
              <option key={o.label} value={o.label}>
                {o.description}
              </option>
            ))}
          </datalist>
        </label>
      ))}
      <button disabled={answers.some((a) => !a.trim()) || reply.isPending}>
        Submit answers
      </button>
    </form>
  );
}
