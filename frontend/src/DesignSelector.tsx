import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api, taskPath } from "./api";
import type { State } from "./types";

export function DesignSelector({
  id,
  state,
  onError,
}: {
  id: string;
  state: State;
  onError: (error: Error) => void;
}) {
  const client = useQueryClient();
  const catalog = state.designs;
  const select = useMutation({
    mutationFn: (design_id: string) =>
      api(taskPath(id) + "/designs/select", "POST", {
        design_id,
        expected_active_design_id: catalog?.active_design_id,
      }),
    onSuccess: (_, design_id) => {
      void client.invalidateQueries({ queryKey: ["task", design_id] });
      location.hash = design_id;
    },
    onError,
  });
  if (!catalog?.designs.length) return null;
  return (
    <label className="design-selector">
      Design
      <select
        aria-label="Current design"
        value={catalog.designs.some((d) => d.design_id === id) ? id : ""}
        disabled={state.agent_running || select.isPending}
        onChange={(e) => select.mutate(e.target.value)}
      >
        <option disabled value="">
          Select a design
        </option>
        {catalog.designs.map((d) => (
          <option value={d.design_id} key={d.design_id}>
            {d.title}
          </option>
        ))}
      </select>
    </label>
  );
}
