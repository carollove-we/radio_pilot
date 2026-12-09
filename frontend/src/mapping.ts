import type { Node, Edge } from "@xyflow/react";
import type { IR, Block, Layout, IRNode, InstancePorts, Port } from "./types";
export type BlockData = {
  node: IRNode;
  registry?: Block;
  error?: string;
  [key: string]: unknown;
};
export type FlowNode = Node<BlockData, "block">;

export type PortColorSpec = {
  key: string;
  label: string;
  color: string;
  edge: string;
  dashed?: boolean;
};

export type NodeAccentSpec = {
  kind: "epb" | "hardware" | "source" | "sink" | "dsp";
  color: string;
};

const PORT_PALETTE: Record<string, PortColorSpec> = {
  complex: { key: "complex", label: "complex", color: "#2563eb", edge: "#3b82f6" },
  float: { key: "float", label: "float", color: "#d97706", edge: "#f59e0b" },
  int: { key: "int", label: "int", color: "#059669", edge: "#10b981" },
  short: { key: "short", label: "short", color: "#0891b2", edge: "#06b6d4" },
  byte: { key: "byte", label: "byte", color: "#7c3aed", edge: "#8b5cf6" },
  message: {
    key: "message",
    label: "message",
    color: "#64748b",
    edge: "#64748b",
    dashed: true,
  },
  other: { key: "other", label: "stream", color: "#0f766e", edge: "#14b8a6" },
};

const NODE_ACCENTS: Record<NodeAccentSpec["kind"], NodeAccentSpec> = {
  epb: { kind: "epb", color: "#6366f1" },
  hardware: { kind: "hardware", color: "#0284c7" },
  source: { kind: "source", color: "#0d9488" },
  sink: { kind: "sink", color: "#ea580c" },
  dsp: { kind: "dsp", color: "#334155" },
};

export function portColor(port?: Pick<Port, "domain" | "dtype" | "dtype_options">): PortColorSpec {
  if (!port) return PORT_PALETTE.other;
  const domain = (port.domain || "").toLowerCase();
  const raw = (
    port.dtype_options?.length === 1 ? port.dtype_options[0] : port.dtype || ""
  ).toLowerCase();
  if (domain === "message" || raw === "message" || raw === "msg") {
    return PORT_PALETTE.message;
  }
  if (raw.includes("complex") || raw === "fc32" || raw === "cf32" || raw === "sc16" || raw === "sc8") {
    return PORT_PALETTE.complex;
  }
  if (raw.includes("float") || raw === "f32" || raw === "f64" || raw === "real") {
    return PORT_PALETTE.float;
  }
  if (raw.includes("short") || raw === "s16" || raw === "int16") {
    return PORT_PALETTE.short;
  }
  if (raw.includes("int") || raw === "s32" || raw === "int32") {
    return PORT_PALETTE.int;
  }
  if (raw.includes("byte") || raw.includes("char") || raw === "u8" || raw === "uint8" || raw === "bit") {
    return PORT_PALETTE.byte;
  }
  return PORT_PALETTE.other;
}

export function nodeAccent(node: IRNode, registry?: Block): NodeAccentSpec {
  const id = (node.block_id || "").toLowerCase();
  const category = (registry?.category || "").toLowerCase();
  if (node.embedded_python || id === "epy_block" || "original_epb" in node) {
    return NODE_ACCENTS.epb;
  }
  if (/(iio|pluto|soapy|uhd|usrp|osmosdr|rtlsdr|hackrf|limesdr|blade|audio)/.test(id + " " + category)) {
    return NODE_ACCENTS.hardware;
  }
  const inCount = registry?.inputs.length ?? 0;
  const outCount = registry?.outputs.length ?? 0;
  if (id.includes("source") || category.includes("source") || (inCount === 0 && outCount > 0)) {
    return NODE_ACCENTS.source;
  }
  if (id.includes("sink") || category.includes("sink") || category.includes("instrumentation") || (inCount > 0 && outCount === 0)) {
    return NODE_ACCENTS.sink;
  }
  return NODE_ACCENTS.dsp;
}

export function blockForNode(
  node: IRNode,
  installed: Block | undefined,
  ports?: InstancePorts[string],
): Block | undefined {
  if (!node.embedded_python) return installed && { ...installed, ...ports };
  return {
    id: node.block_id,
    label: node.description ?? node.role ?? node.id,
    category: "Embedded Python",
    inputs: ports?.inputs ?? node.embedded_python.inputs,
    outputs: ports?.outputs ?? node.embedded_python.outputs,
    parameters: Object.entries(node.parameters).map(([id, binding]) => ({
      id,
      label: id,
      dtype: ports?.parameter_types?.[id] ?? binding.value_type ?? "variable reference",
      default: ports?.parameter_values?.[id],
      has_default: false,
      options: [],
      option_labels: [],
    })),
  };
}

export function portType(port: Port): string {
  const dtype = port.dtype_options?.length ? port.dtype_options.join("/") : port.dtype;
  const length = port.vlen;
  if (length && typeof length === "object" && "parameter_ref" in length)
    return `${dtype}[${length.parameter_ref}]`;
  return Number(length) > 1 ? `${dtype}[${length}]` : dtype;
}

export function mapIR(
  ir: IR,
  registry: Block[],
  layout: Layout | null,
  ports?: InstancePorts,
): { nodes: FlowNode[]; edges: Edge[] } {
  const lookup = new Map(registry.map((b) => [b.id, b]));
  const nodes: FlowNode[] = ir.nodes.map((node, index) => ({
    id: node.id,
    type: "block",
    position: layout?.positions[node.id] ?? {
      x: 80 + (index % 4) * 290,
      y: 80 + Math.floor(index / 4) * 210,
    },
    data: {
      node,
      registry: blockForNode(node, lookup.get(node.block_id), ports?.[node.id]),
    },
  }));
  const nodeLookup = new Map(nodes.map((n) => [n.id, n.data.registry]));
  const edges: Edge[] = ir.connections.map((e, index) => {
    const srcPort = nodeLookup
      .get(e.from.node)
      ?.outputs.find((p) => p.id === e.from.port);
    const dstPort = nodeLookup
      .get(e.to.node)
      ?.inputs.find((p) => p.id === e.to.port);
    const colorSpec = portColor(srcPort ?? dstPort);
    return {
      id: `${e.from.node}:${e.from.port}>${e.to.node}:${e.to.port}:${index}`,
      source: e.from.node,
      target: e.to.node,
      sourceHandle: e.from.port,
      targetHandle: e.to.port,
      type: "smoothstep",
      className: `edge-dtype-${colorSpec.key}`,
      style: {
        stroke: colorSpec.edge,
        strokeWidth: 2,
        ...(colorSpec.dashed ? { strokeDasharray: "5 4" } : {}),
      },
    };
  });
  return { nodes, edges };
}
