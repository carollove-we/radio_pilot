export type Binding = {
  kind: "literal" | "variable_ref" | "asset_ref" | "catalog_symbol";
  value?: unknown;
  value_type?: string;
  variable_id?: string;
  asset_id?: string;
};
export type Port = {
  id: string;
  label?: string;
  domain: string;
  dtype: string;
  dtype_options?: string[];
  vlen?: unknown;
  optional?: boolean | string;
  item_size?: number | null;
};
export type Parameter = {
  id: string;
  label: string;
  dtype: string;
  has_default: boolean;
  default: unknown;
  options: string[];
  option_labels: string[];
};
export type Block = {
  id: string;
  label: string;
  category: string;
  parameters: Parameter[];
  inputs: Port[];
  outputs: Port[];
  documentation?: string;
  source?: string;
};
export type InstancePorts = Record<
  string,
  Pick<Block, "inputs" | "outputs"> & {
    definition_source?: string;
    definition_sha256?: string;
    parameter_types?: Record<string, string>;
    parameter_values?: Record<string, unknown>;
  }
>;
export type IRNode = {
  id: string;
  block_id: string;
  description?: string;
  role?: string;
  parameters: Record<string, Binding>;
  embedded_python?: { source: string; inputs: Port[]; outputs: Port[] };
};
export type IRConnection = {
  from: { node: string; port: string };
  to: { node: string; port: string };
};
export type IR = {
  schema_version: string;
  nodes: IRNode[];
  connections: IRConnection[];
  variables: { id: string; value_type: string; value: unknown }[];
  assets: { id: string; direction: string; path: string }[];
  artifact: { ir_id: string };
  hardware_binding?: { required: boolean; devices: Record<string, unknown>[] };
  [key: string]: unknown;
};
export type Stage = { status: string; artifact_id: string | null };
export type Project = {
  conversation_title?: string;
  task_id: string;
  session_id: string;
  title: string;
  updated_at: string;
  archived: number;
  status: string;
  simulation: string;
  delivery: string;
};
export type Layout = {
  ir_id: string;
  positions: Record<string, { x: number; y: number }>;
  workspace: Record<string, unknown>;
};
export type State = {
  designs?: {
    conversation_id: string;
    active_design_id: string | null;
    designs: { design_id: string; title: string }[];
  };
  artifact_diagnostics?: Array<{ path: string; error: string }>;
  snapshot_stale?: boolean;
  snapshot_loading?: boolean;
  agent_available?: boolean | null;
  project: Project;
  status: string;
  agent_running?: boolean;
  agent_status?: string;
  runtime_running?: boolean;
  flowgraph_running?: boolean;
  active_ir: { flowgraph_ir_id: string; epoch: number } | null;
  ir: IR | null;
  stages: Record<string, Stage>;
  validation: {
    schema: string;
    semantic: string;
    errors: ApiError[];
    ports?: InstancePorts;
    scope?: string;
  };
  hardware: { status: string; issues: unknown[] };
  integrity_error: string | null;
  agent_error: unknown;
  simulation: unknown;
  simulation_log?: string | null;
  delivery: unknown;
  context: {
    experiment?: {
      artifact: { experiment_id: string };
      simulation_flowgraph?: IR;
      verification_reuse?: { source_flowgraph_ir_id: string; current_flowgraph_ir_id: string };
    };
    simulation_ports?: InstancePorts;
    review?: { review_id: string };
    [key: string]: unknown;
  } | null;
  analysis?: {
    analysis_id?: string;
    document: { route: string; [key: string]: unknown };
  } | null;
  layout: Layout | null;
  task_spec: unknown;
};
export type ApiError = {
  code: string;
  message: string;
  artifact_id?: string;
  block_id?: string;
  details?: unknown;
};
export type Operation = Record<string, unknown> & { op: string };
export type ModelActivity = {
  phase: "reasoning" | "responding";
  started_at_ms: number;
  updated_at_ms: number;
  received_characters: number;
};

export type AgentMessage = {
  info: {
    id: string;
    role: string;
    agent?: string;
    error?: unknown;
    model_activity?: ModelActivity;
  };
  parts: {
    id: string;
    type: string;
    text?: string;
    synthetic?: boolean;
    tool?: string;
    state?: {
      status: string;
      error?: string;
      input?: { subagent_type?: string; description?: string };
      metadata?: { sessionId?: string };
      time?: { start?: number; end?: number };
    };
  }[];
};
export type Question = {
  id: string;
  questions: {
    question: string;
    header: string;
    custom?: boolean;
    options: { label: string; description: string }[];
  }[];
};
