import type { Node, Edge } from "@xyflow/react";
import type { IR, Block, Layout, IRNode, InstancePorts } from "./types";
export type BlockData = {
  node: IRNode;
  registry?: Block;
  error?: string;
  [key: string]: unknown;
};
export type FlowNode = Node<BlockData, "block">;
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
        registry: lookup.has(node.block_id)
          ? { ...lookup.get(node.block_id)!, ...ports?.[node.id] }
          : undefined,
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
