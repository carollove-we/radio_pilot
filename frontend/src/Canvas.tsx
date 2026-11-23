import { useEffect, useRef, useState } from "react";
import {
  ReactFlow,
  Background,
  Controls,
  MiniMap,
  Handle,
  Position,
  applyNodeChanges,
  useUpdateNodeInternals,
  useNodesInitialized,
  useReactFlow,
  type NodeProps,
  type Connection,
  type Edge,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import type { IR, Block, Layout, Operation, InstancePorts } from "./types";
import { mapIR, portType, type FlowNode } from "./mapping";
import { useWorkspace } from "./store";
function BlockNode({ data, selected }: NodeProps<FlowNode>) {
  const { node, registry } = data;
  const inputs = registry?.inputs ?? [],
    outputs = registry?.outputs ?? [];
  const updateInternals = useUpdateNodeInternals();
  useEffect(() => {
    updateInternals(node.id);
  }, [node.id, registry, updateInternals]);
  return (
    <div className={"block-node " + (selected ? "selected" : "")}>
      <div className="node-top">
        <span className="node-icon">∿</span>
        <div>
          <strong>{node.id}</strong>
          <small title={node.block_id}>
            {node.embedded_python
              ? (registry?.label ?? node.block_id)
              : node.block_id}
          </small>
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
            <div
              className="port"
              key={p.id}
              title={`${p.domain} · ${portType(p)}`}
            >
              <Handle
                type="target"
                id={p.id}
                position={Position.Left}
                style={{ top: 12 + index * 24 }}
              />
              <span>
                in {p.label && p.label !== p.id ? p.label : p.id} ·{" "}
                {portType(p)}
              </span>
            </div>
          ))}
        </div>
        <div>
          {outputs.map((p, index) => (
            <div
              className="port right"
              key={p.id}
              title={`${p.domain} · ${portType(p)}`}
            >
              <span>
                {portType(p)} · out{" "}
                {p.label && p.label !== p.id ? p.label : p.id}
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

function InitialViewport({ restore }: { restore: boolean }) {
  const initialized = useNodesInitialized();
  const { fitView } = useReactFlow();
  const applied = useRef(restore);
  useEffect(() => {
    if (!initialized || applied.current) return;
    applied.current = true;
    void fitView({ padding: 0.15, maxZoom: 1 });
  }, [initialized, fitView]);
  return null;
}

export function Canvas({
  ir,
  registry,
  layout,
  mutate,
  saveLayout,
  error,
  ports,
  readOnly = false,
  onInspect,
}: {
  ir: IR;
  registry: Block[];
  layout: Layout | null;
  mutate?: (ops: Operation[]) => void;
  saveLayout?: (layout: Layout) => void;
  error?: string;
  ports?: InstancePorts;
  readOnly?: boolean;
  onInspect?: (id: string | null) => void;
}) {
  const [nodes, setNodes] = useState<FlowNode[]>(
      () => mapIR(ir, registry, layout, ports).nodes,
    ),
    [edges, setEdges] = useState<Edge[]>(
      () => mapIR(ir, registry, layout, ports).edges,
    );
  const setSelected = useWorkspace((s) => s.setSelected);
  const inspect = readOnly ? onInspect : setSelected;
  useEffect(() => {
    const mapped = mapIR(ir, registry, layout, ports);
    setNodes((current) => {
      const previous = new Map(current.map((node) => [node.id, node]));
      // Registry/port refreshes must retain dimensions used by Fit View.
      return mapped.nodes.map((node) => ({
        ...node,
        measured: previous.get(node.id)?.measured,
        selected: previous.get(node.id)?.selected,
      }));
    });
    setEdges(mapped.edges);
  }, [ir.artifact.ir_id, registry, ports]);
  const connect = (c: Connection) => {
    if (c.sourceHandle !== null && c.targetHandle !== null)
      mutate?.([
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
        onNodeClick={inspect && ((_, n) => inspect(n.id))}
        onPaneClick={inspect && (() => inspect(null))}
        onConnect={readOnly ? undefined : connect}
        nodesDraggable={!readOnly}
        nodesConnectable={!readOnly}
        edgesReconnectable={!readOnly}
        elementsSelectable={Boolean(inspect)}
        onNodeDragStop={(_, n) =>
          !readOnly &&
          saveLayout?.({
            ir_id: ir.artifact.ir_id,
            positions: { ...positions(), [n.id]: n.position },
            workspace: {},
          })
        }
        onMoveEnd={(_, viewport) =>
          !readOnly &&
          saveLayout?.({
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
          if (readOnly) return Promise.resolve(false);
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
          if (ops.length) mutate?.(ops);
          return Promise.resolve(false);
        }}
        minZoom={0.15}
        maxZoom={2}
        deleteKeyCode={readOnly ? null : ["Backspace", "Delete"]}
      >
        <InitialViewport
          key={ir.artifact.ir_id}
          restore={Boolean(layout?.workspace.viewport)}
        />
        <Background gap={24} size={1} />
        <Controls showInteractive={!readOnly} />
        <MiniMap nodeColor="#999999" />
        <div className="canvas-caption">
          {readOnly && "Read only · "}
          {ir.nodes.length} blocks · {ir.connections.length} connections
        </div>
      </ReactFlow>
    </div>
  );
}
