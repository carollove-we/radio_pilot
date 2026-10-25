// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { ReactFlowProps } from "@xyflow/react";
import type { FlowNode } from "../src/mapping";
import type { IR } from "../src/types";
import { Canvas } from "../src/Canvas";

const flow = vi.hoisted(() => ({ props: {} as ReactFlowProps<FlowNode> }));
vi.mock("@xyflow/react", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@xyflow/react")>()),
  ReactFlow: (props: ReactFlowProps<FlowNode>) => {
    flow.props = props;
    return (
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
    );
  },
}));

afterEach(cleanup);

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
