import { useCallback, useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, taskPath, useEvents, RequestError } from "./api";
import type { Block, State, Layout, Operation } from "./types";
import { tabs, useWorkspace } from "./store";
import { Badge, Workflow, GateNotice, executionRunning } from "./Status";
import { Canvas } from "./Canvas";
import { Palette } from "./Palette";
import { Properties } from "./Properties";
import { Chat } from "./Chat";
import { Experiment, ExperimentResults } from "./Experiment";
import { DesignSelector } from "./DesignSelector";
import { Variables } from "./Variables";
import { ApiSettings } from "./ApiSettings";
import { Execution } from "./Execution";
import { LlmUsage } from "./LlmUsage";
import { Sidebar } from "./Sidebar";
import { Composer } from "./Composer";
export function App() {
  const [task, setTask] = useState(location.hash.slice(1));
  const [sidebar, setSidebar] = useState(window.innerWidth >= 900);
  const [error, setError] = useState<Error | null>(null);
  const create = useNewConversation(setError);
  const [draftKey, setDraftKey] = useState(0);
  const [previewTitle, setPreviewTitle] = useState("");
  const current = useQuery<State>({
    queryKey: ["task", task],
    queryFn: () => api<State>(taskPath(task)),
    enabled: false,
  });
  const owner =
    current.data?.designs?.conversation_id ??
    current.data?.project.task_id ??
    task;
  const title = task
    ? current.data?.project.conversation_title?.trim() ||
      (owner === task ? current.data?.project.title?.trim() : undefined) ||
      previewTitle.trim() ||
      "New conversation"
    : "New conversation";
  const newConversation = () => {
    if (create.isPending) return;
    useWorkspace.getState().setTab("Agent");
    setError(null);
    setPreviewTitle("");
    setDraftKey((value) => value + 1);
    setTask("");
    location.hash = "";
  };
  useEffect(() => {
    const listener = () => {
      useWorkspace.getState().setTab("Agent");
      setTask(location.hash.slice(1));
    };
    window.addEventListener("hashchange", listener);
    return () => window.removeEventListener("hashchange", listener);
  }, []);
  useEffect(() => {
    if (!task) document.title = "Radio Pilot";
  }, [task]);
  return (
    <div className={"app-shell" + (sidebar ? " sidebar-open" : "")}>
      <Sidebar
        open={sidebar}
        active={task}
        onClose={() => setSidebar(false)}
        onNew={newConversation}
        onOpen={(project) => setPreviewTitle(project.title)}
        onRemoved={(id) => {
          if (id === task || id === current.data?.designs?.conversation_id)
            newConversation();
        }}
        pending={create.isPending}
      />
      <div className="app-content">
        <header className="app-header">
          {!sidebar && (
            <button
              className="icon-button"
              aria-label="Open sidebar"
              onClick={() => setSidebar(true)}
            >
              ☰
            </button>
          )}
          <span className="conversation-title" title={title}>
            {title}
          </span>
          {!sidebar && (
            <button
              className="header-new"
              disabled={create.isPending}
              onClick={newConversation}
            >
              ＋ New conversation
            </button>
          )}
          <ApiSettings />
        </header>
        <ErrorBox error={error} onClose={() => setError(null)} />
        {task ? (
          <Workspace key={task} id={task} />
        ) : (
          <Dashboard
            key={draftKey}
            pending={create.isPending}
            onSend={(prompt) => create.mutate({ prompt })}
          />
        )}
      </div>
    </div>
  );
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
function Dashboard({
  pending,
  onSend,
}: {
  pending: boolean;
  onSend: (prompt: string) => void;
}) {
  const [prompt, setPrompt] = useState("");
  return (
    <main className="dashboard">
      <div className="welcome-composer">
        <h1>What would you like to explore?</h1>
        <Composer
          value={prompt}
          onChange={setPrompt}
          label="First message"
          disabled={pending}
          running={pending}
          stopDisabled
          onStop={() => {}}
          onSubmit={() => onSend(prompt)}
        />
      </div>
    </main>
  );
}
function Workspace({ id }: { id: string }) {
  const client = useQueryClient(),
    [error, setError] = useState<Error | null>(null),
    [side, setSide] = useState<"properties" | "agent">("properties"),
    [experimentSelected, setExperimentSelected] = useState<string | null>(null),
    [restored, setRestored] = useState(false),
    [runControls, setRunControls] = useState(false);
  const selected = useWorkspace((s) => s.selected),
    tab = useWorkspace((s) => s.tab),
    setTab = useWorkspace((s) => s.setTab);
  const state = useQuery({
    queryKey: ["task", id],
    queryFn: () => api<State>(taskPath(id)),
  });
  useEffect(() => {
    if (state.data?.project.title)
      document.title =
        (state.data.project.conversation_title ?? state.data.project.title) +
        " · Radio Pilot";
    return () => {
      document.title = "Radio Pilot";
    };
  }, [state.data?.project.title, state.data?.project.conversation_title]);
  const registry = useQuery({
    queryKey: ["registry"],
    enabled: Boolean(state.data) && (tab === "Graph" || tab === "Experiment"),
    queryFn: () => api<{ blocks: Block[]; total: number }>("/registry"),
  });
  const onEvent = useCallback(() => {}, []);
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
    if (catalog?.conversation_id === id && catalog.active_design_id) {
      const active = catalog.active_design_id;
      if (state.data?.project.task_id === active) {
        client.setQueryData(["task", active], state.data);
        for (const key of ["messages", "message-history", "questions"]) {
          const cached = client.getQueryData([key, id]);
          if (cached) client.setQueryData([key, active], cached);
        }
      }
      location.hash = active;
    }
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
  const data =
    state.data ??
    ({
      project: {
        title: "Conversation",
        task_id: id,
        session_id: "",
        updated_at: "",
        archived: 0,
        status: "pending",
        simulation: "pending",
        delivery: "pending",
      },
      ir: null,
      active_ir: null,
      stages: {},
      validation: { schema: "pending", semantic: "pending", errors: [] },
      hardware: { status: "pending", issues: [] },
      status: "pending",
      snapshot_stale: true,
      layout: null,
      integrity_error: null,
      agent_error: null,
      simulation: null,
      delivery: null,
      context: null,
      task_spec: null,
    } satisfies State);
  const ir = data.ir,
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
      {state.data && !data.snapshot_loading && <Workflow state={data} />}
      {(!state.data || data.snapshot_loading) && (
        <p className="workspace-loading" role="status">
          Loading saved design state…
        </p>
      )}
      {state.data && (
        <GateNotice
          state={data}
          onOpenAgent={tab === "Agent" ? undefined : () => setTab("Agent")}
        />
      )}
      <ErrorBox error={error ?? state.error} onClose={() => setError(null)} />
      <nav className="tabs" aria-label="Workspace views">
        <div className="workspace-actions">
          <DesignSelector id={id} state={data} onError={setError} />
        </div>
        <div className="workspace-views">
          {tabs.map((name) => (
            <button
              className={name === tab ? "active" : ""}
              key={name}
              onClick={() => setTab(name)}
            >
              {name}
            </button>
          ))}
        </div>
      </nav>
      <div className="workspace-body">
        {tab === "Graph" && (
          <Palette
            blocks={blocks}
            ir={ir}
            mutate={(o) => mutation.mutate(o)}
            busy={mutation.isPending}
          />
        )}
        <section className="main-panel">
          {tab === "Graph" ? (
            !state.data || data.snapshot_loading ? (
              <div className="empty" role="status">
                Loading saved graph…
              </div>
            ) : ir ? (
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
              title={data.project.conversation_title ?? data.project.title}
              loading={!state.data || Boolean(data.snapshot_loading)}
              hasDesign={Boolean(data.ir || data.active_ir)}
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
          ) : (
            <LlmUsage id={id} active={Boolean(data.agent_running)} />
          )}
        </section>
        {(tab === "Graph" || experiment) && (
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
                      <>
                        <Variables ir={ir} mutate={(o) => mutation.mutate(o)} />
                        <details
                          className="run-controls"
                          onToggle={(event) =>
                            setRunControls(event.currentTarget.open)
                          }
                        >
                          <summary>Run flowgraph</summary>
                          {runControls && <Execution id={id} state={data} />}
                        </details>
                      </>
                    )}
                  </>
                )}
              </>
            )}
          </aside>
        )}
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
        {state.data && !data.snapshot_loading ? (
          <Badge status={busy ? "running" : data.status} />
        ) : (
          <span>Loading…</span>
        )}
      </footer>
    </div>
  );
}
