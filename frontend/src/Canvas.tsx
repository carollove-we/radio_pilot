import { useEffect, useState } from "react";
import {
  ReactFlow,
  Background,
  Controls,
  MiniMap,
  Handle,
  Position,
  applyNodeChanges,
  type NodeProps,
  type Connection,
  type Edge,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import type { IR, Block, Layout, Operation } from "./types";
import { mapIR, type FlowNode } from "./mapping";
import { useWorkspace } from "./store";
function BlockNode({ data, selected }: NodeProps<FlowNode>) {
  const { node, registry } = data;
  const inputs = registry?.inputs ?? [],
    outputs = registry?.outputs ?? [];
  return (
    <div className={"block-node " + (selected ? "selected" : "")}>
      <div className="node-top">
        <span className="node-icon">∿</span>
        <div>
          <strong>{node.id}</strong>
          <small>{node.block_id}</small>
        </div>
      </div>
      <div className="node-params">
        {Object.entries(node.parameters)
          .slice(0, 3)
          .map(([id, b]) => (
            <div key={id}>
              <span>{id}</span>
              <code>{String(b.value ?? b.variable_id ?? b.asset_id)}</code>
            </div>
          ))}
      </div>
      <div
        className="node-ports"
        style={{ minHeight: Math.max(inputs.length, outputs.length) * 24 + 12 }}
      >
        <div>
          {inputs.map((p, index) => (
            <div className="port" key={p.id} title={`${p.domain} · ${p.dtype}`}>
              <Handle
                type="target"
                id={p.id}
                position={Position.Left}
                style={{ top: 12 + index * 24 }}
              />
              <span>
                in {p.id} · {p.dtype_options?.join("/") ?? p.dtype}
              </span>
            </div>
          ))}
        </div>
        <div>
          {outputs.map((p, index) => (
            <div
              className="port right"
              key={p.id}
              title={`${p.domain} · ${p.dtype}`}
            >
              <span>
                {p.dtype_options?.join("/") ?? p.dtype} · out {p.id}
              </span>
              <Handle
                type="source"
                id={p.id}
                position={Position.Right}
                style={{ top: 12 + index * 24 }}
              />
            </div>
          ))}
        </div>
      </div>
      {data.error && <div className="node-error">{data.error}</div>}
    </div>
  );
}
const nodeTypes = { block: BlockNode };
export function Canvas({
  ir,
  registry,
  layout,
  mutate,
  saveLayout,
  error,
}: {
  ir: IR;
  registry: Block[];
  layout: Layout | null;
  mutate: (ops: Operation[]) => void;
  saveLayout: (layout: Layout) => void;
  error?: string;
}) {
  const [nodes, setNodes] = useState<FlowNode[]>([]),
    [edges, setEdges] = useState<Edge[]>([]);
  const setSelected = useWorkspace((s) => s.setSelected);
  useEffect(() => {
    const mapped = mapIR(ir, registry, layout);
    setNodes(mapped.nodes);
    setEdges(mapped.edges);
  }, [ir.artifact.ir_id, registry]);
  const connect = (c: Connection) => {
    if (c.sourceHandle !== null && c.targetHandle !== null)
      mutate([
        {
          op: "connect",
          src: { block: c.source, port: c.sourceHandle },
          dst: { block: c.target, port: c.targetHandle },
        },
      ]);
  };
  const positions = () =>
    Object.fromEntries(nodes.map((n) => [n.id, n.position]));
  return (
    <div className="canvas">
      <ReactFlow
        nodes={nodes.map((n) => ({
          ...n,
          data: { ...n.data, error: error?.includes(n.id) ? error : undefined },
        }))}
        edges={edges}
        nodeTypes={nodeTypes}
        onNodesChange={(changes) =>
          setNodes((n) => applyNodeChanges(changes, n))
        }
        onNodeClick={(_, n) => setSelected(n.id)}
        onPaneClick={() => setSelected(null)}
        onConnect={connect}
        onNodeDragStop={(_, n) =>
          saveLayout({
            ir_id: ir.artifact.ir_id,
            positions: { ...positions(), [n.id]: n.position },
            workspace: {},
          })
        }
        onMoveEnd={(_, viewport) =>
          saveLayout({
            ir_id: ir.artifact.ir_id,
            positions: positions(),
            workspace: { viewport },
          })
        }
        defaultViewport={
          layout?.workspace.viewport as
            { x: number; y: number; zoom: number } | undefined
        }
        onBeforeDelete={({ nodes: deleted, edges: removed }) => {
          const ids = new Set(deleted.map((n) => n.id));
          const ops: Operation[] = deleted.map((n) => ({
            op: "remove_block",
            block_id: n.id,
          }));
          removed
            .filter((e) => !ids.has(e.source) && !ids.has(e.target))
            .forEach((e) =>
              ops.push({
                op: "disconnect",
                src: { block: e.source, port: e.sourceHandle ?? "0" },
                dst: { block: e.target, port: e.targetHandle ?? "0" },
              }),
            );
          if (ops.length) mutate(ops);
          return Promise.resolve(false);
        }}
        fitView={!layout?.workspace.viewport}
        minZoom={0.15}
        maxZoom={2}
        deleteKeyCode={["Backspace", "Delete"]}
      >
        <Background gap={24} size={1} />
        <Controls />
        <MiniMap nodeColor="#80b9b4" />
        <div className="canvas-caption">
          {ir.nodes.length} blocks · {ir.connections.length} connections
        </div>
      </ReactFlow>
    </div>
  );
}
