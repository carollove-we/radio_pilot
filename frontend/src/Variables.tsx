import { useState } from "react";
import type { IR, Operation } from "./types";
export function Variables({
  ir,
  mutate,
}: {
  ir: IR;
  mutate: (ops: Operation[]) => void;
}) {
  const [id, setId] = useState(""),
    [type, setType] = useState("number"),
    [value, setValue] = useState("");
  return (
    <details className="variables">
      <summary>Variables · {ir.variables.length}</summary>
      {ir.variables.map((v) => (
        <div key={v.id}>
          <code>
            {v.id} = {String(v.value)}
          </code>
          <button
            onClick={() => {
              setId(v.id);
              setType(v.value_type);
              setValue(String(v.value));
            }}
          >
            Edit
          </button>
          <button
            onClick={() =>
              mutate([{ op: "remove_variable", variable_id: v.id }])
            }
          >
            Remove
          </button>
        </div>
      ))}
      <form
        onSubmit={(e) => {
          e.preventDefault();
          mutate([
            {
              op: "set_variable",
              variable_id: id,
              value_type: type,
              value:
                type === "null"
                  ? null
                  : type === "boolean"
                    ? value === "true"
                    : ["integer", "number"].includes(type)
                      ? Number(value)
                      : value,
            },
          ]);
        }}
      >
        <input
          aria-label="Variable ID"
          placeholder="Variable ID"
          value={id}
          onChange={(e) => setId(e.target.value)}
        />
        <select value={type} onChange={(e) => setType(e.target.value)}>
          {["number", "integer", "string", "boolean", "null"].map((t) => (
            <option key={t}>{t}</option>
          ))}
        </select>
        {type === "boolean" ? (
          <select value={value} onChange={(e) => setValue(e.target.value)}>
            <option>false</option>
            <option>true</option>
          </select>
        ) : (
          <input
            aria-label="Variable value"
            value={value}
            onChange={(e) => setValue(e.target.value)}
          />
        )}
        <button disabled={!id}>Save variable</button>
      </form>
    </details>
  );
}
