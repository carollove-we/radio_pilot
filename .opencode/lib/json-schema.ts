import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createHash } from "node:crypto";
import Ajv2020 from "ajv/dist/2020.js";
import { tool, type ToolContext } from "@opencode-ai/plugin";
import { failureAttempt } from "./failure-progress";

const directory = fileURLToPath(
  new URL("../../src/gnu_radio_artifact_schema/schemas/", import.meta.url),
);
const documents = new Map<string, any>();
function document(name: string): any {
  if (!documents.has(name))
    documents.set(
      name,
      JSON.parse(fs.readFileSync(path.join(directory, name), "utf8")),
    );
  return documents.get(name);
}

// Bundle references without translating JSON Schema into another type system.
export function contractFor(name: string): any {
  const file = "agent-tools-v1.schema.json";
  let selected = document(file).$defs[name];
  if (!selected) throw new Error(`Unknown tool contract: ${name}`);
  while (selected.$ref?.startsWith("#/$defs/"))
    selected = document(file).$defs[selected.$ref.slice(8)];
  const definitions: Record<string, any> = {};
  const seen = new Map<string, string>();
  function walk(value: any, origin: string): any {
    if (Array.isArray(value)) return value.map((v) => walk(v, origin));
    if (!value || typeof value !== "object") return value;
    const result: Record<string, any> = {};
    for (const [key, item] of Object.entries(value)) {
      if (["$id", "$schema", "$defs"].includes(key)) continue;
      if (key !== "$ref") {
        result[key] = walk(item, origin);
        continue;
      }
      const [filename, fragment = ""] = String(item).split("#");
      const targetFile = filename || origin;
      const identity = targetFile + "#" + fragment;
      let id = seen.get(identity);
      if (!id) {
        id =
          "ref_" +
          createHash("sha256").update(identity).digest("hex").slice(0, 16);
        seen.set(identity, id);
        definitions[id] = {};
        const target = fragment
          .split("/")
          .slice(1)
          .reduce(
            (node, part) => node[part.replace(/~1/g, "/").replace(/~0/g, "~")],
            document(targetFile),
          );
        if (target === undefined)
          throw new Error(`Unresolved schema reference: ${identity}`);
        definitions[id] = walk(target, targetFile);
      }
      result.$ref = "#/$defs/" + id;
    }
    return result;
  }
  return { ...walk(selected, file), $defs: definitions };
}

const validator = new Ajv2020({
  strict: false,
  allErrors: true,
  validateFormats: false,
});
const contracts = new Map<
  string,
  { schema: any; validate: ReturnType<typeof validator.compile> }
>();
function get(name: string) {
  if (!contracts.has(name)) {
    const schema = contractFor(name);
    contracts.set(name, { schema, validate: validator.compile(schema) });
  }
  return contracts.get(name)!;
}

export function publishContract(
  name: string,
  output: { parameters: any; jsonSchema?: any },
) {
  // $defs also contains shared arguments (notably `task` for artifact task_id).
  // Those names must never replace native tools such as OpenCode's `task`.
  if (!name.startsWith("gnu-radio-") && name !== "webfetch") return;
  // OpenCode 1.18.31 keeps its internal Effect schema in `parameters` and
  // publishes `jsonSchema` verbatim. Replacing parameters with JSON would make
  // the runtime attempt to decode JSON as an Effect schema.
  if (document("agent-tools-v1.schema.json").$defs[name])
    output.jsonSchema = structuredClone(get(name).schema);
}

export function jsonTool(
  name: string,
  definition: {
    description: string;
    execute: (args: any, context: ToolContext) => Promise<string> | string;
  },
) {
  const { schema, validate } = get(name);
  // The SDK requires an args placeholder. The definition hook supplies the raw
  // JSON contract; Ajv below owns validation, without translating to Zod.
  return tool({
    description: definition.description,
    args: {},
    async execute(args: any, context) {
      const attempt = failureAttempt(name, args, context);
      attempt.check();
      try {
        if (schema["x-agent"] && context.agent !== schema["x-agent"])
          throw new Error(schema["x-agent"] === "dsp-reviewer" ? "Independent Reviewer required" : `Tool restricted to ${schema["x-agent"]}`);
        if (!validate(args))
          throw new Error(
            JSON.stringify({
              error: "TOOL_ARGUMENTS_INVALID",
              tool: name,
              expected_fields: Object.keys(schema.properties ?? {}),
              required_fields: schema.required ?? [],
              details: validate.errors?.slice(0, 5).map((e) => ({
                path: e.instancePath || "/",
                message: e.message,
                ...e.params,
              })),
              instruction:
                "Correct the listed fields against this tool's JSON Schema and send the declared object directly. Do not add wrappers or stringify objects.",
            }),
          );
        const result = await definition.execute(args, context);
        attempt.success();
        return result;
      } catch (error) {
        return attempt.fail(error);
      }
    },
  });
}
