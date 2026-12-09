import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
} from "react";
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
import { Variables } from "./Variables";
import { ApiSettings } from "./ApiSettings";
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
  const owner = current.data?.project.conversation_id ?? task;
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
          if (id === owner) newConversation();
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
const DEFAULT_PALETTE_WIDTH = 220;
const MIN_PALETTE_WIDTH = 160;
const MAX_PALETTE_WIDTH = 420;
const DEFAULT_RIGHT_WIDTH = 310;
const MIN_RIGHT_WIDTH = 220;
const MAX_RIGHT_WIDTH = 560;
const MIN_CENTER_WIDTH = 260;

function clamp(value: number, min: number, max: number) {
  return Math.min(Math.max(value, min), Math.max(min, max));
}

function readStoredNumber(key: string, fallback: number, min: number, max: number) {
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return fallback;
    const parsed = Number(raw);
    return Number.isFinite(parsed) ? clamp(parsed, min, max) : fallback;
  } catch {
    return fallback;
  }
}

function writeStored(key: string, value: string) {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // Ignore unavailable storage in restricted environments.
  }
}

function ResizeHandle({
  label,
  value,
  min,
  max,
  direction,
  onResize,
  onReset,
  onDragChange,
}: {
  label: string;
  value: number;
  min: number;
  max: number;
  direction: 1 | -1;
  onResize: (next: number) => void;
  onReset: () => void;
  onDragChange: (dragging: boolean) => void;
}) {
  const onPointerDown = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    event.preventDefault();
    const startX = event.clientX;
    const startWidth = value;
    onDragChange(true);
    const onMove = (moveEvent: PointerEvent) => {
      onResize(startWidth + (moveEvent.clientX - startX) * direction);
    };
    const onUp = () => {
      onDragChange(false);
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onUp);
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onUp);
  };
  const onKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.key === "ArrowLeft") {
      event.preventDefault();
      onResize(value - 16 * direction);
    } else if (event.key === "ArrowRight") {
      event.preventDefault();
      onResize(value + 16 * direction);
    } else if (event.key === "Home") {
      event.preventDefault();
      onReset();
    }
  };
  return (
    <div
      className="resize-handle"
      role="separator"
      aria-orientation="vertical"
      aria-label={label}
      aria-valuenow={Math.round(value)}
      aria-valuemin={min}
      aria-valuemax={max}
      tabIndex={0}
      title="Drag to resize · Double-click to reset"
      onPointerDown={onPointerDown}
      onDoubleClick={onReset}
      onKeyDown={onKeyDown}
    />
  );
}

