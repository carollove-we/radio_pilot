import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { expect, it, vi } from "vitest";
import {
  contractFor,
  jsonTool,
  publishContract,
} from "../../.opencode/lib/json-schema";
import { describe as describeBlock, search } from "../../.opencode/tools/gnu-radio-blocks";
import { activeState, stateForTaskID, taskIDForSession } from "../../.opencode/lib/task-state";

const root = path.resolve("..");
const python = path.join(root, ".venv/bin/python");
const fixtures = JSON.parse(
  execFileSync(
    python,
    [
      "-c",
      `
import json, tempfile
from pathlib import Path
from types import SimpleNamespace
from tests.test_flowgraph_ir import flowgraph_document
from tests.test_review import review_document
from tests.test_complete_experiment import complete_fixture
with tempfile.TemporaryDirectory() as d:
    workflow, experiment = complete_fixture(Path(d))
    print(json.dumps({'ir':flowgraph_document(), 'review':review_document('flowgraph-ir-'+'a'*16),
                      'experiment': experiment}))
`,
    ],
    { cwd: root, encoding: "utf8" },
  ),
);
const task_id = "task-1234567890abcdef";
const ctx = {
  worktree: root,
  sessionID: "contract-validation",
  agent: "dsp-reviewer",
} as any;

it("directs exact EPB lookups to the original IR", async () => {
  for (const reply of [
    await search.execute({ query: " Embedded Python Block " } as never, ctx),
    await describeBlock.execute({ block_id: "epy_block" } as never, ctx),
  ]) {
    expect(JSON.parse(typeof reply === "string" ? reply : reply.output)).toMatchObject({
      block_id: "epy_block",
      status: "embedded_python",
      submit_tool: "gnu-radio-flowgraph-ir_emit",
    });
  }
});

it("keeps native task schemas separate from shared argument definitions", () => {
  for (const name of ["task", "task_id", "empty", "receipt", "question"]) {
    const parameters = { nativeRuntime: true };
    const nativeSchema = {
      type: "object",
      properties: {
        description: { type: "string" },
        prompt: { type: "string" },
        subagent_type: { type: "string" },
      },
      required: ["description", "prompt", "subagent_type"],
    };
    const output = { parameters, jsonSchema: nativeSchema };
    publishContract(name, output);
    expect(output.parameters).toBe(parameters);
    expect(output.jsonSchema).toBe(nativeSchema);
  }
});

it("does not publish retired tools or accept their former contracts", async () => {
  for (const name of [
    "gnu-radio-workflow_update_requirements",
    "gnu-radio-dsp-review_context", "gnu-radio-dsp-review_status",
    "gnu-radio-dsp-review_get", "gnu-radio-dsp-review_resolve",
    "gnu-radio-dsp-experiment_context", "gnu-radio-dsp-experiment_status",
    "gnu-radio-grc_generate", "gnu-radio-compile_run",
  ]) {
    expect(() => contractFor(name)).toThrow("Unknown tool contract");
    const output = { parameters: {} };
    publishContract(name, output);
    expect(output).not.toHaveProperty("jsonSchema");
  }
  const original = await import("../../.opencode/tools/gnu-radio-dsp-review");
  const experiment = await import("../../.opencode/tools/gnu-radio-dsp-experiment");
  const workflow = await import("../../.opencode/tools/gnu-radio-workflow");
  const compile = await import("../../.opencode/tools/gnu-radio-compile");
  for (const name of ["context", "status", "get", "resolve"])
    expect(original).not.toHaveProperty(name);
  for (const name of ["context", "status"])
    expect(experiment).not.toHaveProperty(name);
  expect(workflow).not.toHaveProperty("update_requirements");
  expect(compile).not.toHaveProperty("run");
});

