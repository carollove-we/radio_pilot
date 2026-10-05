import type { Binding, Parameter, IR } from "./types";
export function defaultBinding(parameter: Parameter): Binding {
  const value = parameter.default;
  if (parameter.options.length)
    return {
      kind: "catalog_symbol",
      value: String(value ?? parameter.options[0]),
    };
  if (parameter.dtype.startsWith("file_"))
    return { kind: "asset_ref", asset_id: "" };
  if (
    !["string", "bool"].includes(parameter.dtype) &&
    typeof value === "string" &&
    value.trim() &&
    !Number.isFinite(Number(value))
  )
    return { kind: "catalog_symbol", value };
  if (["int", "short", "byte"].includes(parameter.dtype))
    return {
      kind: "literal",
      value_type: "integer",
      value:
        value === null ||
        value === undefined ||
        (typeof value === "string" && !value.trim())
          ? ""
          : Number(value),
    };
  if (["float", "real"].includes(parameter.dtype))
    return {
      kind: "literal",
      value_type: "number",
      value:
        value === null ||
        value === undefined ||
        (typeof value === "string" && !value.trim())
          ? ""
          : Number(value),
    };
  if (parameter.dtype === "bool")
    return {
      kind: "literal",
      value_type: "boolean",
      value: value === true || value === "True" || value === "true",
    };
  if (
    parameter.dtype !== "string" &&
    typeof value === "string" &&
    /^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)$/.test(value)
  )
    return { kind: "literal", value_type: "number", value: Number(value) };
  if (
    parameter.dtype !== "string" &&
    typeof value === "string" &&
    value.trim() &&
    !parameter.options.length
  )
    return { kind: "catalog_symbol", value };
  return {
    kind: "literal",
    value_type: typeof value === "number" ? "number" : "string",
    value: value ?? "",
  };
}
export function BindingInput({
  parameter,
  binding,
  ir,
  onChange,
}: {
  parameter: Parameter;
  binding: Binding;
  ir: IR;
  onChange: (binding: Binding) => void;
}) {
  const { options, dtype } = parameter;
  return (
    <div className="binding-input">
      {!options.length && !dtype.startsWith("file_") && (
        <select
          aria-label={parameter.id + " binding mode"}
          value={binding.kind}
          onChange={(e) =>
            onChange(
              e.target.value === "variable_ref"
                ? {
                    kind: "variable_ref",
                    variable_id: ir.variables[0]?.id ?? "",
                  }
                : e.target.value === "catalog_symbol"
                  ? { kind: "catalog_symbol", value: parameter.default }
                  : defaultBinding(parameter).kind === "literal"
                    ? defaultBinding(parameter)
                    : {
                        kind: "literal",
                        value_type:
                          dtype === "string"
                            ? "string"
                            : ["int", "short", "byte"].includes(dtype)
                              ? "integer"
                              : "number",
                        value: dtype === "string" ? "" : 0,
                      },
            )
          }
        >
          <option value="literal">Value</option>
          <option value="variable_ref">Variable reference</option>
          {defaultBinding(parameter).kind === "catalog_symbol" && (
            <option value="catalog_symbol">Catalog default</option>
          )}
        </select>
      )}
      {binding.kind === "variable_ref" ? (
        <select
          aria-label={parameter.id}
          value={binding.variable_id}
          onChange={(e) =>
            onChange({ ...binding, variable_id: e.target.value })
          }
        >
          <option value="">Choose variable</option>
          {ir.variables.map((v) => (
            <option key={v.id}>{v.id}</option>
          ))}
        </select>
      ) : dtype.startsWith("file_") ? (
        <select
          aria-label={parameter.id}
          value={binding.asset_id}
          onChange={(e) =>
            onChange({ kind: "asset_ref", asset_id: e.target.value })
          }
        >
          <option value="">Choose asset</option>
          {ir.assets
            .filter(
              (a) =>
                a.direction === (dtype === "file_open" ? "input" : "output"),
            )
            .map((a) => (
              <option key={a.id} value={a.id}>
                {a.id} · {a.path}
              </option>
            ))}
        </select>
      ) : options.length ? (
        <select
          aria-label={parameter.id}
          value={String(binding.value)}
          onChange={(e) =>
            onChange({ kind: "catalog_symbol", value: e.target.value })
          }
        >
          {options.map((o, index) => (
            <option key={o} value={o}>
              {parameter.option_labels[index] ?? o}
            </option>
          ))}
        </select>
      ) : binding.value_type === "boolean" ? (
        <input
          aria-label={parameter.id}
          type="checkbox"
          checked={Boolean(binding.value)}
          onChange={(e) => onChange({ ...binding, value: e.target.checked })}
        />
      ) : (
        <input
          aria-label={parameter.id}
          type={
            ["integer", "number"].includes(binding.value_type ?? "")
              ? "number"
              : "text"
          }
          step={binding.value_type === "integer" ? "1" : "any"}
          value={String(binding.value ?? "")}
          readOnly={binding.kind === "catalog_symbol"}
          onChange={(e) =>
            onChange({
              ...binding,
              value: ["integer", "number"].includes(binding.value_type ?? "")
                ? e.target.value === ""
                  ? ""
                  : Number(e.target.value)
                : e.target.value,
            })
          }
        />
      )}
      {binding.kind === "variable_ref" && (
        <small>
          Resolved value:{" "}
          {String(
            ir.variables.find((v) => v.id === binding.variable_id)?.value ??
              "Unresolved",
          )}
        </small>
      )}
      {binding.kind === "asset_ref" && (
        <small>
          File:{" "}
          {ir.assets.find((a) => a.id === binding.asset_id)?.path ??
            "Unresolved"}
        </small>
      )}
      {parameter.id === "offset" && (
        <small>0 starts at the first sample.</small>
      )}
      {parameter.id === "length" && (
        <small>0 reads to the end of the file.</small>
      )}
    </div>
  );
}