function Workspace({ id }: { id: string }) {
  const client = useQueryClient(),
    [error, setError] = useState<Error | null>(null),
    [side, setSide] = useState<"properties" | "agent">("properties"),
    [experimentSelected, setExperimentSelected] = useState<string | null>(null),
    [restored, setRestored] = useState(false);
  const bodyRef = useRef<HTMLDivElement>(null);
  const [narrow, setNarrow] = useState(() => window.innerWidth < 900);
  const [paletteOpen, setPaletteOpen] = useState(() => window.innerWidth >= 900);
  const [rightOpen, setRightOpen] = useState(() => window.innerWidth >= 900);
  const [paletteWidth, setPaletteWidth] = useState(() =>
    readStoredNumber(
      "rp.paletteWidth",
      DEFAULT_PALETTE_WIDTH,
      MIN_PALETTE_WIDTH,
      MAX_PALETTE_WIDTH,
    ),
  );
  const [rightWidth, setRightWidth] = useState(() =>
    readStoredNumber(
      "rp.rightWidth",
      DEFAULT_RIGHT_WIDTH,
      MIN_RIGHT_WIDTH,
      MAX_RIGHT_WIDTH,
    ),
  );
  const [resizing, setResizing] = useState(false);
  useEffect(() => {
    const onResize = () => {
      const nextNarrow = window.innerWidth < 900;
      setNarrow((prev) => {
        if (!prev && nextNarrow) {
          setPaletteOpen(false);
          setRightOpen(false);
        }
        return nextNarrow;
      });
    };
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);
  useEffect(() => {
    if (!narrow || (!paletteOpen && !rightOpen)) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setPaletteOpen(false);
        setRightOpen(false);
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [narrow, paletteOpen, rightOpen]);
  const updatePaletteWidth = (next: number) => {
    const total = bodyRef.current?.clientWidth || window.innerWidth;
    const rightSpace = rightOpen ? rightWidth + 6 : 0;
    const maxAllowed = Math.min(
      MAX_PALETTE_WIDTH,
      total - rightSpace - MIN_CENTER_WIDTH - 6,
    );
    const clamped = clamp(next, MIN_PALETTE_WIDTH, maxAllowed);
    setPaletteWidth(clamped);
    writeStored("rp.paletteWidth", String(Math.round(clamped)));
  };
  const updateRightWidth = (next: number) => {
    const total = bodyRef.current?.clientWidth || window.innerWidth;
    const leftSpace = tab === "Graph" && paletteOpen ? paletteWidth + 6 : 0;
    const maxAllowed = Math.min(
      MAX_RIGHT_WIDTH,
      total - leftSpace - MIN_CENTER_WIDTH - 6,
    );
    const clamped = clamp(next, MIN_RIGHT_WIDTH, maxAllowed);
    setRightWidth(clamped);
    writeStored("rp.rightWidth", String(Math.round(clamped)));
  };
  const togglePalette = () => {
    setPaletteOpen((open) => {
      const next = !open;
      if (next && narrow) setRightOpen(false);
      return next;
    });
  };
  const toggleRight = () => {
    setRightOpen((open) => {
      const next = !open;
      if (next && narrow) setPaletteOpen(false);
      return next;
    });
  };
  const selected = useWorkspace((s) => s.selected),
    tab = useWorkspace((s) => s.tab),
    setTab = useWorkspace((s) => s.setTab);
  const state = useQuery({
    queryKey: ["task", id],
    queryFn: () => api<State>(taskPath(id)),
  });
  const designTaskId = state.data?.project.task_id ?? id;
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
      api(taskPath(designTaskId) + "/operations", "POST", {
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
    mutationFn: (value: Layout) => api(taskPath(designTaskId) + "/layout", "PUT", value),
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
  const hasPalette = tab === "Graph";
  const hasRightPanel = tab === "Graph" || experiment;
  const showPalette = hasPalette && paletteOpen;
  const showRight = hasRightPanel && rightOpen;
  const drawerBackdrop = narrow && (showPalette || showRight);
  const gridTracks = [
    ...(showPalette && !narrow ? [`${Math.round(paletteWidth)}px`, "6px"] : []),
    "minmax(0, 1fr)",
    ...(showRight && !narrow ? ["6px", `${Math.round(rightWidth)}px`] : []),
  ].join(" ");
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
      {state.data && <Workflow state={data} />}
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
        {(hasPalette || hasRightPanel) && (
          <div className="panel-toggles" role="group" aria-label="Panel drawers">
            {hasPalette && (
              <button
                type="button"
                className={"panel-toggle" + (paletteOpen ? " active" : "")}
                aria-pressed={paletteOpen}
                aria-label="Toggle block palette"
                onClick={togglePalette}
              >
                ◧ Blocks
              </button>
            )}
            {hasRightPanel && (
              <button
                type="button"
                className={"panel-toggle" + (rightOpen ? " active" : "")}
                aria-pressed={rightOpen}
                aria-label={
                  experiment
                    ? "Toggle experiment results panel"
                    : "Toggle inspector panel"
                }
                onClick={toggleRight}
              >
                ◨ {experiment ? "Results" : "Inspector"}
              </button>
            )}
          </div>
        )}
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
      <div
        ref={bodyRef}
        className={
          "workspace-body" +
          (narrow ? " drawer-layout" : "") +
          (resizing ? " resizing" : "")
        }
        style={
          narrow
            ? undefined
            : ({ "--workspace-columns": gridTracks } as CSSProperties)
        }
      >
        {drawerBackdrop && (
          <button
            type="button"
            className="panel-scrim"
            aria-label="Close panel drawer"
            onClick={() => {
              setPaletteOpen(false);
              setRightOpen(false);
            }}
          />
        )}
        {showPalette && (
          <div className={"drawer-slot left" + (narrow ? " drawer-open" : "")}>
            {narrow && (
              <div className="drawer-header">
                <span>Blocks</span>
                <button
                  type="button"
                  className="icon-button"
                  aria-label="Close block palette"
                  onClick={() => setPaletteOpen(false)}
                >
                  ×
                </button>
              </div>
            )}
            <Palette
              blocks={blocks}
              ir={ir}
              mutate={(o) => mutation.mutate(o)}
              busy={mutation.isPending}
            />
          </div>
        )}
        {showPalette && !narrow && (
          <ResizeHandle
            label="Resize block palette"
            value={paletteWidth}
            min={MIN_PALETTE_WIDTH}
            max={MAX_PALETTE_WIDTH}
            direction={1}
            onResize={updatePaletteWidth}
            onReset={() => updatePaletteWidth(DEFAULT_PALETTE_WIDTH)}
            onDragChange={setResizing}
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
              loading={!state.data}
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
        {showRight && !narrow && (
          <ResizeHandle
            label={
              experiment
                ? "Resize experiment results panel"
                : "Resize inspector panel"
            }
            value={rightWidth}
            min={MIN_RIGHT_WIDTH}
            max={MAX_RIGHT_WIDTH}
            direction={-1}
            onResize={updateRightWidth}
            onReset={() => updateRightWidth(DEFAULT_RIGHT_WIDTH)}
            onDragChange={setResizing}
          />
        )}
        {showRight && (
          <aside
            className={"right-panel" + (narrow ? " drawer-open" : "")}
            aria-label={experiment ? "Experiment results" : "Inspector"}
          >
            {narrow && (
              <div className="drawer-header">
                <span>{experiment ? "Experiment results" : "Inspector"}</span>
                <button
                  type="button"
                  className="icon-button"
                  aria-label="Close inspector panel"
                  onClick={() => setRightOpen(false)}
                >
                  ×
                </button>
              </div>
            )}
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
                      <Variables ir={ir} mutate={(o) => mutation.mutate(o)} />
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
