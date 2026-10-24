import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { expect, it, vi } from "vitest";
import {
  contractFor,
  jsonTool,
  publishContract,
} from "../../.opencode/lib/json-schema";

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
from tests.test_dsp_experiment import _document
with tempfile.TemporaryDirectory() as d:
    state = Path(d)
    (state/'flowgraph-ir.json').write_text(json.dumps({'artifact': {'ir_id':'flowgraph-ir-'+'a'*16}}))
    context = {'task_spec': {'task_spec_id': 'task-spec-'+'b'*16, 'messages': [{'message_id':'msg_original'}]},
               'core': {'artifact': {'core_id':'dsp-core-'+'c'*16}},
               'core_review': {'core_review_id':'dsp-core-review-'+'d'*16}}
    experiment = _document(SimpleNamespace(state_dir=state,core_context=lambda:context))
    plan = experiment['simulation_plan']
    for claim in plan['input_basis']['claims']:
        if claim['source_kind'] != 'original_ir': claim.update(source_kind='requirement',source_ref='goal')
    graph = flowgraph_document()
    graph.update(assets=plan['assets'], variables=plan['variables'], nodes=plan['adapter_nodes'] + [graph['nodes'][1]], connections=plan['adapter_connections'])
    experiment = {'schema_version':'dsp-experiment/v3','flowgraph_ir_id':experiment['flowgraph_ir_id'], 'simulation_flowgraph': graph, 'simulation_plan': {k:v for k,v in plan.items() if k in {'input_basis','fixtures','measurement_program','predictions'}}}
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
  }
  expect(execute).not.toHaveBeenCalled();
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
  expect(schema).toContain('"maximum":1000000');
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
    (d: any) => (d.simulation_plan.fixtures[0].sample_count = 1200000),
    (d: any) => (d.simulation_flowgraph.assets[0].path = "relative.cf32"),
    (d: any) => (d.simulation_flowgraph.assets[1].path = "/etc/result.f32"),
    (d: any) => (d.simulation_plan.measurement_program.timeout_seconds = 180),
    (d: any) => delete d.simulation_plan.measurement_program,
    (d: any) => (d.simulation_plan.predictions[0].expected = 1),
  ]) {
    const d = structuredClone(fixtures.experiment);
    mutate(d);
    add("gnu-radio-dsp-experiment_submit", d, false);
  }
  const coreReview = {
    schema_version: "dsp-core-review/v1",
    flowgraph_ir_id: "flowgraph-ir-" + "a".repeat(16),
    core_id: "dsp-core-" + "b".repeat(16),
    verdict: "approved",
    summary: "approved",
    findings: [] as any[],
  };
  add("gnu-radio-dsp-experiment_core_review", coreReview, true);
  add(
    "gnu-radio-dsp-experiment_core_review",
    {
      ...coreReview,
      findings: [{ code: "NOTE", evidence: "core", reason: "resolved" }],
    },
    false,
  );
  add("gnu-radio-flowgraph-ir_emit", fixtures.ir, true);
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
