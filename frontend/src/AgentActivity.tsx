import { useEffect, useRef, useState } from "react";
import { useInfiniteQuery } from "@tanstack/react-query";
import { api, taskPath } from "./api";
import { Badge } from "./Status";
import { MessageMarkdown } from "./MessageMarkdown";
import type { AgentMessage, ModelActivity } from "./types";

export type Activity = {
  session_id: string;
  agent: string;
  status: string;
  model_activity?: ModelActivity | null;
  tool?: { name: string; status: string; error?: string };
};
type Event = {
  id: string;
  type: string;
  text?: string;
  tool?: string;
  status?: string;
  error?: string;
  truncated?: boolean;
};
type Page = { events: Event[]; next_before: string | null };
type Part = AgentMessage["parts"][number];
export const agentName = (name?: string) =>
  name === "dsp-reviewer"
    ? "Reviewer"
    : name === "simulation-analyst"
      ? "Analyst"
      : name === "gnu-radio-block-planner"
        ? "Planner"
        : name || "子 Agent";
const statusLabels: Record<string, string> = {
  running: "工作中",
  pending: "正在启动",
  completed: "已返回",
  error: "调用失败",
  stopped: "已停止",
  interrupted: "已中断",
  idle: "等待中",
};
export function workLabel(tool?: string) {
  const action = tool?.startsWith("gnu-radio-runner_")
    ? tool
    : tool?.split("_").at(-1);
  return (
    (
      {
        read: "读取阶段资料",
        search: "检索相关块",
        describe: "查看块定义",
        websearch: "查找参考资料",
        webfetch: "读取参考原文",
        scan: "检查运行环境",
        emit: "记录流图设计",
        submit: "提交阶段结果",
        review: "提交审查意见",
        generate: "生成实验流图",
        compile: "编译流图",
        run: "运行实验",
        "gnu-radio-runner_run": "启动流图或等待运行结果",
        "gnu-radio-runner_get": "查询流图运行状态",
        "gnu-radio-runner_stop": "停止流图并收集日志",
        finalize: "生成最终交付",
        report: "提交分析报告",
      } as Record<string, string>
    )[action ?? ""] ||
    tool ||
    "处理本阶段任务"
  );
}
export function CurrentAgent({
  activity,
  delegation,
  plannerTool,
  modelActivity,
}: {
  activity?: Activity;
  delegation?: Part;
  plannerTool?: Part;
  modelActivity?: ModelActivity;
}) {
  const role =
    delegation?.state?.input?.subagent_type ||
    activity?.agent ||
    "gnu-radio-block-planner";
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  const progress = activity?.model_activity ?? (activity || delegation ? undefined : modelActivity);
  const working =
    activity?.tool?.status === "running" ||
    activity?.tool?.status === "pending";
  return (
    <div className="current-agent" role="status">
      <span className="working-dot" />
      <div>
        <strong>
          当前：
          {role === "gnu-radio-block-planner"
            ? "Planner"
            : `Planner → ${agentName(role)}`}
        </strong>
        <span>
          {working
            ? workLabel(activity?.tool?.name)
            : progress
              ? progress.phase === "reasoning" ? "模型正在推理" : "模型正在生成回复"
              : activity
              ? "正在生成回复或整理阶段结果"
              : delegation
                ? "正在启动子 Agent"
                : plannerTool
                  ? workLabel(plannerTool.tool)
                  : "正在规划下一步"}
        </span>
        {progress && !working && (
          <small>
            已持续 {Math.max(0, Math.floor((now - progress.started_at_ms) / 1000))} 秒
            {progress.received_characters === 0 && " · 等待模型内容"}
          </small>
        )}
        {delegation?.state?.input?.description && (
          <small>{delegation.state.input.description}</small>
        )}
      </div>
    </div>
  );
}

