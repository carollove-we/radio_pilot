import { useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { api, taskPath } from "./api";
import { Composer } from "./Composer";
import { Badge } from "./Status";
import { AgentActivity, CurrentAgent, type Activity } from "./AgentActivity";
import { MessageMarkdown } from "./MessageMarkdown";
import type { AgentMessage, Question, State } from "./types";
type MessagePage = { messages: AgentMessage[]; next_before: string | null };
function page(value?: MessagePage | AgentMessage[]): MessagePage {
  return Array.isArray(value)
    ? { messages: value, next_before: null }
    : (value ?? { messages: [], next_before: null });
}
function mergeMessages(messages: AgentMessage[]) {
  return [
    ...new Map(messages.map((message) => [message.info.id, message])).values(),
  ].sort((left, right) => left.info.id.localeCompare(right.info.id));
}
function visiblePart(part: AgentMessage["parts"][number]) {
  return (
    part.type === "tool" ||
    (part.type === "text" && !part.synthetic && Boolean(part.text?.trim()))
  );
}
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
  state,
  onError,
  title = "Radio Pilot",
  visible = true,
  loading = false,
  hasDesign = false,
}: {
  id: string;
  state: Pick<
    State,
    | "agent_running"
    | "agent_status"
    | "runtime_running"
    | "flowgraph_running"
    | "snapshot_stale"
    | "agent_available"
  >;
  onError: (error: Error) => void;
  title?: string;
  visible?: boolean;
  loading?: boolean;
  hasDesign?: boolean;
}) {
  const {
    agent_running: agentRunning = false,
    agent_status: agentStatus = agentRunning ? "running" : "idle",
    runtime_running: runtimeRunning = false,
    flowgraph_running: flowgraphRunning = false,
    snapshot_stale: snapshotStale = false,
    agent_available: agentAvailable = true,
  } = state;
  const [text, setText] = useState("");
  const messageList = useRef<HTMLDivElement>(null);
  const followLatest = useRef(true);
  const client = useQueryClient();
  const anchor = useRef<{ height: number; top: number } | null>(null);
  const messages = useQuery({
    queryKey: ["messages", id],
    queryFn: async () => {
      const latest = page(
        await api<MessagePage>(taskPath(id) + "/messages?limit=20"),
      );
      const cached = client.getQueryData<MessagePage | AgentMessage[]>([
        "messages",
        id,
      ]);
      if (!cached) return latest;
      const previous = page(cached);
      const known = new Set(
        previous.messages.map((message) => message.info.id),
      );
      if (
        latest.messages.length &&
        !latest.messages.some((message) => known.has(message.info.id))
      ) {
        // A closed tab can miss more than one page. Start at the new boundary
        // so scrolling can fetch the intervening messages as well.
        void client.resetQueries({
          queryKey: ["message-history", id],
          exact: true,
        });
        return latest;
      }
      return {
        messages: mergeMessages([...previous.messages, ...latest.messages]),
        next_before: previous.next_before,
      };
    },
    enabled: visible,
    refetchInterval: visible && agentRunning ? 2000 : false,
  });
  const latestPage = page(messages.data);
  const history = useInfiniteQuery({
    queryKey: ["message-history", id],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam }) => {
      const query = new URLSearchParams({ limit: "20" });
      const cursor = pageParam ?? latestPage.next_before;
      if (cursor) query.set("before", cursor);
      return page(await api<MessagePage>(taskPath(id) + "/messages?" + query));
    },
    getNextPageParam: (last) => last.next_before ?? undefined,
    enabled: false,
  });
  const earlier = history.data?.pages;
  const items = useMemo(
    () =>
      mergeMessages([
        ...(earlier?.flatMap((item) => item.messages) ?? []),
        ...latestPage.messages,
      ]),
    [earlier, latestPage.messages],
  );
  const hasEarlier = earlier
    ? Boolean(earlier.at(-1)?.next_before)
    : Boolean(latestPage.next_before);
  const loadEarlier = () => {
    const list = messageList.current;
    if (!list || !hasEarlier || history.isFetching) return;
    followLatest.current = false;
    anchor.current = { height: list.scrollHeight, top: list.scrollTop };
    void history.fetchNextPage();
  };
  useLayoutEffect(() => {
    if (!visible) {
      followLatest.current = true;
      anchor.current = null;
      return;
    }
    const list = messageList.current;
    if (!list) return;
    if (anchor.current && !history.isFetching) {
      list.scrollTop =
        anchor.current.top + list.scrollHeight - anchor.current.height;
      anchor.current = null;
    } else if (followLatest.current) list.scrollTop = list.scrollHeight;
  }, [items, visible, history.isFetching]);
  const agents = useQuery({
    queryKey: ["agents", id],
    enabled: visible && agentRunning && agentAvailable !== false,
    queryFn: () => api<Activity[]>(taskPath(id) + "/agents"),
    refetchInterval: agentRunning ? 2000 : false,
  });
  const latest = items.filter((m) => m.info.role === "assistant").at(-1);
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
    enabled: visible && agentAvailable !== false,
    queryFn: () => api<Question[]>(taskPath(id) + "/questions"),
  });
  const send = useMutation({
    mutationFn: () => api(taskPath(id) + "/messages", "POST", { text }),
    onSuccess: () => {
      setText("");
      followLatest.current = true;
      client.setQueryData<State>(["task", id], (current) =>
        current
          ? { ...current, agent_running: true, agent_status: "running" }
          : current,
      );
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
  const displayMessages = items.filter(
    (message) => message.parts.some(visiblePart) || message.info.error,
  );
  const sendBlocked =
    loading ||
    agentAvailable === false ||
    agentRunning ||
    (runtimeRunning && !flowgraphRunning) ||
    snapshotStale ||
    stopping ||
    send.isPending;
  return (
    <div className="chat" aria-label={title}>
      {agentAvailable === false && (
        <p className="notice" role="status">
          OpenCode is offline. Showing saved conversation and design. Start
          OpenCode to send messages.
        </p>
      )}
      {agentStatus === "stopped" && !runtimeRunning && !snapshotStale && (
        <p className="notice">
          Agent stopped. Send a message to continue in this project with its
          conversation history.
        </p>
      )}
      {stopping ? (
        <p className="notice" role="status">
          正在停止 Agent…
        </p>
      ) : (
        agentRunning &&
        agentAvailable !== false && (
          <CurrentAgent
            activity={current}
            delegation={delegation}
            plannerTool={plannerTool}
            modelActivity={latest?.info.model_activity}
          />
        )
      )}
      {runtimeRunning && (
        <p className="notice" role="status">
          {flowgraphRunning
            ? "流图运行中；Agent 空闲时可发送消息查询或请求停止。"
            : "实验运行中，停止或运行结束后可发送消息。"}
        </p>
      )}
      {agents.error && (
        <p className="error">子 Agent 动态：{agents.error.message}</p>
      )}
      <div
        className="messages"
        ref={messageList}
        onScroll={(event) => {
          if (!visible) return;
          const list = event.currentTarget;
          followLatest.current =
            list.scrollHeight - list.scrollTop - list.clientHeight < 32;
          if (list.scrollTop < 80 && !history.error) loadEarlier();
        }}
      >
        {hasEarlier && (
          <button
            className="load-more"
            disabled={history.isFetching}
            onClick={loadEarlier}
          >
            {history.isFetching ? "Loading…" : "Load earlier messages"}
          </button>
        )}
        {messages.isPending && <p className="muted">Loading conversation…</p>}
        {!loading &&
          !snapshotStale &&
          !hasDesign &&
          !agentRunning &&
          !send.isPending &&
          !messages.isPending &&
          !messages.error &&
          displayMessages.length === 0 && (
            <div className="conversation-welcome">
              <h2>What can I help you explore?</h2>
              <p>
                Ask a GNU Radio question, discuss a signal, or request a
                flowgraph when you are ready.
              </p>
            </div>
          )}
        {displayMessages.map((m) => (
          <article className={"message " + m.info.role} key={m.info.id}>
            {m.parts.some(
              (p) => p.type === "text" && !p.synthetic && p.text?.trim(),
            ) && (
              <small>
                {m.info.role === "user" ? "You" : (m.info.agent ?? "Agent")}
              </small>
            )}
            {m.parts.filter(visiblePart).map((p) =>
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
      {(messages.error || history.error) && (
        <p className="error">{(messages.error || history.error)?.message}</p>
      )}
      {questions.data?.map((q) => (
        <QuestionForm key={q.id} question={q} id={id} onError={onError} />
      ))}
      <Composer
        value={text}
        onChange={setText}
        onSubmit={() => send.mutate()}
        label="Agent message"
        sendLabel="Send to Planner"
        disabled={sendBlocked}
        running={
          agentAvailable !== false &&
          (agentRunning || send.isPending || stopping)
        }
        stopping={stopping}
        onStop={() => stop.mutate()}
      />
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
      {question.questions.map((q, index) => {
        const id = "answers-" + question.id + index;
        const update = (answer: string) =>
          setAnswers((current) =>
            current.map((value, i) => (i === index ? answer : value)),
          );
        const options = q.options.map((option) => (
          <option key={option.label} value={option.label}>
            {q.custom === false ? option.label : option.description}
          </option>
        ));
        return (
          <label key={index}>
            {q.question}
            {q.custom === false ? (
              <select
                value={answers[index]}
                onChange={(e) => update(e.target.value)}
              >
                <option value="" disabled>
                  Choose an answer
                </option>
                {options}
              </select>
            ) : (
              <>
                <input
                  list={id}
                  value={answers[index]}
                  onChange={(e) => update(e.target.value)}
                />
                <datalist id={id}>{options}</datalist>
              </>
            )}
          </label>
        );
      })}
      <button disabled={answers.some((a) => !a.trim()) || reply.isPending}>
        Submit answers
      </button>
    </form>
  );
}
