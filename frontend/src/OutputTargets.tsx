import type { IR } from "./types";

export type OutputTarget = { path: string; writers?: { mode: string }[] };

export function graphOutputs(ir?: IR | null): OutputTarget[] {
  return (ir?.assets ?? []).filter((asset) => asset.direction === "output").map((asset) => ({
    path: asset.path,
    writers: (ir?.nodes ?? []).filter((node) => Object.values(node.parameters ?? {}).some(
      (binding) => binding.kind === "asset_ref" && binding.asset_id === asset.id,
    )).map((node) => {
      const binding = node.parameters.append;
      const value = binding?.kind === "variable_ref"
        ? ir?.variables?.find((variable) => variable.id === binding.variable_id)?.value
        : binding && "value" in binding ? binding.value : false;
      const mode = node.block_id === "blocks_wavfile_sink" ? "overwrite"
        : ["blocks_file_sink", "blocks_file_meta_sink"].includes(node.block_id)
          ? value === true || value === "True" ? "append" : value === false || value === "False" ? "overwrite" : "graph_defined"
          : "graph_defined";
      return { mode };
    }),
  })).filter((item) => item.writers.length > 0);
}

export function OutputTargets({ outputs }: { outputs: OutputTarget[] }) {
  return <div>
    {outputs.length > 0 && <>
      <p>Files are written directly to these destinations:</p>
      <ul>{outputs.map((item) => <li key={item.path}><code>{item.path}</code> · {item.writers?.map((writer) => writer.mode).join(", ") || "graph_defined"}</li>)}</ul>
    </>}
    <p>Starting replaces this task’s previous run logs and report. Partial files are kept if the run fails.</p>
  </div>;
}
