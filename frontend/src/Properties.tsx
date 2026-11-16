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
import { blockForNode, portType } from "./mapping";

function bindingText(binding: Binding, ir: IR, resolved?: unknown): string {
  if (binding.kind === "asset_ref") return binding.asset_id ?? "";
  const value = resolved !== undefined
    ? resolved
    : binding.kind === "variable_ref"
      ? ir.variables.find((variable) => variable.id === binding.variable_id)?.value
      : binding.value;
  const text = typeof value === "string" ? value : JSON.stringify(value) ?? "";
  return binding.kind === "variable_ref" ? `${binding.variable_id} = ${text}` : text;
}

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
  mutate?: (ops: Operation[]) => void;
  busy: boolean;
  ports?: InstancePorts[string];
}) {
  const [draft, setDraft] = useState<Record<string, Binding>>({});
  const block = node && blockForNode(node, registry, ports);
  if (!node || !block)
    return (
      <div className="properties empty">
        <span className="big-icon">⌖</span>
        <h3>Select a block</h3>
        <p>Inspect the block's parameters and ports.</p>
      </div>
    );
  return (
    <div className="properties" key={node.id}>
      <small className="eyebrow">BLOCK PROPERTIES</small>
      <h2>{node.id}</h2>
      <code>{node.block_id}</code>
      <p>{node.description ?? node.role}</p>
      {block.parameters.map((p) => (
        <div className="parameter" key={p.id}>
          <label>
            {p.label}
            <small>
              {ports?.parameter_types?.[p.id] ?? p.dtype}
              {!p.has_default ? " · required" : ""}
            </small>
          </label>
          {!mutate || node.embedded_python ? (
            <code>{bindingText(node.parameters[p.id] ?? defaultBinding(p), ir, ports?.parameter_values?.[p.id])}</code>
          ) : (
            <>
              <BindingInput
                parameter={p}
                binding={draft[p.id] ?? node.parameters[p.id] ?? defaultBinding(p)}
                ir={ir}
                onChange={(value) => setDraft((d) => ({ ...d, [p.id]: value }))}
              />
              <button
                disabled={busy || !draft[p.id]}
                onClick={() => {
                  mutate([{ op: "set_parameter", block_id: node.id, parameter: p.id, value: draft[p.id] }]);
                  setDraft({});
                }}
              >
                Apply {p.id}
              </button>
            </>
          )}
        </div>
      ))}
      {[
        { label: "Inputs", ports: block.inputs },
        { label: "Outputs", ports: block.outputs },
      ].map(({ label, ports }) => (
        <div key={label}>
          <h4>{label}</h4>
          {ports.length ? (
            <ul className="properties-ports">
              {ports.map((port) => (
                <li key={port.id}>
                  <span>{port.label && port.label !== port.id ? `${port.label} (${port.id})` : port.id}</span>
                  <code>{portType(port)}</code>
                  <small>{port.domain}</small>
                </li>
              ))}
            </ul>
          ) : <small>None</small>}
        </div>
      ))}
      {node.embedded_python ? (
        <details>
          <summary>Python source</summary>
          <pre className="epb-source">{node.embedded_python.source}</pre>
        </details>
      ) : (block.documentation || block.source) && (
        <details>
          <summary>Registry metadata</summary>
          <p>{block.documentation}</p>
          <small>{block.source}</small>
        </details>
      )}
      {mutate && (
        <button className="danger" disabled={busy} onClick={() => mutate([{ op: "remove_block", block_id: node.id }])}>
          Remove block
        </button>
      )}
    </div>
  );
}
