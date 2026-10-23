import { useState } from "react";
import type {
  IR,
  IRNode,
  Block,
  Binding,
  Operation,
  InstancePorts,
} from "./types";
import { BindingInput, defaultBinding } from "./Bindings";
export function Properties({
  node,
  registry,
  ir,
  mutate,
  busy,
  ports,
}: {
  node: IRNode | undefined;
  registry: Block | undefined;
  ir: IR;
  mutate: (ops: Operation[]) => void;
  busy: boolean;
  ports?: InstancePorts[string];
}) {
  const [draft, setDraft] = useState<Record<string, Binding>>({});
  if (!node || !registry)
    return (
      <div className="properties empty">
        <span className="big-icon">⌖</span>
        <h3>Select a block</h3>
        <p>Inspect parameters, port types and installed registry metadata.</p>
      </div>
    );
  return (
    <div className="properties" key={node.id}>
      <small className="eyebrow">BLOCK PROPERTIES</small>
      <h2>{node.id}</h2>
      <code>{node.block_id}</code>
      <p>{node.role}</p>
      {registry.parameters.map((p) => (
        <div className="parameter" key={p.id}>
          <label>
            {p.label}
            <small>
              {ports?.parameter_types?.[p.id] ?? p.dtype}
              {!p.has_default ? " · required" : ""}
            </small>
          </label>
          <BindingInput
            parameter={p}
            binding={draft[p.id] ?? node.parameters[p.id] ?? defaultBinding(p)}
            ir={ir}
            onChange={(value) => setDraft((d) => ({ ...d, [p.id]: value }))}
          />
          <button
            disabled={busy || !draft[p.id]}
            onClick={() => {
              mutate([
                {
                  op: "set_parameter",
                  block_id: node.id,
                  parameter: p.id,
                  value: draft[p.id],
                },
              ]);
              setDraft({});
            }}
          >
            Apply {p.id}
          </button>
        </div>
      ))}
      <h4>Ports</h4>
      {[
        ["Input", ports?.inputs ?? registry.inputs],
        ["Output", ports?.outputs ?? registry.outputs],
      ].map(([label, ports]) => (
        <div key={String(label)}>
          <strong>{String(label)}</strong>
          <pre>{JSON.stringify(ports, null, 2)}</pre>
        </div>
      ))}
      <details>
        <summary>Registry metadata</summary>
        <p>{registry.documentation}</p>
        <small>{registry.source}</small>
      </details>
      <button
        className="danger"
        disabled={busy}
        onClick={() => mutate([{ op: "remove_block", block_id: node.id }])}
      >
        Remove block
      </button>
    </div>
  );
}
