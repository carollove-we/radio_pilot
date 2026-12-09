import { describe, it, expect } from "vitest";
import { mapIR, nodeAccent, portColor } from "../src/mapping";
import { defaultBinding } from "../src/Bindings";
import type { IR, Block } from "../src/types";

it("uses an EPB's instance ports and binds both ends of its connections", () => {
  const graph = structuredClone(ir);
  const input = { id: "0", domain: "stream", dtype: "complex", vlen: 1 };
  const output = { id: "0", domain: "stream", dtype: "float", vlen: 2 };
  graph.nodes[1] = {
    id: "fft", block_id: "epy_block", description: "Custom FFT", parameters: {},
    embedded_python: { source: "class blk: pass", inputs: [input], outputs: [output] },
  };
  graph.nodes.push({ ...graph.nodes[1], id: "peaks", description: "Peaks" });
  graph.connections[0].to.port = "0";
  graph.connections.push({ from: { node: "fft", port: "1" }, to: { node: "peaks", port: "0" } });
  const resolved = {
    fft: { inputs: [input], outputs: [output, { ...output, id: "1", vlen: 256 }] },
    peaks: { inputs: [{ ...output, vlen: 256 }], outputs: [output] },
  };
  const mapped = mapIR(graph, registry, null, resolved);
  expect(mapped.nodes[1].data.registry?.outputs.map((p) => p.vlen)).toEqual([2, 256]);
  expect(mapped.nodes[2].data.registry?.inputs[0].vlen).toBe(256);
  expect(mapped.nodes[2].data.registry?.label).toBe("Peaks");
  expect(mapped.edges[1]).toMatchObject({ source: "fft", sourceHandle: "1", target: "peaks", targetHandle: "0" });
});

