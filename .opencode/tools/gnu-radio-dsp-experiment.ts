import path from "node:path";
import { tool, type ToolContext } from "@opencode-ai/plugin";
import { spawnPython } from "../lib/agent-process";
import coreSelectionSchema from "../../src/gnu_radio_artifact_schema/schemas/dsp-core-selection-v1.schema.json";
import coreReviewSchema from "../../src/gnu_radio_artifact_schema/schemas/dsp-core-review-v1.schema.json";
import experimentSchema from "../../src/gnu_radio_artifact_schema/schemas/dsp-experiment-v1.schema.json";
import experimentReviewSchema from "../../src/gnu_radio_artifact_schema/schemas/dsp-experiment-review-v1.schema.json";
import analysisSchema from "../../src/gnu_radio_artifact_schema/schemas/dsp-analysis-v1.schema.json";

import { zodFromJsonSchema } from "../lib/json-schema";
import {
  stateForSession,
  stateForTaskID,
  taskIDPattern,
} from "../lib/task-state";

async function invoke(
  action: string,
  context: ToolContext,
  taskID: string,
  stateDir: string,
  document?: object,
  expected?: { irID: string; experimentID: string; reviewID: string },
): Promise<string> {
  const worktree = context.worktree;
  const args = [
    path.join(worktree, ".venv/bin/python"),
    "-m",
    "gnu_radio_dsp_experiment",
    action,
    "--state-dir",
    stateDir,
    "--task-id",
    taskID,
  ];
  if (document !== undefined) args.push("--document", JSON.stringify(document));
  if (expected !== undefined)
    args.push(
      "--expect-ir-id",
      expected.irID,
      "--expect-experiment-id",
      expected.experimentID,
      "--expect-review-id",
      expected.reviewID,
    );
  const child = spawnPython(
    args,
    {
      cwd: worktree,
      env: { ...process.env, PYTHONPATH: path.join(worktree, "src") },
      stdout: "pipe",
      stderr: "pipe",
    },
    context.abort,
  );
  const [stdout, stderr, code] = await Promise.all([
    new Response(child.stdout).text(),
    new Response(child.stderr).text(),
    child.exited,
  ]);
  if (code !== 0)
    throw new Error(stderr.trim() || `gra-dsp-experiment exited with ${code}`);
  const result = JSON.parse(stdout);
  if (result.task_id !== undefined && result.task_id !== taskID) {
    throw new Error("DSP experiment result belongs to another task");
  }
  return JSON.stringify(result, null, 2);
}

const parentTaskID = tool.schema
  .string()
  .regex(taskIDPattern)
  .describe(
    "Exact parent task ID supplied by Planner; do not use the child session ID",
  );
const expectedIDs = {
  expected_ir_id: tool.schema.string().regex(/^flowgraph-ir-[a-f0-9]{16}$/),
  expected_experiment_id: tool.schema
    .string()
    .regex(/^dsp-experiment-[a-f0-9]{16}$/),
  expected_review_id: tool.schema
    .string()
    .regex(/^dsp-experiment-review-[a-f0-9]{16}$/),
};

// Historical artifacts retain the v1 read schema; every new tool submission
// advertises the reviewed measurement program as required.
const experimentSubmissionSchema = {
  ...experimentSchema,
  properties: {
    ...experimentSchema.properties,
    simulation_plan: {
      ...experimentSchema.properties.simulation_plan,
      required: [
        ...experimentSchema.properties.simulation_plan.required,
        "measurement_program",
      ],
    },
  },
};

export const core_submit = tool({
  description:
    "Select DSP computation nodes from the cleared original IR. The tool projects the exact core and records it for independent core review; it does not create simulation input or GRC.",
  args: {
    task_id: parentTaskID,
    document: zodFromJsonSchema(coreSelectionSchema),
  },
  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    return invoke(
      "core-submit",
      context,
      state.taskID,
      state.stateDir,
      args.document,
    );
  },
});

export const core_context = tool({
  description:
    "Load the cleared original IR, trusted user request and clarifications, exact DSP core projection, and current independent core review.",
  args: { task_id: parentTaskID },
  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    return invoke("core-context", context, state.taskID, state.stateDir);
  },
});

export const core_review = tool({
  description:
    "Reviewer records an independent decision on DSP core selection and boundary coverage, before any simulation input is generated.",
  args: {
    task_id: parentTaskID,
    document: zodFromJsonSchema(coreReviewSchema),
  },
  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    return invoke(
      "core-review",
      context,
      state.taskID,
      state.stateDir,
      args.document,
    );
  },
});

export const core_status = tool({
  description:
    "Planner verifies the persisted DSP core selection and independent core-review decision.",
  args: {},
  async execute(_args, context) {
    const state = stateForSession(context.worktree, context.sessionID);
    return invoke("core-context", context, state.taskID, state.stateDir);
  },
});

