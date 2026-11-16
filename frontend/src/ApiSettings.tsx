import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./api";

type Provider = {
  id: string;
  name: string;
  configured: boolean;
  base_url: string;
  models: string[];
};
type Settings = {
  model: string | null;
  storage: string;
  providers: Provider[];
};
type Connection = {
  provider_id: string;
  provider_name: string;
  base_url: string;
  model_id: string;
  api_key: string;
};
const emptyConnection = (): Connection => ({
  provider_id: "custom-api",
  provider_name: "Custom API",
  base_url: "",
  model_id: "",
  api_key: "",
});
function connectionFor(settings: Settings, provider?: Provider): Connection {
  if (!provider) return emptyConnection();
  const prefix = provider.id + "/";
  return {
    provider_id: provider.id,
    provider_name: provider.name,
    base_url: provider.base_url || "",
    model_id: settings.model?.startsWith(prefix)
      ? settings.model.slice(prefix.length)
      : provider.models?.[0] || "",
    api_key: "",
  };
}

export function ApiSettings() {
  const client = useQueryClient();
  const opener = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const [initialized, setInitialized] = useState(false);
  const [form, setForm] = useState<Connection>(emptyConnection);
  const [notice, setNotice] = useState("");
  const settings = useQuery({
    queryKey: ["api-settings"],
    queryFn: () => api<Settings>("/settings/connection"),
    enabled: open,
  });
  useEffect(() => {
    if (!open || initialized || settings.isFetching || !settings.data) return;
    const data = settings.data;
    const active = data.providers.find((provider) =>
      data.model?.startsWith(provider.id + "/"),
    );
    setForm(connectionFor(data, active || data.providers[0]));
    setInitialized(true);
  }, [open, initialized, settings.data, settings.isFetching]);
  const save = useMutation({
    mutationFn: () =>
      api("/settings/connection", "PUT", {
        ...form,
        api_key: form.api_key.trim() || null,
      }),
    onSuccess: () => {
      setForm((current) => ({ ...current, api_key: "" }));
      setNotice(
        "Connection saved. The selected model applies to subsequent Agent turns.",
      );
      void settings.refetch();
    },
  });
  const clear = useMutation({
    mutationFn: () => api("/settings/connection", "DELETE"),
    onSuccess: () => {
      client.setQueryData<Settings>(["api-settings"], {
        model: null,
        providers: [],
        storage: "OpenCode local credential store",
      });
      setForm(emptyConnection());
      setNotice(
        "Connection configuration cleared. Enter a Base URL, model and API key to configure a new connection.",
      );
      void settings.refetch();
    },
  });
  const pending = save.isPending || clear.isPending;
  const existing = settings.data?.providers.find(
    (provider) => provider.id === form.provider_id,
  );
  function update(field: keyof Connection, value: string) {
    setForm((current) => ({ ...current, [field]: value }));
    setNotice("");
    save.reset();
    clear.reset();
  }
  function close() {
    setOpen(false);
    setInitialized(false);
    setForm(emptyConnection());
    setNotice("");
    save.reset();
    clear.reset();
    opener.current?.focus({ preventScroll: true });
  }
  return (
    <>
      <button
        ref={opener}
        type="button"
        className="api-settings-button"
        aria-haspopup="dialog"
        onClick={() => setOpen(true)}
      >
        API settings
      </button>
      {open && createPortal(
        <div className="modal-backdrop">
          <section
            className="modal api-settings-modal"
            role="dialog"
            aria-modal="true"
            aria-label="API settings"
            onKeyDown={(event) => {
              if (event.key !== "Escape") return;
              event.preventDefault();
              event.stopPropagation();
              if (!pending) close();
            }}
          >
            <button
              type="button"
              className="close"
              onClick={close}
              aria-label="Close API settings"
              disabled={pending}
              autoFocus
            >
              ×
            </button>
            <small className="eyebrow">AGENT CONNECTION</small>
            <h2>API settings</h2>
            <p>
              Current model:{" "}
              <code>
                {settings.isPending
                  ? "Loading…"
                  : settings.data?.model || "Not configured"}
              </code>
            </p>
            <p className="muted">
              Configure an OpenAI-compatible Chat Completions service. Local
              services without authentication can leave the key empty.
            </p>
            <form
              onSubmit={(event) => {
                event.preventDefault();
                save.mutate();
              }}
            >
              <fieldset
                disabled={pending || !initialized}
                className="api-connection-fields"
              >
                <label>
                  Saved provider
                  <select
                    aria-label="Saved API provider"
                    value={existing?.id || "__new__"}
                    onChange={(event) => {
                      setForm(
                        connectionFor(
                          settings.data!,
                          settings.data?.providers.find(
                            (provider) => provider.id === event.target.value,
                          ),
                        ),
                      );
                      setNotice("");
                      save.reset();
                      clear.reset();
                    }}
                  >
                    {settings.data?.providers.map((provider) => (
                      <option key={provider.id} value={provider.id}>
                        {provider.name}
                      </option>
                    ))}
                    <option value="__new__">New custom provider</option>
                  </select>
                </label>
                <label>
                  Provider ID
                  <input
                    aria-label="API provider"
                    value={form.provider_id}
                    onChange={(event) =>
                      update("provider_id", event.target.value)
                    }
                    required
                    placeholder="custom-api"
                  />
                </label>
                <label>
                  Provider name
                  <input
                    aria-label="Provider name"
                    value={form.provider_name}
                    onChange={(event) =>
                      update("provider_name", event.target.value)
                    }
                    placeholder="My API service"
                  />
                </label>
                <label>
                  Base URL
                  <input
                    aria-label="Base URL"
                    type="url"
                    value={form.base_url}
                    onChange={(event) => update("base_url", event.target.value)}
                    required
                    placeholder="https://service.example/v1"
                  />
                </label>
                <label>
                  Model ID
                  <input
                    aria-label="Model ID"
                    value={form.model_id}
                    onChange={(event) => update("model_id", event.target.value)}
                    required
                    list="api-model-ids"
                    placeholder="Model ID accepted by your service"
                  />
                </label>
                <datalist id="api-model-ids">
                  {existing?.models.map((model) => (
                    <option key={model} value={model} />
                  ))}
                </datalist>
                <label>
                  API key
                  <input
                    aria-label="API key"
                    type="password"
                    autoComplete="new-password"
                    value={form.api_key}
                    onChange={(event) => update("api_key", event.target.value)}
                    placeholder={
                      existing
                        ? "Leave empty to keep the saved key"
                        : "Enter your API key"
                    }
                  />
                </label>
              </fieldset>
              <p className="muted">
                Keys are stored by OpenCode on this computer and never returned
                to the browser. Stop active Agent tasks before changing or
                clearing the connection.
              </p>
              {(save.error || clear.error || settings.error) && (
                <p role="alert" className="error">
                  {(save.error || clear.error || settings.error)?.message}
                </p>
              )}
              {notice && <p role="status">{notice}</p>}
              <div className="api-settings-actions">
                <button
                  className="primary"
                  disabled={
                    pending ||
                    !initialized ||
                    !form.provider_id.trim() ||
                    !form.base_url.trim() ||
                    !form.model_id.trim()
                  }
                >
                  {save.isPending ? "Saving…" : "Save connection"}
                </button>
                <button
                  type="button"
                  disabled={
                    pending ||
                    !initialized ||
                    (!settings.data?.model && !settings.data?.providers.length)
                  }
                  onClick={() => clear.mutate()}
                >
                  {clear.isPending
                    ? "Clearing…"
                    : "Clear connection configuration"}
                </button>
                <button type="button" disabled={pending} onClick={close}>
                  Close
                </button>
              </div>
            </form>
          </section>
        </div>,
        document.body,
      )}
    </>
  );
}