it("uses resolved instance ports instead of catalog multiplicity templates", () => {
  const changed = structuredClone(ir);
  changed.nodes.push({ ...changed.nodes[0], id: "src2" });
  changed.connections[0] = {
    from: { node: "src", port: "3" },
    to: { node: "fft", port: "0" },
  };
  const outputs = [0, 1, 2, 3].map((id) => ({
    id: String(id),
    domain: "stream",
    dtype: "float",
    vlen: 8,
  }));
  const resolved = {
    src2: { inputs: [], outputs: outputs.slice(0, 2) },
    src: { inputs: [], outputs, parameter_types: { vlen: "int" } },
    fft: { inputs: [outputs[0]], outputs: [] },
  };
  const mapped = mapIR(changed, registry, null, resolved);
  expect(mapped.nodes[0].data.registry?.outputs.map((p) => p.id)).toEqual([
    "0",
    "1",
    "2",
    "3",
  ]);
  expect(mapped.nodes[0].data.registry?.outputs[0].vlen).toBe(8);
  expect(mapped.nodes[0].data.registry?.parameters).toEqual(registry[0].parameters);
  expect(mapped.nodes[2].data.registry?.outputs).toHaveLength(2);
  expect(mapped.edges[0].sourceHandle).toBe("3");
  expect(mapped.edges[0].targetHandle).toBe("0");
  expect(registry[0].outputs[0].id).toBe("out");
  const shrunk = mapIR(changed, registry, null, {
    ...resolved,
    src: { inputs: [], outputs: outputs.slice(0, 2) },
  });
  expect(shrunk.nodes[0].data.registry?.outputs).toHaveLength(2);
});
const ir: IR = {
  schema_version: "flowgraph-ir/v1",
  nodes: [
    { id: "src", block_id: "source", role: "source", parameters: {} },
    {
      id: "fft",
      block_id: "fft",
      role: "transform",
      parameters: {
        size: { kind: "literal", value_type: "integer", value: 1024 },
      },
    },
  ],
  connections: [
    { from: { node: "src", port: "out" }, to: { node: "fft", port: "in" } },
  ],
  variables: [],
  assets: [],
  artifact: { ir_id: "flowgraph-ir-test" },
};
const registry: Block[] = [
  {
    id: "source",
    label: "Source",
    category: "Sources",
    parameters: [],
    inputs: [],
    outputs: [{ id: "out", domain: "stream", dtype: "complex" }],
  },
  {
    id: "fft",
    label: "FFT",
    category: "FFT",
    parameters: [],
    inputs: [{ id: "in", domain: "stream", dtype: "complex" }],
    outputs: [],
  },
];
describe("IR to React Flow", () => {
  it("preserves symbolic numeric defaults instead of silently replacing them with zero", () => {
    const p = {
      id: "samp_rate",
      label: "Rate",
      dtype: "int",
      has_default: true,
      default: "samp_rate",
      options: [],
      option_labels: [],
    };
    expect(defaultBinding(p)).toEqual({
      kind: "catalog_symbol",
      value: "samp_rate",
    });
    expect(
      defaultBinding({ ...p, has_default: false, default: null }).value,
    ).toBe("");
  });
  it("uses exact instance IDs, registry ports and semantic handle connections", () => {
    const graph = mapIR(ir, registry, null);
    expect(graph.nodes[1].id).toBe("fft");
    expect(graph.nodes[1].data.node.parameters.size.value).toBe(1024);
    expect(graph.nodes[1].data.registry?.inputs[0].id).toBe("in");
    expect(graph.edges[0]).toMatchObject({
      source: "src",
      target: "fft",
      sourceHandle: "out",
      targetHandle: "in",
    });
  });
  it("reads layout independently and never changes semantic content", () => {
    const before = JSON.stringify(ir);
    const graph = mapIR(ir, registry, {
      ir_id: ir.artifact.ir_id,
      positions: { fft: { x: 100, y: 80 } },
      workspace: {},
    });
    expect(graph.nodes[1].position).toEqual({ x: 100, y: 80 });
    expect(JSON.stringify(ir)).toBe(before);
  });
  it("keeps typed registry defaults", () => {
    expect(
      defaultBinding({
        id: "n",
        label: "N",
        dtype: "int",
        has_default: true,
        default: 1024,
        options: [],
        option_labels: [],
      }),
    ).toEqual({ kind: "literal", value_type: "integer", value: 1024 });
    expect(
      defaultBinding({
        id: "mode",
        label: "Mode",
        dtype: "enum",
        has_default: true,
        default: "float",
        options: ["float", "complex"],
        option_labels: [],
      }),
    ).toEqual({ kind: "catalog_symbol", value: "float" });
  });

  it("assigns GNU Radio semantic colors to ports, edges, and node roles", () => {
    expect(portColor({ domain: "stream", dtype: "complex" }).key).toBe("complex");
    expect(portColor({ domain: "stream", dtype: "float" }).key).toBe("float");
    expect(portColor({ domain: "stream", dtype: "int" }).key).toBe("int");
    expect(portColor({ domain: "stream", dtype: "short" }).key).toBe("short");
    expect(portColor({ domain: "stream", dtype: "byte" }).key).toBe("byte");
    expect(portColor({ domain: "message", dtype: "message" })).toMatchObject({
      key: "message",
      dashed: true,
    });

    const graph = structuredClone(ir);
    graph.nodes.push({
      id: "ctrl",
      block_id: "epy_block",
      parameters: {},
      embedded_python: {
        source: "class blk: pass",
        inputs: [{ id: "in", domain: "message", dtype: "message" }],
        outputs: [{ id: "out", domain: "message", dtype: "message" }],
      },
    });
    graph.connections.push({
      from: { node: "ctrl", port: "out" },
      to: { node: "ctrl", port: "in" },
    });
    const mapped = mapIR(graph, registry, null);
    expect(mapped.edges[0].style).toMatchObject({ stroke: "#3b82f6" });
    expect(mapped.edges[1].style).toMatchObject({
      stroke: "#64748b",
      strokeDasharray: "5 4",
    });
    expect(nodeAccent(graph.nodes[0], registry[0]).kind).toBe("source");
    expect(nodeAccent(graph.nodes[1], registry[1]).kind).toBe("sink");
    expect(nodeAccent(graph.nodes[2]).kind).toBe("epb");
  });
});