it("does not suggest a document wrapper for tools without that argument", async () => {
  const execute = vi.fn();
  const tool = jsonTool("gnu-radio-context_read", {
    description: "reader",
    execute,
  });
  await expect(tool.execute({ document: {} } as never, ctx)).rejects.toThrow(
    "TOOL_ARGUMENTS_INVALID",
  );
  try {
    await tool.execute({ document: {} } as never, ctx);
  } catch (error) {
    const result = JSON.parse((error as Error).message);
    expect(result.instruction).not.toContain("including document");
    expect(result.tool).toBe("gnu-radio-context_read");
    expect(result.expected_fields).toContain("task_id");
    expect(result.expected_fields).not.toContain("document");
    expect(result.required_fields).toContain("task_id");
  }
  expect(execute).not.toHaveBeenCalled();
});

it("resolves the sole design and preserves the last binding of a historical conversation", () => {
  const worktree = fs.mkdtempSync(path.join(os.tmpdir(), "gra-design-state-"));
  try {
    const session = "conversation-session";
    const conversation = stateForTaskID(worktree, taskIDForSession(session));
    const design = stateForTaskID(worktree, "task-0000000000000001");
    fs.mkdirSync(conversation.stateDir, { recursive: true });
    fs.mkdirSync(design.stateDir, { recursive: true });
    expect(activeState(worktree, session)).toEqual(conversation);

    const metadata = { design_id: design.taskID, conversation_id: conversation.taskID };
    fs.writeFileSync(path.join(design.stateDir, "design.json"), JSON.stringify(metadata));
    const binding = path.join(conversation.stateDir, "design-binding.json");
    fs.writeFileSync(binding, JSON.stringify({ design_id: design.taskID }));
    expect(activeState(worktree, session)).toEqual(design);

    fs.unlinkSync(binding);
    fs.writeFileSync(path.join(conversation.stateDir, "designs.json"), JSON.stringify({
      conversation_id: conversation.taskID,
      active_design_id: design.taskID,
      designs: [{ design_id: "task-0000000000000002" }, metadata],
    }));
    expect(activeState(worktree, session)).toEqual(design);
  } finally {
    fs.rmSync(worktree, { recursive: true });
  }
});

it("keeps only initialization and revision tools for the conversation design", () => {
  expect(() => contractFor("gnu-radio-workflow_design_list")).toThrow("Unknown tool");
  expect(() => contractFor("gnu-radio-workflow_design_select")).toThrow("Unknown tool");
});

it("requires an explicit question index on clarification references for both design write tools", async () => {
  for (const name of ["gnu-radio-workflow_design_create", "gnu-radio-workflow_design_requirements"]) {
    const execute = vi.fn(async () => "recorded");
    const definition = jsonTool(name, { description: "design", execute });
    const args = {
      task_id, summary: "An offline converter.",
      ...(name.endsWith("_create")
        ? { title: "Converter" }
        : { expected_epoch: 1, expected_task_spec_id: "task-spec-" + "a".repeat(16) }),
    };
    for (const ref of ["msg_question", "call_q", "msg_question:call_q", "msg_question:call_q:-1", "msg_question:call_q:01"])
      await expect(definition.execute({ ...args, requirements: [{
        id: "bandwidth", text: "Use 20 kHz bandwidth.", sources: [
          { source_kind: "clarification_answer", source_ref: ref },
        ],
      }] } as never, { ...ctx, agent: "gnu-radio-block-planner" })).rejects.toThrow("TOOL_ARGUMENTS_INVALID");
    expect(execute).not.toHaveBeenCalled();
    await definition.execute({ ...args, requirements: [{
      id: "bandwidth", text: "Use 20 kHz bandwidth.", sources: [
        { source_kind: "clarification_answer", source_ref: "msg_question:call_q:0" },
      ],
    }] } as never, { ...ctx, agent: "gnu-radio-block-planner" });
    expect(execute).toHaveBeenCalledTimes(1);
  }
});

