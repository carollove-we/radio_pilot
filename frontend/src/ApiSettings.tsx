import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api } from "./api";

type Settings = {
  model: string;
  storage: string;
  providers: { id: string; name: string; configured: boolean }[];
};

export function ApiSettings() {
  const [open, setOpen] = useState(false),
    [provider, setProvider] = useState(""),
    [key, setKey] = useState(""),
    [saved, setSaved] = useState(false);
  const settings = useQuery({
    queryKey: ["api-settings"],
    queryFn: () => api<Settings>("/settings/api-key"),
    enabled: open,
  });
  const selected =
    provider ||
    settings.data?.model?.split("/")[0] ||
    settings.data?.providers[0]?.id ||
    "";
  const save = useMutation({
    mutationFn: () =>
      api("/settings/api-key", "PUT", { provider_id: selected, api_key: key }),
    onSuccess: () => {
      setKey("");
      setSaved(true);
      void settings.refetch();
    },
  });
  function close() {
    setOpen(false);
    setKey("");
    setSaved(false);
    save.reset();
  }
  return (
    <>
      <button className="api-settings-button" onClick={() => setOpen(true)}>
        API settings
      </button>
      {open && (
        <div className="modal-backdrop">
          <section
            className="modal"
            role="dialog"
            aria-modal="true"
            aria-label="API settings"
          >
            <button
              className="close"
              onClick={close}
              aria-label="Close API settings"
            >
              ×
            </button>
            <small className="eyebrow">AGENT CONNECTION</small>
            <h2>API settings</h2>
            <p>
              Current model: <code>{settings.data?.model || "Loading…"}</code>
            </p>
            <label>
              Provider
              <select
                aria-label="API provider"
                value={selected}
                onChange={(e) => {
                  setProvider(e.target.value);
                  setSaved(false);
                }}
              >
                {settings.data?.providers.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name} · {p.configured ? "Configured" : "Key required"}
                  </option>
                ))}
              </select>
            </label>
            <label>
              API key
              <input
                aria-label="API key"
                type="password"
                autoComplete="new-password"
                value={key}
                onChange={(e) => {
                  setKey(e.target.value);
                  setSaved(false);
                }}
                placeholder="Enter a new key to replace the saved credential"
              />
            </label>
            <p className="muted">
              Stored by OpenCode on this computer. Saved keys are never sent
              back to the browser. Changes apply to subsequent Agent tasks.
            </p>
            {(save.error || settings.error) && (
              <p role="alert" className="error">
                {(save.error || settings.error)?.message}
              </p>
            )}
            {saved && <p role="status">API key saved.</p>}
            <button
              className="primary"
              disabled={!selected || !key.trim() || save.isPending}
              onClick={() => save.mutate()}
            >
              {save.isPending ? "Saving…" : "Save API key"}
            </button>
          </section>
        </div>
      )}
    </>
  );
}
