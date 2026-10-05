import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, taskPath } from "./api";
import { Badge } from "./Status";
import type { AgentMessage, Question } from "./types";
export function Chat({
  id,
  busy,
  onError,
}: {
  id: string;
  busy: boolean;
  onError: (error: Error) => void;
}) {
  const [text, setText] = useState("");
  const client = useQueryClient();
  const messages = useQuery({
    queryKey: ["messages", id],
    queryFn: () => api<AgentMessage[]>(taskPath(id) + "/messages"),
  });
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
  return (
    <div className="chat">
      <div className="chat-heading">
        <h3>OpenCode Agent</h3>
        <small>Planner · Reviewer · Analyst</small>
      </div>
      <div className="messages">
        {messages.data?.map((m) => (
          <article className={"message " + m.info.role} key={m.info.id}>
            {m.parts.some((p) => p.type === "text" && !p.synthetic) && (
              <small>
                {m.info.role === "user" ? "You" : (m.info.agent ?? "Agent")}
              </small>
            )}
            {m.parts
              .filter((p) => p.type === "text" && !p.synthetic)
              .map((p) => (
                <p key={p.id}>{p.text}</p>
              ))}
            {m.parts
              .filter((p) => p.type === "tool")
              .map((p) => (
                <div className="tool-message" key={p.id}>
                  <code>{p.tool}</code>
                  <Badge status={p.state?.status ?? "pending"} />
                  {p.state?.error && <p>{p.state.error}</p>}
                </div>
              ))}
            {Boolean(m.info.error) && (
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
        onSubmit={(e) => {
          e.preventDefault();
          send.mutate();
        }}
      >
        <textarea
          aria-label="Agent message"
          placeholder="Describe a change or answer the Planner…"
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
        <button
          className="primary"
          disabled={!text.trim() || busy || send.isPending}
        >
          Send to Planner
        </button>
      </form>
      <small className="muted">
        User messages and follow-up answers are recorded in the trusted
        TaskSpec. Planner inferences retain their own source.
      </small>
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