it("publishes unconverted JSON schemas for every project tool", () => {
  const defs = JSON.parse(
    fs.readFileSync(
      path.join(
        root,
        "src/gnu_radio_artifact_schema/schemas/agent-tools-v1.schema.json",
      ),
      "utf8",
    ),
  ).$defs;
  for (const name of [
    ...Object.keys(defs).filter((k) => k.startsWith("gnu-radio-")),
    "webfetch",
  ]) {
    const output: { parameters: any; jsonSchema?: any } = { parameters: {} };
    publishContract(name, output);
    expect(output.jsonSchema).toEqual(contractFor(name));
    expect(JSON.stringify(output)).not.toContain(
      "dsp-experiment-v1.schema.json",
    );
  }
  const schema = JSON.stringify(contractFor("gnu-radio-dsp-experiment_submit"));
  expect(schema).toContain('"maxItems":128');
  expect(schema).not.toContain('"complex_multitone_burst"');
  expect(schema).toContain('"maximum":120');
  expect(schema).toContain('"oneOf"');
  expect(schema).toContain('"allOf"');
});

it("matches Python JSON Schema validation on full objects and rejects errors before execution", async () => {
  const cases: { name: string; args: any; valid: boolean }[] = [];
  function add(name: string, document: any, valid: boolean) {
    cases.push({
      name,
      args: {
        ...(name === "gnu-radio-flowgraph-ir_emit" ? {} : { task_id }),
        document,
        ...([
          "gnu-radio-flowgraph-ir_emit",
          "gnu-radio-dsp-experiment_submit",
          "gnu-radio-dsp-experiment_review",
          "gnu-radio-dsp-experiment_report",
        ].includes(name)
          ? { expected_epoch: 1 }
          : {}),
        ...(name === "gnu-radio-dsp-experiment_submit"
          ? { expected_experiment_id: null }
          : {}),
      },
      valid,
    });
  }
  add("gnu-radio-dsp-experiment_submit", fixtures.experiment, true);
  const relativeCapture = structuredClone(fixtures.experiment);
  relativeCapture.simulation_flowgraph.assets[1].path = "captures/result.f32";
  add("gnu-radio-dsp-experiment_submit", relativeCapture, true);
  for (const mutate of [
    (d: any) => (d.simulation_plan.cases[0].fixtures[0].sample_count = 1200000),
    (d: any) => (d.simulation_flowgraph.assets[0].path = "relative.cf32"),
    (d: any) => (d.simulation_flowgraph.assets[1].path = "/etc/result.f32"),
    (d: any) => (d.simulation_plan.measurement_program.timeout_seconds = 180),
    (d: any) => delete d.simulation_plan.measurement_program,
    (d: any) => (d.simulation_plan.cases[0].predictions[0].unknown_field = 1),
  ]) {
    const d = structuredClone(fixtures.experiment);
    mutate(d);
    add("gnu-radio-dsp-experiment_submit", d, false);
  }
  const experimentReview = {
    schema_version: "dsp-experiment-review/v1",
    flowgraph_ir_id: "flowgraph-ir-" + "a".repeat(16),
    experiment_id: "dsp-experiment-" + "b".repeat(16),
    verdict: "approved",
    summary: "approved",
    findings: [] as any[],
  };
  add("gnu-radio-dsp-experiment_review", experimentReview, true);
  add(
    "gnu-radio-dsp-experiment_review",
    {
      ...experimentReview,
      findings: [{ code: "NOTE", evidence: "core", reason: "resolved" }],
    },
    false,
  );
  add("gnu-radio-flowgraph-ir_emit", fixtures.ir, true);
  const parentOnly = structuredClone(fixtures.ir);
  delete parentOnly.validation;
  parentOnly.lineage = { parent_flowgraph_ir_id: "flowgraph-ir-" + "a".repeat(16) };
  add("gnu-radio-flowgraph-ir_emit", parentOnly, true);
  const incompleteReview = structuredClone(parentOnly);
  incompleteReview.lineage.source_review_id = "dsp-review-" + "b".repeat(16);
  add("gnu-radio-flowgraph-ir_emit", incompleteReview, false);
  for (const [value_type, value, valid] of [
    ["integer_array", [1, -1, 0], true],
    ["number_array", [0.25, 0.5, 0.25], true],
    ["complex_array", [{ real: 1, imag: -0.5 }, 0], true],
    ["number_array", [[1, 2]], false],
    ["integer_array", [true], false],
    ["complex_array", [{ real: 1 }], false],
  ] as const) {
    const arrayIR = structuredClone(fixtures.ir);
    arrayIR.variables.push({ id: "taps", value_type, value });
    arrayIR.nodes[1].parameters.taps = { kind: "literal", value_type, value };
    add("gnu-radio-flowgraph-ir_emit", arrayIR, valid);
  }
  const ir = structuredClone(fixtures.ir);
  ir.variables = [{ id: "bad", value_type: "integer", value: "wrong type" }];
  add("gnu-radio-flowgraph-ir_emit", ir, false);
  add("gnu-radio-dsp-review_submit", fixtures.review, true);
  const review = structuredClone(fixtures.review);
  review.verdict = "plausible";
  review.questions = ["unresolved"];
  add("gnu-radio-dsp-review_submit", review, false);
  add(
    "gnu-radio-dsp-experiment_submit",
    JSON.stringify(fixtures.experiment),
    false,
  );
  const schemas = Object.fromEntries(
    cases.map((c) => [c.name, contractFor(c.name)]),
  );
  const pythonValid = JSON.parse(
    execFileSync(
      python,
      [
        "-c",
        `
import json,sys
from jsonschema import Draft202012Validator
v=json.load(sys.stdin)
print(json.dumps([Draft202012Validator(v['schemas'][c['name']]).is_valid(c['args']) for c in v['cases']]))
`,
      ],
      {
        input: JSON.stringify({ schemas, cases }),
        cwd: root,
        encoding: "utf8",
      },
    ),
  );
  expect(pythonValid).toEqual(cases.map((c) => c.valid));
  for (const c of cases) {
    const execute = vi.fn(async () => "saved");
    const definition = jsonTool(c.name, { description: "test", execute });
    if (c.valid)
      await expect(definition.execute(c.args, ctx)).resolves.toBe("saved");
    else
      await expect(definition.execute(c.args, ctx)).rejects.toThrow(
        "TOOL_ARGUMENTS_INVALID",
      );
    expect(execute).toHaveBeenCalledTimes(c.valid ? 1 : 0);
  }
});

