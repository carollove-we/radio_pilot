// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { ReactFlowProps } from "@xyflow/react";
import type { FlowNode } from "../src/mapping";
import type { IR } from "../src/types";
import { Canvas } from "../src/Canvas";
import { Properties } from "../src/Properties";

const flow = vi.hoisted(() => ({ props: {} as ReactFlowProps<FlowNode> }));
vi.mock("@xyflow/react", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@xyflow/react")>()),
  ReactFlow: (props: ReactFlowProps<FlowNode>) => {
    flow.props = props;
    const firstNode = props.nodes?.[0];
    return (
      <>
        <button
          onClick={() =>
            props.onNodesChange?.(
              (props.nodes ?? []).map((node) => ({
                id: node.id,
                type: "dimensions",
                dimensions: { width: 235, height: 160 },
              })),
            )
          }
        >
          Measure nodes
        </button>
        {firstNode && (
          <button onClick={(event) => props.onNodeClick?.(event, firstNode)}>
            Inspect node
          </button>
        )}
      </>
    );
  },
}));

afterEach(cleanup);

it("inspects an EPB without a catalog record on a read-only canvas", () => {
  const input = { id: "0", label: "IQ frame", domain: "stream", dtype: "complex", vlen: 1024 };
  const output = { id: "0", label: "Peaks", domain: "stream", dtype: "float", vlen: 2 };
  const ir: IR = {
    schema_version: "flowgraph-ir/v1", artifact: { ir_id: "graph" },
    nodes: [{
      id: "peaks", block_id: "epy_block", description: "Select the strongest peaks",
      parameters: { size: { kind: "variable_ref", variable_id: "fft_size" } },
      embedded_python: { source: "class blk: pass", inputs: [input], outputs: [output] },
    }],
    variables: [{ id: "fft_size", value_type: "integer", value: 1024 }],
    assets: [], connections: [],
  };
  const inspect = vi.fn();
  render(
    <>
      <Canvas ir={ir} registry={[]} layout={null} readOnly onInspect={inspect} />
      <Properties
        node={ir.nodes[0]}
        registry={undefined}
        ir={ir}
        busy={false}
        ports={{ inputs: [input], outputs: [output], parameter_types: { size: "integer" } }}
      />
    </>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Inspect node" }));
  expect(inspect).toHaveBeenCalledWith("peaks");
  expect(flow.props.nodesDraggable).toBe(false);
  expect(flow.props.nodesConnectable).toBe(false);
  expect(screen.getByText("Select the strongest peaks")).toBeTruthy();
  expect(screen.getByText("IQ frame (0)")).toBeTruthy();
  expect(screen.getByText("Peaks (0)")).toBeTruthy();
  expect(screen.getByText("complex[1024]")).toBeTruthy();
  expect(screen.getByText("float[2]")).toBeTruthy();
  expect(screen.getByText("fft_size = 1024")).toBeTruthy();
  expect(screen.getByText("Python source")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Remove block" })).toBeNull();
});

it("retains measured bounds when instance ports refresh so Fit View can include every node", () => {
  const ir: IR = {
    schema_version: "flowgraph-ir/v1",
    artifact: { ir_id: "graph" },
    nodes: [
      { id: "source", block_id: "source", role: "source", parameters: {} },
      { id: "sink", block_id: "sink", role: "sink", parameters: {} },
    ],
    connections: [],
    variables: [],
    assets: [],
  };
  const registry = [
    {
      id: "source",
      label: "Source",
      category: "Sources",
      parameters: [],
      inputs: [],
      outputs: [],
    },
  ];
  const { rerender } = render(
    <Canvas ir={ir} registry={registry} layout={null} />,
  );
  fireEvent.click(screen.getByRole("button", { name: "Measure nodes" }));
  rerender(
    <Canvas
      ir={ir}
      registry={registry}
      layout={null}
      ports={{
        source: {
          inputs: [],
          outputs: [{ id: "0", domain: "stream", dtype: "float" }],
        },
      }}
    />,
  );
  expect(flow.props.nodes?.map((node) => node.measured)).toEqual([
    { width: 235, height: 160 },
    { width: 235, height: 160 },
  ]);
  expect(flow.props.nodes?.[0].data.registry?.outputs[0].id).toBe("0");
});
