import { tool } from "@opencode-ai/plugin"

type JsonSchema = boolean | Record<string, any>

function resolveReference(reference: string, root: Record<string, any>): JsonSchema {
  if (!reference.startsWith("#/")) {
    throw new Error(`Only local JSON Schema references are supported: ${reference}`)
  }
  return reference
    .slice(2)
    .split("/")
    .map((part) => part.replace(/~1/g, "/").replace(/~0/g, "~"))
    .reduce((value, part) => value?.[part], root)
}

/**
 * Convert the structural subset used by the checked-in schemas to Zod so the
 * OpenCode tool advertises the same contract that Python validates. Runtime
 * cross-artifact and conditional checks remain the recorder's responsibility.
 */
export function zodFromJsonSchema(schema: JsonSchema, root?: Record<string, any>): any {
  if (schema === true) return tool.schema.unknown()
  if (schema === false) return tool.schema.never()
  const document = root ?? schema
  if (schema.$ref) return zodFromJsonSchema(resolveReference(schema.$ref, document), document)
  if (schema.oneOf) {
    const variants = schema.oneOf.map((item: JsonSchema) => zodFromJsonSchema(item, document))
    return variants.length === 1 ? variants[0] : tool.schema.union(variants)
  }
  if (schema.anyOf) {
    const variants = schema.anyOf.map((item: JsonSchema) => zodFromJsonSchema(item, document))
    return variants.length === 1 ? variants[0] : tool.schema.union(variants)
  }
  if (Object.hasOwn(schema, "const")) return tool.schema.literal(schema.const)
  if (schema.enum) {
    const literals = schema.enum.map((value: unknown) => tool.schema.literal(value))
    return literals.length === 1 ? literals[0] : tool.schema.union(literals)
  }
  if (Array.isArray(schema.type)) {
    const variants = schema.type.map((type: string) =>
      zodFromJsonSchema({ ...schema, type }, document),
    )
    return variants.length === 1 ? variants[0] : tool.schema.union(variants)
  }

  let result: any
  switch (schema.type) {
    case "object": {
      const required = new Set<string>(schema.required ?? [])
      const shape = Object.fromEntries(
        Object.entries(schema.properties ?? {}).map(([name, property]) => {
          const field = zodFromJsonSchema(property as JsonSchema, document)
          return [name, required.has(name) ? field : field.optional()]
        }),
      )
      result = tool.schema.object(shape)
      if (schema.additionalProperties === false) result = result.strict()
      else if (typeof schema.additionalProperties === "object") {
        result = result.catchall(zodFromJsonSchema(schema.additionalProperties, document))
      } else result = result.passthrough()
      break
    }
    case "array": {
      result = tool.schema.array(zodFromJsonSchema(schema.items ?? true, document))
      if (schema.minItems !== undefined) result = result.min(schema.minItems)
      if (schema.maxItems !== undefined) result = result.max(schema.maxItems)
      break
    }
    case "string":
      result = tool.schema.string()
      if (schema.minLength !== undefined) result = result.min(schema.minLength)
      if (schema.maxLength !== undefined) result = result.max(schema.maxLength)
      if (schema.pattern) result = result.regex(new RegExp(schema.pattern))
      break
    case "integer":
      result = tool.schema.number().int()
      break
    case "number":
      result = tool.schema.number()
      break
    case "boolean":
      result = tool.schema.boolean()
      break
    case "null":
      result = tool.schema.null()
      break
    default:
      result = tool.schema.unknown()
  }
  return schema.description ? result.describe(schema.description) : result
}