it.each(["execute", "generate", "compile", "run", "finalize"])("requires epoch for %s even with matching evidence IDs", async (action) => {
  const execute = vi.fn(async () => "saved");
  const definition = jsonTool("gnu-radio-dsp-experiment_" + action, { description: "test", execute });
  const suffix = "a".repeat(16);
  const request = { task_id: "task-" + suffix, expected_ir_id: "flowgraph-ir-" + suffix,
    expected_experiment_id: "dsp-experiment-" + suffix, expected_review_id: "dsp-experiment-review-" + suffix };
  await expect(definition.execute(request as never, ctx)).rejects.toThrow("TOOL_ARGUMENTS_INVALID");
  expect(execute).not.toHaveBeenCalled();
  await expect(definition.execute({ ...request, expected_epoch: 3 } as never, ctx)).resolves.toBe("saved");
});

it("accepts a single complete experiment and confines effective snapshots to Planner sources", async () => {
  const experiment = structuredClone(fixtures.experiment);
  const execute = vi.fn(() => "recorded");
  const submit = jsonTool("gnu-radio-dsp-experiment_submit", {
    description: "submit",
    execute,
  });
  await submit.execute(
    {
      task_id,
      document: experiment,
      expected_epoch: 1,
      expected_experiment_id: null,
    } as never,
    {
      ...ctx,
      agent: "simulation-analyst",
    },
  );
  expect(execute).toHaveBeenCalledTimes(1);
  const update = jsonTool("gnu-radio-workflow_design_requirements", {
    description: "update",
    execute,
  });
  const args = {
    task_id,
    expected_task_spec_id: "task-spec-" + "a".repeat(16),
    expected_epoch: 1,
    summary: "An offline receiver design.",
    requirements: [
      {
        id: "goal",
        text: "Build an offline receiver.",
        sources: [
          { source_kind: "user_message", source_ref: "trusted-message" },
        ],
      },
    ],
  };
  await expect(update.execute(args as never, ctx)).rejects.toThrow(
    "restricted",
  );
  await update.execute(args as never, {
    ...ctx,
    agent: "gnu-radio-block-planner",
  });
  await expect(
    update.execute({ ...args, text: "invented request" } as never, {
      ...ctx,
      agent: "gnu-radio-block-planner",
    }),
  ).rejects.toThrow("TOOL_ARGUMENTS_INVALID");
});

