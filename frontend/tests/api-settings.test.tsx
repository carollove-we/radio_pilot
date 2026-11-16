// @vitest-environment jsdom
import {
  fireEvent,
  render,
  screen,
  waitFor,
  cleanup,
} from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import { ApiSettings } from "../src/ApiSettings";
import { api } from "../src/api";
vi.mock("../src/api", () => ({ api: vi.fn() }));
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});
const configured = {
  model: "custom/old-model",
  storage: "OpenCode local credential store",
  providers: [
    {
      id: "custom",
      name: "Custom",
      base_url: "https://old.example/v1",
      models: ["old-model"],
      configured: true,
    },
  ],
};
function show() {
  render(
    <QueryClientProvider
      client={
        new QueryClient({ defaultOptions: { queries: { retry: false } } })
      }
    >
      <ApiSettings />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "API settings" }));
}
async function ready() {
  await waitFor(() =>
    expect(
      (
        screen
          .getByLabelText("Base URL")
          .closest("fieldset") as HTMLFieldSetElement
      ).disabled,
    ).toBe(false),
  );
}
it.each(["Close", "Escape"])("dismisses unsaved changes through %s and returns focus", async (method) => {
  vi.mocked(api).mockResolvedValue(configured);
  show();
  await ready();
  const opener = screen.getByRole("button", { name: "API settings" });
  const dialog = screen.getByRole("dialog", { name: "API settings" });
  expect(document.activeElement).toBe(
    screen.getByRole("button", { name: "Close API settings" }),
  );
  fireEvent.change(screen.getByLabelText("Base URL"), {
    target: { value: "https://draft.example/v1" },
  });
  fireEvent.change(screen.getByLabelText("API key"), {
    target: { value: "unsaved-key" },
  });
  if (method === "Escape") fireEvent.keyDown(dialog, { key: "Escape" });
  else fireEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement).toBe(opener);
  expect(vi.mocked(api).mock.calls.every(([, verb]) => verb === undefined)).toBe(true);

  fireEvent.click(opener);
  await ready();
  expect(screen.getByLabelText<HTMLInputElement>("Base URL").value).toBe(
    configured.providers[0].base_url,
  );
  expect(screen.getByLabelText<HTMLInputElement>("API key").value).toBe("");
});

it("keeps the dialog open while the connection is being saved", async () => {
  let finishSave!: (result: unknown) => void;
  vi.mocked(api).mockImplementation(async (_path, method) => {
    if (method !== "PUT") return configured;
    return new Promise((resolve) => { finishSave = resolve; });
  });
  show();
  await ready();
  const dialog = screen.getByRole("dialog", { name: "API settings" });
  fireEvent.click(screen.getByRole("button", { name: "Save connection" }));
  await screen.findByRole("button", { name: "Saving…" });
  expect(
    screen.getByRole<HTMLButtonElement>("button", { name: "Close" }).disabled,
  ).toBe(true);
  fireEvent.keyDown(dialog, { key: "Escape" });
  expect(screen.getByRole("dialog")).toBe(dialog);
  finishSave({ saved: true });
  await screen.findByText(/Connection saved/);
});

it("loads editable URL and model, saves them and clears the password", async () => {
  vi.mocked(api).mockImplementation(async (_path, method) =>
    method === "PUT" ? { saved: true } : configured,
  );
  show();
  await ready();
  const input = screen.getByLabelText("API key") as HTMLInputElement;
  expect(input.type).toBe("password");
  expect(input.value).toBe("");
  expect((screen.getByLabelText("Base URL") as HTMLInputElement).value).toBe(
    "https://old.example/v1",
  );
  fireEvent.change(screen.getByLabelText("Base URL"), {
    target: { value: "https://relay.example/v1" },
  });
  fireEvent.change(screen.getByLabelText("Model ID"), {
    target: { value: "another-model" },
  });
  fireEvent.change(input, { target: { value: "new-test-key" } });
  fireEvent.click(screen.getByText("Save connection"));
  await screen.findByText(/Connection saved/);
  await waitFor(() => expect(input.value).toBe(""));
  expect(api).toHaveBeenCalledWith("/settings/connection", "PUT", {
    provider_id: "custom",
    provider_name: "Custom",
    base_url: "https://relay.example/v1",
    model_id: "another-model",
    api_key: "new-test-key",
  });
});
it("allows a new custom provider without a pre-existing configuration", async () => {
  vi.mocked(api).mockImplementation(async (_path, method) =>
    method === "PUT"
      ? { saved: true }
      : { model: null, providers: [], storage: "local" },
  );
  show();
  await ready();
  expect(screen.getByText("Not configured")).toBeTruthy();
  fireEvent.change(screen.getByLabelText("API provider"), {
    target: { value: "my-relay" },
  });
  fireEvent.change(screen.getByLabelText("Provider name"), {
    target: { value: "My relay" },
  });
  fireEvent.change(screen.getByLabelText("Base URL"), {
    target: { value: "http://localhost:1234/v1" },
  });
  fireEvent.change(screen.getByLabelText("Model ID"), {
    target: { value: "vendor/model" },
  });
  fireEvent.click(screen.getByText("Save connection"));
  await screen.findByText(/Connection saved/);
  expect(api).toHaveBeenCalledWith("/settings/connection", "PUT", {
    provider_id: "my-relay",
    provider_name: "My relay",
    base_url: "http://localhost:1234/v1",
    model_id: "vendor/model",
    api_key: null,
  });
});
it("clears the saved connection and returns to an empty form", async () => {
  let data = configured as
    typeof configured | { model: null; providers: []; storage: string };
  vi.mocked(api).mockImplementation(async (_path, method) => {
    if (method === "DELETE") {
      data = { model: null, providers: [], storage: "local" };
      return { cleared: true };
    }
    return data;
  });
  show();
  await ready();
  fireEvent.change(screen.getByLabelText("API key"), {
    target: { value: "unsaved-key" },
  });
  fireEvent.click(screen.getByText("Clear connection configuration"));
  await screen.findByText(/Connection configuration cleared/);
  expect(screen.getByText("Not configured")).toBeTruthy();
  expect((screen.getByLabelText("API key") as HTMLInputElement).value).toBe("");
  expect((screen.getByLabelText("Base URL") as HTMLInputElement).value).toBe(
    "",
  );
  expect((screen.getByLabelText("Model ID") as HTMLInputElement).value).toBe(
    "",
  );
  expect(api).toHaveBeenCalledWith("/settings/connection", "DELETE");
});
it("shows a busy-runtime error and keeps the saved connection available", async () => {
  vi.mocked(api).mockImplementation(async (_path, method) => {
    if (method === "DELETE")
      throw new Error(
        "Stop active Agent tasks before changing the API connection",
      );
    return configured;
  });
  show();
  await ready();
  fireEvent.click(screen.getByText("Clear connection configuration"));
  expect((await screen.findByRole("alert")).textContent).toContain(
    "Stop active Agent tasks",
  );
  expect((screen.getByLabelText("Base URL") as HTMLInputElement).value).toBe(
    "https://old.example/v1",
  );
});
