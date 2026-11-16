import { useState } from "react";
import type { Block, IR, Binding, Operation } from "./types";
import { BindingInput, defaultBinding } from "./Bindings";
export function Palette({
  blocks,
  ir,
  mutate,
  busy,
}: {
  blocks: Block[];
  ir: IR | null;
  mutate: (ops: Operation[]) => void;
  busy: boolean;
}) {
  const [q, setQ] = useState(""),
    [category, setCategory] = useState(""),
    [adding, setAdding] = useState<Block | null>(null),
    [instance, setInstance] = useState(""),
    [parameters, setParameters] = useState<Record<string, Binding>>({}),
    [source, setSource] = useState(""),
    [input, setInput] = useState(""),
    [output, setOutput] = useState(""),
    [target, setTarget] = useState("");
  const categories = [...new Set(blocks.map((b) => b.category))].sort();
  const filtered = blocks.filter(
    (b) =>
      (!category || b.category === category) &&
      `${b.id} ${b.label}`.toLowerCase().includes(q.toLowerCase()),
  );
  return (
    <aside className="palette">
      <small className="eyebrow">BLOCK LIBRARY</small>
      <h3>
        Explore blocks <span className="count">{blocks.length}</span>
      </h3>
      <input
        placeholder="Search installed blocks…"
        aria-label="Search blocks"
        value={q}
        onChange={(e) => setQ(e.target.value)}
      />
      <select
        aria-label="Block category"
        value={category}
        onChange={(e) => setCategory(e.target.value)}
      >
        <option value="">All categories</option>
        {categories.map((c) => (
          <option key={c}>{c}</option>
        ))}
      </select>
      <div className="block-list">
        {filtered.map((b) => (
          <button
            className="palette-block"
            key={b.id}
            onClick={() => {
              setAdding(b);
              setInstance(b.id + "_" + Date.now().toString().slice(-5));
              setParameters(
                Object.fromEntries(
                  b.parameters.map((p) => [p.id, defaultBinding(p)]),
                ),
              );
              setInput(b.inputs[0]?.id ?? "");
              setOutput(b.outputs[0]?.id ?? "");
              setSource("");
              setTarget("");
            }}
          >
            <span>{b.label}</span>
            <small>{b.id}</small>
            <span className="port-summary">
              {b.inputs.length} in / {b.outputs.length} out
            </span>
          </button>
        ))}
      </div>
      {adding && ir && (
        <div className="modal-backdrop">
          <section className="modal">
            <button className="close" onClick={() => setAdding(null)}>
              ×
            </button>
            <h2>Add {adding.label}</h2>
            <label>
              Instance ID
              <input
                value={instance}
                onChange={(e) => setInstance(e.target.value)}
              />
            </label>
            <p>{adding.documentation?.slice(0, 350)}</p>
            {adding.parameters.map((p) => (
              <label key={p.id}>
                {p.label}
                <small> · {p.dtype}</small>
                <BindingInput
                  parameter={p}
                  binding={parameters[p.id]}
                  ir={ir}
                  onChange={(value) =>
                    setParameters((d) => ({ ...d, [p.id]: value }))
                  }
                />
              </label>
            ))}
            <h4>Connect in the same operation</h4>
            <label>
              From existing output
              <select
                value={source}
                onChange={(e) => setSource(e.target.value)}
              >
                <option value="">None</option>
                {ir.nodes.flatMap((n) =>
                  (blocks.find((b) => b.id === n.block_id)?.outputs ?? []).map(
                    (p) => (
                      <option
                        key={`${n.id}:${p.id}`}
                        value={JSON.stringify({ block: n.id, port: p.id })}
                      >
                        {n.id} · {p.id}
                      </option>
                    ),
                  ),
                )}
              </select>
            </label>
            <label>
              New input
              <select value={input} onChange={(e) => setInput(e.target.value)}>
                {adding.inputs.map((p) => (
                  <option key={p.id}>{p.id}</option>
                ))}
              </select>
            </label>
            <label>
              New output
              <select
                value={output}
                onChange={(e) => setOutput(e.target.value)}
              >
                {adding.outputs.map((p) => (
                  <option key={p.id}>{p.id}</option>
                ))}
              </select>
            </label>
            <label>
              To existing input
              <select
                value={target}
                onChange={(e) => setTarget(e.target.value)}
              >
                <option value="">None</option>
                {ir.nodes.flatMap((n) =>
                  (blocks.find((b) => b.id === n.block_id)?.inputs ?? []).map(
                    (p) => (
                      <option
                        key={`${n.id}:${p.id}`}
                        value={JSON.stringify({ block: n.id, port: p.id })}
                      >
                        {n.id} · {p.id}
                      </option>
                    ),
                  ),
                )}
              </select>
            </label>
            <button
              className="primary"
              disabled={busy || !instance}
              onClick={() => {
                const ops: Operation[] = [
                  {
                    op: "add_block",
                    instance_id: instance,
                    block_id: adding.id,
                    description: adding.label,
                    parameters,
                  },
                ];
                if (target) {
                  const dst = JSON.parse(target);
                  const previous = ir.connections.find(
                    (e) => e.to.node === dst.block && e.to.port === dst.port,
                  );
                  if (previous)
                    ops.push({
                      op: "disconnect",
                      src: {
                        block: previous.from.node,
                        port: previous.from.port,
                      },
                      dst,
                    });
                }
                if (source)
                  ops.push({
                    op: "connect",
                    src: JSON.parse(source),
                    dst: { block: instance, port: input },
                  });
                if (target)
                  ops.push({
                    op: "connect",
                    src: { block: instance, port: output },
                    dst: JSON.parse(target),
                  });
                mutate(ops);
                setAdding(null);
              }}
            >
              Add and validate
            </button>
          </section>
        </div>
      )}
    </aside>
  );
}
