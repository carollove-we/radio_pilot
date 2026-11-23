// @vitest-environment jsdom
import { useState } from "react";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { Composer } from "../src/Composer";

afterEach(cleanup);

it("grows with text, sends with Enter and preserves Shift+Enter and IME composition", () => {
  const submit = vi.fn();
  function Input() {
    const [value, setValue] = useState("");
    return (
      <Composer
        value={value}
        onChange={setValue}
        onSubmit={submit}
        label="Message"
      />
    );
  }
  const scrollHeight = vi
    .spyOn(Element.prototype, "scrollHeight", "get")
    .mockReturnValue(180);
  try {
    render(<Input />);
    const input = screen.getByLabelText("Message") as HTMLTextAreaElement;
    expect(
      (screen.getByRole("button", { name: "Send" }) as HTMLButtonElement)
        .disabled,
    ).toBe(true);
    fireEvent.change(input, {
      target: { value: "long question ".repeat(100) },
    });
    expect(
      input.closest("form")?.style.getPropertyValue("--composer-width"),
    ).toBe("860px");
    expect(input.style.height).toBe("180px");
    fireEvent.keyDown(input, { key: "Enter", shiftKey: true });
    fireEvent.keyDown(input, { key: "Enter", isComposing: true });
    expect(submit).not.toHaveBeenCalled();
    fireEvent.keyDown(input, { key: "Enter" });
    expect(submit).toHaveBeenCalledTimes(1);
  } finally {
    scrollHeight.mockRestore();
  }
});
