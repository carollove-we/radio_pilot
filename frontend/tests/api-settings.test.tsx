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

it("loads only credential status and clears the password after saving", async () => {
  vi.mocked(api).mockImplementation(async (_path, method) =>
    method === "PUT"
      ? { saved: true }
      : {
          model: "custom/model",
          providers: [{ id: "custom", name: "Custom", configured: true }],
        },
  );
  render(
    <QueryClientProvider
      client={
        new QueryClient({ defaultOptions: { queries: { retry: false } } })
      }
    >
      <ApiSettings />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByText("API settings"));
  await screen.findByText("custom/model");
  const input = screen.getByLabelText("API key") as HTMLInputElement;
  expect(input.type).toBe("password");
  expect(input.value).toBe("");
  fireEvent.change(input, { target: { value: "new-test-key" } });
  fireEvent.click(screen.getByText("Save API key"));
  await screen.findByText("API key saved.");
  await waitFor(() => expect(input.value).toBe(""));
  expect(api).toHaveBeenCalledWith("/settings/api-key", "PUT", {
    provider_id: "custom",
    api_key: "new-test-key",
  });
});
