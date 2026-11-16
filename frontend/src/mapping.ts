import type { Node, Edge } from "@xyflow/react";
import type { IR, Block, Layout, IRNode, InstancePorts, Port } from "./types";
export type BlockData = {
  node: IRNode;
  registry?: Block;
  error?: string;
  [key: string]: unknown;
};
export type FlowNode = Node<BlockData, "block">;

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
  return {
    nodes: ir.nodes.map((node, index) => ({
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
    })),
    edges: ir.connections.map((e, index) => ({
      id: `${e.from.node}:${e.from.port}>${e.to.node}:${e.to.port}:${index}`,
      source: e.from.node,
      target: e.to.node,
      sourceHandle: e.from.port,
      targetHandle: e.to.port,
      type: "smoothstep",
    })),
  };
}
