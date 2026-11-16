import { createHash } from "node:crypto";
import { readFileSync, statSync } from "node:fs";
import path from "node:path";
import { stateForToolSession } from "./task-state";

function normalized(value: any): any {
  if (Array.isArray(value)) return value.map(normalized);
  if (value && typeof value === "object")
    return Object.fromEntries(
      Object.keys(value)
        .sort()
        .map((k) => [k, normalized(value[k])]),
    );
  return value;
}
const failures = new Map<string, { key: string; count: number }>();

export function failureAttempt(
  tool: string,
  args: any,
  context: { worktree: string; sessionID: string },
) {
  const state = stateForToolSession(context.worktree, context.sessionID);
  const files = [
    "task-spec.json",
    "active-ir.json",
    "dsp-review.json",
    "reviewer-clearance.json",
    "dsp-experiment.json",
    "dsp-experiment-review.json",
    "dsp-analysis.json",
    "review-evidence/sources.json",
  ];
  try {
    const current = JSON.parse(readFileSync(path.join(state.stateDir, "dsp-experiment.json"), "utf8"));
    const id = current.artifact?.experiment_id;
    if (/^dsp-experiment-[0-9a-f]{16}$/.test(id)) {
      for (const file of ["compilation/report.json", "simulation/report.json", "delivery.json"])
        files.push(path.join("dsp-experiments", id, file));
    }
  } catch { /* No active experiment yet. */ }
  const environment = path.join(context.worktree, ".cache/gnu-radio-environment");
  let snapshot = path.join(environment, "snapshot.json");
  try {
    const ir = JSON.parse(readFileSync(path.join(state.stateDir, "flowgraph-ir.json"), "utf8"));
    const identity = ir.provenance?.environment_snapshot_id;
    if (/^environment-[0-9a-f]{16}$/.test(identity)) {
      const frozen = path.join(environment, "snapshots", identity + ".json");
      if (statSync(frozen).isFile()) snapshot = frozen;
    }
  } catch { /* Planning and pre-archive designs still use the latest scan. */ }
  files.push(snapshot, path.join(context.worktree, ".cache/gnu-radio-blocks/index.json"));
  const stamps = files.map((file) => {
    try {
      if (!path.isAbsolute(file)) {
        const value = JSON.parse(
          readFileSync(path.resolve(state.stateDir, file), "utf8"),
        );
        const stable = JSON.stringify(normalized(value), (key, v) =>
          ["recorded_at", "captured_at", "created_at"].includes(key)
            ? undefined
            : v,
        );
        return [file, createHash("sha256").update(stable).digest("hex")];
      }
      const s = statSync(path.resolve(state.stateDir, file), { bigint: true });
      return [file, String(s.size), String(s.mtimeNs), String(s.ctimeNs)];
    } catch {
      return [file, null];
    }
  });
  const key = createHash("sha256")
    .update(JSON.stringify([tool, normalized(args), stamps]))
    .digest("hex");
  const owner = context.sessionID + ":" + tool;
  const previous = failures.get(owner);
  const count = previous?.key === key ? previous.count : 0;
  const blocked = () =>
    JSON.stringify({
      stage: "current",
      status: "blocked",
      route: "blocked",
      error: "Repeated identical failure without stage or evidence progress",
      tool,
      attempts: 3,
      instruction:
        "Stop this attempt and report the missing evidence or failed operation. Changed evidence, corrected parameters or explicit reread permits recovery.",
    });
  const noteFailure = () => {
    if (args.reread) return false;
    failures.set(owner, { key, count: count + 1 });
    return count + 1 >= 3;
  };
  return {
    check() {
      if (!args.reread && count >= 3) throw new Error(blocked());
    },
    success() {
      failures.delete(owner);
    },
    noteFailure,
    blocked,
    fail(error: unknown) {
      if (noteFailure()) throw new Error(blocked());
      throw error;
    },
  };
}
