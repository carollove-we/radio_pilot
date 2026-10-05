import { describe, it, expect } from "vitest";
import { mapIR } from "../src/mapping";
import { defaultBinding } from "../src/Bindings";
import type { IR, Block } from "../src/types";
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
});
