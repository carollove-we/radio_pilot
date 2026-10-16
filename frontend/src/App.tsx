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
import { ArtifactViewer, Simulation } from "./ArtifactViewer";
import { Variables } from "./Variables";
import { ApiSettings } from "./ApiSettings";
import { Execution } from "./Execution";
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
function Dashboard() {
  const client = useQueryClient(),
    [filter, setFilter] = useState("recent"),
    [search, setSearch] = useState(""),
    [creating, setCreating] = useState(false),
    [title, setTitle] = useState(""),
    [prompt, setPrompt] = useState(""),
    [template, setTemplate] = useState("blank"),
    [error, setError] = useState<Error | null>(null);
  const projects = useQuery({
    queryKey: ["projects"],
    queryFn: () => api<Project[]>("/projects"),
  });
  const templates = useQuery({
    queryKey: ["templates"],
    queryFn: () =>
      api<{ id: string; title: string; description: string; prompt: string }[]>(
        "/templates",
      ),
  });
  const create = useMutation({
    mutationFn: () =>
      api<{ task_id: string }>("/projects", "POST", {
        title,
        prompt,
        template,
      }),
    onSuccess: (d) => {
      location.hash = d.task_id;
    },
    onError: setError,
  });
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
            <h1>Ideas into flowgraphs.</h1>
            <p>Design, review and validate your next signal path.</p>
          </div>
          <button
            className="primary"
            onClick={() => {
              setCreating(true);
              setTitle("Untitled flowgraph");
              setPrompt("");
              setTemplate("blank");
            }}
          >
            ＋ New Flowgraph
          </button>
        </div>
        <h3>Start with a template</h3>
        <div className="templates">
          {templates.data?.map((t, index) => (
            <button
              className="template"
              key={t.id}
              onClick={() => {
                setCreating(true);
                setTitle(t.id === "blank" ? "Untitled flowgraph" : t.title);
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
            placeholder="Search flowgraphs…"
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
                <th>Name</th>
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
              <h3>Your next signal path starts here</h3>
              <p>Create a flowgraph or open a recent task.</p>
            </div>
          )}
        </div>
      </main>
      {creating && (
        <div className="modal-backdrop">
          <section className="modal">
            <button className="close" onClick={() => setCreating(false)}>
              ×
            </button>
            <small className="eyebrow">NEW FLOWGRAPH</small>
            <h2>What would you like to build?</h2>
            <label>
              Name
              <input
                aria-label="Flowgraph name"
                value={title}
                onChange={(e) => setTitle(e.target.value)}
              />
            </label>
            <label>
              Signal processing requirement
              <textarea
                aria-label="Requirement"
                rows={7}
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
                placeholder="Describe inputs, DSP operations, sample rates and expected outputs…"
              />
            </label>
            <p className="muted">
              Templates enter the same Planner and independent review workflow.
            </p>
            <ErrorBox error={error} onClose={() => setError(null)} />
            <button
              className="primary"
              disabled={create.isPending || !title.trim() || !prompt.trim()}
              onClick={() => create.mutate()}
            >
              {create.isPending ? "Creating session…" : "Create with OpenCode"}
            </button>
          </section>
        </div>
      )}
    </div>
  );
}
function Workspace({ id }: { id: string }) {
  const client = useQueryClient(),
    [error, setError] = useState<Error | null>(null),
    [events, setEvents] = useState<Record<string, unknown>[]>([]),
    [side, setSide] = useState<"properties" | "agent">("properties"),
    [restored, setRestored] = useState(false);
  const selected = useWorkspace((s) => s.selected),
    tab = useWorkspace((s) => s.tab),
    setTab = useWorkspace((s) => s.setTab);
  const state = useQuery({
    queryKey: ["task", id],
    queryFn: () => api<State>(taskPath(id)),
  });
  const registry = useQuery({
    queryKey: ["registry"],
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
    setTab(
      tabs.includes(workspace.tab as Tab) ? (workspace.tab as Tab) : "Graph",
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
  return (
    <div className="workspace">
      <Workflow state={data} />
      <GateNotice state={data} />
      <ErrorBox error={error ?? state.error} onClose={() => setError(null)} />
      <nav className="tabs" aria-label="Workspace views">
        <a className="projects-link" href="#">
          ← Projects
        </a>
        {tabs.map((t) => (
          <button
            className={t === tab ? "active" : ""}
            key={t}
            onClick={() => setTab(t)}
          >
            {t}
          </button>
        ))}
        <ApiSettings />
      </nav>
      <div className="workspace-body">
        <Palette
          blocks={blocks}
          ir={ir}
          mutate={(o) => mutation.mutate(o)}
          busy={mutation.isPending}
        />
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
                    : "Planner is designing your flowgraph"}
                </h2>
                <p>
                  Watch the Agent tab for progress, questions and persistent
                  artifacts.
                </p>
                <button onClick={() => setTab("Agent")}>Open Agent</button>
              </div>
            )
          ) : tab === "Agent" ? (
            <Chat
              id={id}
              busy={busy}
              agentStatus={data.agent_status}
              onError={setError}
            />
          ) : tab === "Simulation" ? (
            <Simulation state={data} />
          ) : tab === "Execution" ? (
            <Execution id={id} state={data} />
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
              busy={busy}
              agentStatus={data.agent_status}
              onError={setError}
            />
          ) : (
            <>
              {ir && (
                <Properties
                  ports={
                    selected ? data.validation.ports?.[selected] : undefined
                  }
                  key={selected ?? "empty"}
                  node={ir.nodes.find((n) => n.id === selected)}
                  registry={blocks.find(
                    (b) =>
                      b.id ===
                      ir.nodes.find((n) => n.id === selected)?.block_id,
                  )}
                  ir={ir}
                  mutate={(o) => mutation.mutate(o)}
                  busy={mutation.isPending}
                />
              )}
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
                  Catalog structure validation. Independent reviews and frozen
                  simulation establish further evidence.
                </small>
              </div>
              {ir && <Variables ir={ir} mutate={(o) => mutation.mutate(o)} />}
            </>
          )}
        </aside>
      </div>
      <footer className="workspace-footer">
        <span className="workspace-name" title={data.project.title}>
          {data.project.title}
        </span>
        <span>
          IR {data.active_ir?.epoch ?? "—"} ·{" "}
          {data.active_ir?.flowgraph_ir_id ?? "Awaiting Planner"}
        </span>
        <Badge status={busy ? "running" : data.status} />
      </footer>
    </div>
  );
}
