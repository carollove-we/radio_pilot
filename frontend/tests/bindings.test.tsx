// @vitest-environment jsdom
import { useState } from "react";
import { fireEvent, render, screen, cleanup } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { BindingInput, defaultBinding } from "../src/Bindings";
import type { Binding, IR, Parameter } from "../src/types";

afterEach(cleanup);
const ir = {
  variables: [{ id: "gain", value_type: "number", value: 2 }],
  assets: [],
} as unknown as IR;
function Editor({
  initial,
  parameter,
}: {
  initial: Binding;
  parameter: Parameter;
}) {
  const [binding, setBinding] = useState(initial);
  return (
    <>
      <BindingInput
        parameter={parameter}
        binding={binding}
        ir={ir}
        onChange={setBinding}
      />
      <output data-testid="binding">{JSON.stringify(binding)}</output>
    </>
  );
}
const parameter: Parameter = {
  id: "const",
  label: "Constant",
  dtype: "${ type.const_type }",
  has_default: true,
  default: "1",
  options: [],
  option_labels: [],
};

it("switches a variable reference to a typed numeric value without Python expressions", () => {
  render(
    <Editor
      parameter={parameter}
      initial={{ kind: "variable_ref", variable_id: "gain" }}
    />,
  );
  fireEvent.change(screen.getByLabelText("const binding mode"), {
    target: { value: "literal" },
  });
  fireEvent.change(screen.getByLabelText("const"), {
    target: { value: "2.5" },
  });
  expect(JSON.parse(screen.getByTestId("binding").textContent!)).toEqual({
    kind: "literal",
    value_type: "number",
    value: 2.5,
  });
  fireEvent.change(screen.getByLabelText("const"), { target: { value: "" } });
  expect(JSON.parse(screen.getByTestId("binding").textContent!).value).toBe("");
  expect(
    defaultBinding({ ...parameter, dtype: "int", default: "" }).value,
  ).toBe("");
});

it("keeps a catalog expression read-only until a typed value is chosen", () => {
  render(
    <Editor
      parameter={{ ...parameter, default: "gr.sizeof_float" }}
      initial={{ kind: "catalog_symbol", value: "gr.sizeof_float" }}
    />,
  );
  expect((screen.getByLabelText("const") as HTMLInputElement).readOnly).toBe(
    true,
  );
  fireEvent.change(screen.getByLabelText("const binding mode"), {
    target: { value: "literal" },
  });
  expect((screen.getByLabelText("const") as HTMLInputElement).readOnly).toBe(
    false,
  );
  expect(JSON.parse(screen.getByTestId("binding").textContent!)).toEqual({
    kind: "literal",
    value_type: "number",
    value: 0,
  });
});