it("supports batch queries in gnu-radio-blocks_search and block_ids in gnu-radio-blocks_describe", async () => {
  for (const [name, args] of [
    ["gnu-radio-blocks_search", { queries: ["file source", "multiply const"], limit: 3 }],
    ["gnu-radio-blocks_search", { query: "file source" }],
    ["gnu-radio-blocks_describe", { block_ids: ["blocks_file_source", "blocks_null_sink"] }],
    ["gnu-radio-blocks_describe", { block_id: "blocks_file_source" }],
  ] as const) {
    const execute = vi.fn(async () => "ok");
    const tool = jsonTool(name, { description: "test", execute });
    await expect(tool.execute(args as never, ctx)).resolves.toBe("ok");
    expect(execute).toHaveBeenCalledTimes(1);
  }
  const execute = vi.fn(async () => "ok");
  const badSearch = jsonTool("gnu-radio-blocks_search", { description: "test", execute });
  await expect(badSearch.execute({ limit: 3 } as never, ctx)).rejects.toThrow(
    "TOOL_ARGUMENTS_INVALID",
  );
  await expect(
    badSearch.execute({ query: "a", queries: ["b"] } as never, ctx),
  ).rejects.toThrow("TOOL_ARGUMENTS_INVALID");
});


it("requires cases even for one scenario and rejects plan-level fixture declarations", async () => {
  const execute = vi.fn(async () => "recorded");
  const submit = jsonTool("gnu-radio-dsp-experiment_submit", { description: "submit", execute });
  const payload = (document: any) => ({ task_id, expected_epoch: 2, expected_experiment_id: null, document });
  const single = structuredClone(fixtures.experiment);
  const plan = single.simulation_plan;
  const [firstCase] = plan.cases;
  await expect(submit.execute(payload(single) as never, ctx)).resolves.toBe("recorded");
  const legacy = structuredClone(single);
  delete legacy.simulation_plan.cases;
  legacy.simulation_plan.fixtures = firstCase.fixtures;
  legacy.simulation_plan.predictions = firstCase.predictions;
  await expect(submit.execute(payload(legacy) as never, ctx)).rejects.toThrow("TOOL_ARGUMENTS_INVALID");
  plan.cases.push({ ...structuredClone(firstCase), id: "other-tone" });
  await expect(submit.execute(payload(single) as never, ctx)).resolves.toBe("recorded");
  expect(execute).toHaveBeenCalledTimes(2);
});

it("accepts lightweight engine declarations and rejects legacy waveform fields", async () => {
  const execute = vi.fn(async () => "recorded");
  const submit = jsonTool("gnu-radio-dsp-experiment_submit", { description: "submit", execute });
  const document = structuredClone(fixtures.experiment);
  document.simulation_flowgraph.assets[0].format = ["f32_le", "wav_pcm16"];
  const fixture = document.simulation_plan.cases[0].fixtures[0];
  fixture.sample_format = "wav_pcm16";
  fixture.nodes[0].args.real = true;
  await submit.execute({ task_id, expected_epoch: 2, expected_experiment_id: null, document } as never, ctx);
  fixture.waveform = "complex_exponential"; // Legacy envelope is structurally rejected; numeric typing is checked by the backend engine.
  await expect(submit.execute({
    task_id, expected_epoch: 2, expected_experiment_id: null, document,
  } as never, ctx)).rejects.toThrow("TOOL_ARGUMENTS_INVALID");
  expect(execute).toHaveBeenCalledTimes(1);
});