function expectation(args: {
  expected_ir_id: string;
  expected_experiment_id: string;
  expected_review_id: string;
}) {
  return {
    irID: args.expected_ir_id,
    experimentID: args.expected_experiment_id,
    reviewID: args.expected_review_id,
  };
}

export const submit = tool({
  description:
    "Bind an independently approved DSP core to sourced facts, generated fixtures, simulation adapters, Analyst-defined measurement Python/output types, and frozen typed predictions. Reviewer must approve the entire method before execution. External IQ is not a simulation fixture; no GRC is generated.",
  args: {
    task_id: parentTaskID,
    document: zodFromJsonSchema(experimentSubmissionSchema),
  },
  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    return invoke(
      "submit",
      context,
      state.taskID,
      state.stateDir,
      args.document,
    );
  },
});

export const context = tool({
  description:
    "Load exact original IR, DSP core projection, simulation graph, and current independent experiment review for the Planner-supplied task.",
  args: { task_id: parentTaskID },
  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    return invoke("context", context, state.taskID, state.stateDir);
  },
});

export const review = tool({
  description:
    "Reviewer records the separate simulation-plan review of input provenance, fixture relevance, adapters, and pre-run predictions against an already approved DSP core. Only approved verdict opens simulation.",
  args: {
    task_id: parentTaskID,
    document: zodFromJsonSchema(experimentReviewSchema),
  },
  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    return invoke(
      "review",
      context,
      state.taskID,
      state.stateDir,
      args.document,
    );
  },
});

export const status = tool({
  description:
    "Planner reads the current DSP experiment and independent review from its own task state.",
  args: {},
  async execute(_args, context) {
    const state = stateForSession(context.worktree, context.sessionID);
    return invoke("context", context, state.taskID, state.stateDir);
  },
});

export const generate = tool({
  description:
    "After independent approval, generate only the headless DSP simulation GRC, not the original full graph.",
  args: { task_id: parentTaskID, ...expectedIDs },
  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    return invoke(
      "generate",
      context,
      state.taskID,
      state.stateDir,
      undefined,
      expectation(args),
    );
  },
});

export const compile = tool({
  description:
    "Compile approved DSP simulation GRC directly on the host with time and resource limits; retain Python and diagnostic evidence. This is not a network or filesystem sandbox.",
  args: { task_id: parentTaskID, ...expectedIDs },
  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    return invoke(
      "compile",
      context,
      state.taskID,
      state.stateDir,
      undefined,
      expectation(args),
    );
  },
});

export const compile_get = tool({
  description:
    "Planner verifies persisted DSP compilation report and Python hash.",
  args: {},
  async execute(_args, context) {
    const state = stateForSession(context.worktree, context.sessionID);
    return invoke("compile-get", context, state.taskID, state.stateDir);
  },
});

export const run = tool({
  description:
    "Run approved compiled DSP experiment directly on the host with deterministic inputs and compare outputs to frozen Analyst predictions. No network or filesystem sandbox is provided.",
  args: { task_id: parentTaskID, ...expectedIDs },
  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    return invoke(
      "run",
      context,
      state.taskID,
      state.stateDir,
      undefined,
      expectation(args),
    );
  },
});

export const run_get = tool({
  description:
    "Planner verifies persisted DSP simulation report, prediction checks, input, output, and runtime log hashes.",
  args: {},
  async execute(_args, context) {
    const state = stateForSession(context.worktree, context.sessionID);
    return invoke("run-get", context, state.taskID, state.stateDir);
  },
});

export const finalize = tool({
  description:
    "Only after DSP predictions pass, generate and compile original approved full IR; return GRC/Python delivery or compiler fault.",
  args: { task_id: parentTaskID, ...expectedIDs },
  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    return invoke(
      "finalize",
      context,
      state.taskID,
      state.stateDir,
      undefined,
      expectation(args),
    );
  },
});

export const report = tool({
  description:
    "Persist Analyst fault attribution or release report, with self-check and verified review/compile/simulation evidence IDs.",
  args: { task_id: parentTaskID, document: zodFromJsonSchema(analysisSchema) },
  async execute(args, context) {
    const state = stateForTaskID(context.worktree, args.task_id);
    return invoke(
      "report",
      context,
      state.taskID,
      state.stateDir,
      args.document,
    );
  },
});

export const analysis_get = tool({
  description:
    "Planner verifies the current persisted Analyst attribution and its linked evidence before routing a fault or release.",
  args: {},
  async execute(_args, context) {
    const state = stateForSession(context.worktree, context.sessionID);
    return invoke("analysis-get", context, state.taskID, state.stateDir);
  },
});
