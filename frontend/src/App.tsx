import { useCallback, useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, taskPath, useEvents, RequestError } from "./api";
import type { Block, State, Project, Layout, Operation } from "./types";
import { tabs, useWorkspace, type Tab } from "./store";
import { Badge, Workflow, GateNotice, executionRunning } from "./Status";
import { Canvas } from "./Canvas";
import { Palette } from "./Palette";
import { Properties } from "./Properties";
import { Chat } from "./Chat";
import { ArtifactViewer } from "./ArtifactViewer";
import { Experiment, ExperimentResults } from "./Experiment";
import { DesignSelector } from "./DesignSelector";
import { Variables } from "./Variables";
import { ApiSettings } from "./ApiSettings";
import { Execution } from "./Execution";
import { LlmUsage } from "./LlmUsage";
export function App() {
  const [task, setTask] = useState(location.hash.slice(1));
  useEffect(() => {
    const listener = () => setTask(location.hash.slice(1));
    window.addEventListener("hashchange", listener);
    return () => window.removeEventListener("hashchange", listener);
  }, []);
  return task ? <Workspace key={task} id={task} /> : <Dashboard />;
}
function ErrorBox({
  error,
  onClose,
}: {
  error: Error | null;
  onClose: () => void;
}) {
  if (!error) return null;
  return (
    <div className="notice error" role="alert">
      <button className="close" onClick={onClose}>
        ×
      </button>
      <strong>{error.message}</strong>
      {error instanceof RequestError && (
        <details>
          <summary>Technical details</summary>
          <pre>{JSON.stringify(error.data, null, 2)}</pre>
        </details>
      )}
    </div>
  );
}
function useNewConversation(onError: (error: Error) => void) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: { prompt?: string; template?: string }) =>
      api<{ task_id: string }>("/projects", "POST", body),
    onSuccess: (d) => {
      useWorkspace.getState().setTab("Agent");
      void client.invalidateQueries({ queryKey: ["projects"] });
      location.hash = d.task_id;
    },
    onError,
  });
}
function Dashboard() {
  const client = useQueryClient(),
    [filter, setFilter] = useState("recent"),
    [search, setSearch] = useState(""),
    [prompt, setPrompt] = useState(""),
    [template, setTemplate] = useState("blank"),
    [error, setError] = useState<Error | null>(null);
  const projects = useQuery({
    queryKey: ["projects"],
    queryFn: () => api<Project[]>("/projects"),
    refetchOnMount: "always",
  });
  const templates = useQuery({
    queryKey: ["templates"],
    queryFn: () =>
      api<{ id: string; title: string; description: string; prompt: string }[]>(
        "/templates",
      ),
  });
  const create = useNewConversation(setError);
  const archive = useMutation({
    mutationFn: (p: Project) =>
      api("/projects/" + p.task_id, "PATCH", { archived: !p.archived }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["projects"] });
    },
    onError: setError,
  });
  const visible =
    projects.data
      ?.filter((p) =>
        filter === "archived"
          ? p.archived
          : !p.archived && (filter === "recent" || p.status === filter),
      )
      .filter((p) => p.title.toLowerCase().includes(search.toLowerCase())) ??
    [];
  return (
    <div className="dashboard">
      <header className="brandbar">
        <a className="brand" href="#">
          <span className="brand-icon">∿</span>
          <strong>
            GNU Radio <span>Open Agent</span>
          </strong>
        </a>
        <ApiSettings />
      </header>
      <main>
        <div className="dashboard-heading">
          <div>
            <small className="eyebrow">YOUR WORKSPACE</small>
            <h1>What would you like to explore?</h1>
            <p>
              Ask about GNU Radio, explore an idea, or design a signal path.
            </p>
          </div>
          <button
            className="primary"
            disabled={create.isPending}
            onClick={() => create.mutate({})}
          >
            ＋ New conversation
          </button>
        </div>
        <form
          className="start-conversation"
          onSubmit={(e) => {
            e.preventDefault();
            if (prompt.trim() && !create.isPending)
              create.mutate({ prompt, template });
          }}
        >
          <textarea
            aria-label="First message"
            placeholder="Ask anything about GNU Radio…"
            value={prompt}
            onChange={(e) => setPrompt(e.target.value)}
            rows={3}
          />
          <div>
            <small>
              You can start with a question. No name or design brief needed.
            </small>
            <button
              className="primary"
              disabled={!prompt.trim() || create.isPending}
            >
              Send
            </button>
          </div>
        </form>
        <h3>Or explore an example</h3>
        <div className="templates">
          {templates.data?.map((t, index) => (
            <button
              className="template"
              key={t.id}
              disabled={create.isPending}
              onClick={() => {
                if (t.id === "blank") {
                  create.mutate({});
                  return;
                }
                setPrompt(t.prompt);
                setTemplate(t.id);
              }}
            >
              <div className={"template-art variant-" + index}>
                {index === 0 ? (
                  "＋"
                ) : (
                  <>
                    <span>∿</span>
                    <i />{" "}
                    <span>
                      {index === 1 ? "×" : index === 2 ? "|IQ|" : "RF"}
                    </span>
                    <i />
                    <span>▤</span>
                  </>
                )}
              </div>
              <strong>{t.title}</strong>
              <small>{t.description}</small>
            </button>
          ))}
        </div>
        <div className="recent-heading">
          <div className="filters">
            {["recent", "completed", "blocked", "archived"].map((f) => (
              <button
                className={filter === f ? "active" : ""}
                key={f}
                onClick={() => setFilter(f)}
              >
                {f[0].toUpperCase() + f.slice(1)}
              </button>
            ))}
          </div>
          <input
            aria-label="Search conversations"
            placeholder="Search conversations…"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>
        <ErrorBox
          error={error ?? projects.error}
          onClose={() => setError(null)}
        />
        <div className="project-table">
          <table>
            <thead>
              <tr>
                <th>Conversation</th>
                <th>Status</th>
                <th>Last modified</th>
                <th>Simulation</th>
                <th>Delivery</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {visible.map((p) => (
                <tr key={p.task_id}>
                  <td>
                    <a href={"#" + p.task_id}>
                      <span className="file-icon">∿</span>
                      {p.title}
                    </a>
                    <small>{p.task_id}</small>
                  </td>
                  <td>
                    <Badge status={p.status} />
                  </td>
                  <td>
                    {p.updated_at
                      ? new Date(p.updated_at).toLocaleString()
                      : "Unknown"}
                  </td>
                  <td>
                    <Badge status={p.simulation} />
                  </td>
                  <td>
                    <Badge status={p.delivery} />
                  </td>
                  <td>
                    <button onClick={() => archive.mutate(p)}>
                      {p.archived ? "Restore" : "Archive"}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {!visible.length && (
            <div className="empty">
              <span className="big-icon">∿</span>
              <h3>Start a conversation</h3>
              <p>Ask a question or open a recent conversation.</p>
            </div>
          )}
        </div>
      </main>
    </div>
  );
}
function Workspace({ id }: { id: string }) {
  const client = useQueryClient(),
    [error, setError] = useState<Error | null>(null),
    [events, setEvents] = useState<Record<string, unknown>[]>([]),
    [side, setSide] = useState<"properties" | "agent">("properties"),
    [experimentSelected, setExperimentSelected] = useState<string | null>(null),
    [restored, setRestored] = useState(false);
  const create = useNewConversation(setError);
  const selected = useWorkspace((s) => s.selected),
    tab = useWorkspace((s) => s.tab),
    setTab = useWorkspace((s) => s.setTab);
  const state = useQuery({
    queryKey: ["task", id],
    queryFn: () => api<State>(taskPath(id)),
  });
  useEffect(() => {
    if (state.data?.project.title)
      document.title = state.data.project.title + " · GNU Radio";
    return () => {
      document.title = "GNU Radio · Open Agent";
    };
  }, [state.data?.project.title]);
  const registry = useQuery({
    queryKey: ["registry"],
    enabled: Boolean(state.data?.ir) || Boolean(state.data && tab !== "Agent"),
    queryFn: () => api<{ blocks: Block[]; total: number }>("/registry"),
  });
  const onEvent = useCallback((event: Record<string, unknown>) => {
    if (event.type !== "heartbeat") setEvents((e) => [...e.slice(-99), event]);
  }, []);
  useEvents(id, onEvent);
  const refresh = () => {
    void client.invalidateQueries({ queryKey: ["task", id] });
    void client.invalidateQueries({ queryKey: ["artifacts", id] });
  };
  const mutation = useMutation({
    mutationFn: (operations: Operation[]) =>
      api(taskPath(id) + "/operations", "POST", {
        base_ir_id: state.data?.active_ir?.flowgraph_ir_id,
        expected_epoch: state.data?.active_ir?.epoch,
        operations,
      }),
    onSuccess: () => {
      setError(null);
      refresh();
    },
    onError: (e) => {
      setError(e);
      if (e instanceof RequestError && e.status === 409) refresh();
    },
  });
  const layout = useMutation({
    mutationFn: (value: Layout) => api(taskPath(id) + "/layout", "PUT", value),
    onSuccess: (_, value) =>
      client.setQueryData<State>(["task", id], (current) =>
        current
          ? {
              ...current,
              layout: {
                ...value,
                positions: { ...current.layout?.positions, ...value.positions },
                workspace: { ...current.layout?.workspace, ...value.workspace },
              },
            }
          : current,
      ),
    onError: setError,
  });
  useEffect(() => {
    if (!state.data || restored) return;
    const workspace = state.data.layout?.workspace ?? {};
    const preferredTab = ["Simulation", "DSP Core"].includes(
      workspace.tab as string,
    )
      ? "Experiment"
      : workspace.tab;
    setTab(
      tabs.includes(preferredTab as Tab) &&
        (state.data.ir ||
          ["Graph", "Agent", "Experiment", "Usage", "Logs", "Artifacts"].includes(
            preferredTab as string,
          ))
        ? (preferredTab as Tab)
        : state.data.ir
          ? "Graph"
          : "Agent",
    );
    useWorkspace
      .getState()
      .setSelected(
        typeof workspace.selected === "string" ? workspace.selected : null,
      );
    setSide(workspace.side === "agent" ? "agent" : "properties");
    setRestored(true);
  }, [state.data, restored, setTab]);
  useEffect(() => {
    const catalog = state.data?.designs;
    if (catalog?.conversation_id === id && catalog.active_design_id)
      location.hash = catalog.active_design_id;
  }, [id, state.data?.designs?.active_design_id]);
  useEffect(() => {
    if (!restored || !state.data?.active_ir) return;
    const workspace = state.data.layout?.workspace ?? {};
    if (
      workspace.tab === tab &&
      workspace.selected === selected &&
      workspace.side === side
    )
      return;
    layout.mutate({
      ir_id: state.data.active_ir.flowgraph_ir_id,
      positions: {},
      workspace: { tab, selected, side },
    });
  }, [restored, tab, selected, side, state.data?.active_ir?.flowgraph_ir_id]);
  if (!state.data)
    return (
      <div className="loading">
        <a href="#">← Dashboard</a>
        <h2>{state.error?.message ?? "Loading workspace…"}</h2>
      </div>
    );
  const data = state.data,
    ir = data.ir,
    blocks = registry.data?.blocks ?? [],
    busy = executionRunning(data);
  const experiment = tab === "Experiment";
  const propertyGraph = experiment
    ? data.context?.experiment?.simulation_flowgraph
    : ir;
  const propertyPorts = experiment
    ? data.context?.simulation_ports
    : data.validation.ports;
  const propertySelection = experiment ? experimentSelected : selected;
  const propertyNode = propertyGraph?.nodes.find(
    (node) => node.id === propertySelection,
  );
  const properties = propertyGraph && (
    <Properties
      key={`${tab}:${propertySelection ?? "empty"}`}
      ports={propertySelection ? propertyPorts?.[propertySelection] : undefined}
      node={propertyNode}
      registry={blocks.find((block) => block.id === propertyNode?.block_id)}
      ir={propertyGraph}
      mutate={experiment ? undefined : (ops) => mutation.mutate(ops)}
      busy={mutation.isPending}
    />
  );
  return (
    <div
      className={
        "workspace" +
        (tab === "Agent" || tab === "Usage"
          ? " conversation-view"
          : tab === "Experiment"
            ? " experiment-view"
            : "")
      }
    >
      <Workflow state={data} />
      <GateNotice
        state={data}
        onOpenAgent={tab === "Agent" ? undefined : () => setTab("Agent")}
      />
      <ErrorBox error={error ?? state.error} onClose={() => setError(null)} />
      <nav className="tabs" aria-label="Workspace views">
        <div className="workspace-actions">
          <a className="projects-link" href="#">
            ← Conversations
          </a>
          <button disabled={create.isPending} onClick={() => create.mutate({})}>
            ＋ New conversation
          </button>
          <DesignSelector id={id} state={data} onError={setError} />
        </div>
        <div className="workspace-views">
          {tabs
            .filter(
              (t) =>
                ir ||
                ["Graph", "Agent", "Experiment", "Usage", "Logs", "Artifacts"].includes(
                  t,
                ) ||
                (t === "TaskSpec" && data.task_spec),
            )
            .map((t) => (
              <button
                className={t === tab ? "active" : ""}
                key={t}
                onClick={() => setTab(t)}
              >
                {t}
              </button>
            ))}
        </div>
        <ApiSettings />
      </nav>
      <div className="workspace-body">
        {tab !== "Experiment" && (
          <Palette
            blocks={blocks}
            ir={ir}
            mutate={(o) => mutation.mutate(o)}
            busy={mutation.isPending}
          />
        )}
        <section className="main-panel">
          {tab === "Graph" ? (
            ir ? (
              <Canvas
                ir={ir}
                ports={data.validation.ports}
                registry={blocks}
                layout={data.layout}
                mutate={(o) => mutation.mutate(o)}
                saveLayout={(v) => layout.mutate(v)}
                error={error?.message}
              />
            ) : (
              <div className="empty">
                <span className="big-icon">∿</span>
                <h2>
                  {data.status === "blocked"
                    ? "Design blocked"
                    : "No flowgraph yet"}
                </h2>
                <p>
                  Continue the conversation in Agent. A flowgraph appears here
                  when you request a design.
                </p>
                <button onClick={() => setTab("Agent")}>Open Agent</button>
              </div>
            )
          ) : tab === "Agent" ? (
            <Chat
              id={id}
              title={data.project.title}
              state={data}
              onError={setError}
            />
          ) : tab === "Experiment" ? (
            <Experiment
              state={data}
              blocks={blocks}
              onOpenAgent={() => setTab("Agent")}
              onInspect={setExperimentSelected}
            />
          ) : tab === "Execution" ? (
            <Execution id={id} state={data} />
          ) : tab === "Usage" ? (
            <LlmUsage id={id} active={Boolean(data.agent_running)} />
          ) : tab === "Logs" ? (
            <>
              <details className="event-log">
                <summary>Live workflow events · {events.length}</summary>
                <pre>
                  {events
                    .map(
                      (e) =>
                        `${e.time ?? ""} ${e.type}${e.text || e.log ? "\n" + String(e.text ?? e.log) : e.error ? "\n" + JSON.stringify(e.error) : ""}`,
                    )
                    .join("\n")}
                </pre>
              </details>
              <ArtifactViewer id={id} tab={tab} state={data} />
            </>
          ) : (
            <ArtifactViewer id={id} tab={tab} state={data} />
          )}
        </section>
        <aside className="right-panel">
          {tab === "Experiment" ? (
            <>
              {propertyNode && properties}
              <ExperimentResults state={data} />
            </>
          ) : (
            <>
              <div className="side-tabs">
                <button
                  className={side === "properties" ? "active" : ""}
                  onClick={() => setSide("properties")}
                >
                  Properties
                </button>
                <button
                  className={side === "agent" ? "active" : ""}
                  onClick={() => setSide("agent")}
                >
                  Agent
                </button>
              </div>
              {side === "agent" ? (
                <Chat
                  id={id}
                  title={data.project.title}
                  state={data}
                  onError={setError}
                  visible={tab !== "Agent" && tab !== "Usage"}
                />
              ) : (
                <>
                  {properties}
                  <div className="validation-panel">
                    <h4>Validation</h4>
                    <p>
                      Schema <Badge status={data.validation.schema} />
                    </p>
                    <p>
                      Semantic <Badge status={data.validation.semantic} />
                    </p>
                    {data.validation.errors.map((e, index) => (
                      <p className="error" key={index}>
                        {e.message}
                      </p>
                    ))}
                    <small>
                      Catalog structure validation. Independent reviews and
                      frozen simulation establish further evidence.
                    </small>
                  </div>
                  {ir && (
                    <Variables ir={ir} mutate={(o) => mutation.mutate(o)} />
                  )}
                </>
              )}
            </>
          )}
        </aside>
      </div>
      <footer className="workspace-footer">
        <span className="workspace-name" title={data.project.title}>
          {data.project.title}
        </span>
        {data.active_ir && (
          <span>
            IR {data.active_ir?.epoch ?? "—"} ·{" "}
            {data.active_ir?.flowgraph_ir_id ?? "No flowgraph"}
          </span>
        )}
        <Badge status={busy ? "running" : data.status} />
      </footer>
    </div>
  );
}