export function AgentActivity({
  id,
  part,
  activity,
}: {
  id: string;
  part: Part;
  activity?: Activity;
}) {
  const [expanded, setExpanded] = useState(false);
  const feed = useRef<HTMLOListElement>(null);
  const follow = useRef(true);
  const session = part.state?.metadata?.sessionId;
  const live =
    part.state?.status === "running" || part.state?.status === "pending";
  const since = part.state?.time?.start;
  const until = part.state?.time?.end;
  const events = useInfiniteQuery({
    queryKey: ["agent-events", id, session, since, until],
    initialPageParam: undefined as string | undefined,
    queryFn: ({ pageParam }) => {
      const query = new URLSearchParams();
      if (pageParam) query.set("before", pageParam);
      if (since !== undefined) query.set("since", String(since));
      if (until !== undefined) query.set("until", String(until));
      return api<Page>(`${taskPath(id)}/agents/${session}?${query}`);
    },
    getNextPageParam: (page) => page.next_before ?? undefined,
    enabled: expanded && Boolean(session),
    refetchInterval: expanded && live ? 2000 : false,
  });
  useEffect(() => {
    if (expanded && live && follow.current && feed.current)
      feed.current.scrollTop = feed.current.scrollHeight;
  }, [expanded, live, events.dataUpdatedAt]);
  const role = agentName(part.state?.input?.subagent_type || activity?.agent);
  const status = live
    ? activity?.status || "pending"
    : part.state?.status || "pending";
  const goal = part.state?.input?.description || "子任务";
  return (
    <section
      className={"agent-delegation" + (live ? " active" : "")}
      aria-label={`${role} · ${goal}`}
    >
      <button
        className="delegation-toggle"
        type="button"
        aria-expanded={expanded}
        aria-controls={"child-" + part.id}
        onClick={() => setExpanded(!expanded)}
      >
        <span aria-hidden="true">{expanded ? "▾" : "▸"}</span>
        <span className="delegation-heading">
          <strong>{role}</strong>
          <span>{goal}</span>
          {live && (
            <small>
              {activity?.tool?.status === "running"
                ? workLabel(activity.tool.name)
                : "正在处理本阶段任务"}
            </small>
          )}
        </span>
        <span className={"badge " + status}>
          {statusLabels[status] || status}
        </span>
      </button>
      {expanded && (
        <div id={"child-" + part.id} className="delegation-events">
          {!session && (
            <p className="muted">
              {live ? "等待子会话建立…" : "本次委派没有建立子会话"}
            </p>
          )}
          {session && events.isPending && (
            <p className="muted">正在加载动态…</p>
          )}
          {events.error && <p className="error">{events.error.message}</p>}
          {events.hasNextPage && (
            <button
              type="button"
              disabled={events.isFetchingNextPage}
              onClick={() => {
                follow.current = false;
                void events.fetchNextPage();
              }}
            >
              {events.isFetchingNextPage ? "正在加载…" : "加载更早动态"}
            </button>
          )}
          <ol
            ref={feed}
            onScroll={() => {
              const el = feed.current;
              if (el)
                follow.current =
                  el.scrollHeight - el.scrollTop - el.clientHeight < 32;
            }}
            aria-label="子 Agent 动态"
            aria-live={live ? "polite" : "off"}
            aria-relevant="additions text"
          >
            {events.data?.pages
              .slice()
              .reverse()
              .flatMap((page) => page.events)
              .map((event) => (
                <li key={event.id} className={"agent-event " + event.type}>
                  {event.type === "tool" ? (
                    <>
                      <div>
                        <span>{workLabel(event.tool)}</span>
                        <Badge status={event.status || "pending"} />
                      </div>
                      <code>{event.tool}</code>
                      {event.error && <p className="error">{event.error}</p>}
                    </>
                  ) : event.type === "error" ? (
                    <p className="error">{event.text}</p>
                  ) : (
                    <MessageMarkdown>{event.text ?? ""}</MessageMarkdown>
                  )}
                  {event.truncated && (
                    <small className="muted">长消息已节选</small>
                  )}
                </li>
              ))}
          </ol>
          {session &&
            !events.isPending &&
            !events.error &&
            !events.data?.pages.some((page) => page.events.length) && (
              <p className="muted">
                {live ? "正在处理任务，等待首条公开动态…" : "本轮暂无公开动态"}
              </p>
            )}
          {live && (
            <p className="agent-live-hint">
              <span className="working-dot" /> 动态持续更新
            </p>
          )}
          {part.state?.error && <p className="error">{part.state.error}</p>}
        </div>
      )}
    </section>
  );
}
