import { useEffect } from "react";
import { useQueryClient } from "@tanstack/react-query";
import type { ApiError, State } from "./types";
export class RequestError extends Error {
  constructor(
    public data: ApiError,
    public status: number,
  ) {
    super(data.message);
  }
}
export async function api<T>(
  path: string,
  method = "GET",
  body?: unknown,
): Promise<T> {
  const response = await fetch("/api" + path, {
    method,
    headers:
      body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok) throw new RequestError(data, response.status);
  return data;
}
export const taskPath = (id: string) => "/tasks/" + id;
export function useEvents(
  id: string,
  onEvent: (event: Record<string, unknown>) => void,
) {
  const client = useQueryClient();
  useEffect(() => {
    let socket: WebSocket | undefined,
      timer: number,
      closed = false;
    function connect() {
      socket = new WebSocket(
        `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/tasks/${id}/events`,
      );
      socket.onmessage = (e) => {
        const event = JSON.parse(e.data);
        onEvent(event);
        if (event.type === "design_activity") {
          for (const key of [
            "task",
            "messages",
            "agents",
            "artifacts",
            "agent-events",
          ])
            void client.invalidateQueries({ queryKey: [key, id] });
          if (["agent_question", "runtime_status"].includes(event.source_type))
            void client.invalidateQueries({ queryKey: ["questions", id] });
          return;
        }
        if (event.type === "runtime_status") {
          for (const key of ["task", "messages", "questions"])
            void client.invalidateQueries({ queryKey: [key, id] });
        }
        if (event.type === "state_updated")
          client.setQueryData(["task", id], event.state as State);
        if (
          [
            "connected",
            "agent_activity",
            "agent_progress",
            "agent_started",
            "agent_stopped",
            "state_updated",
          ].includes(event.type)
        )
          void client.invalidateQueries({ queryKey: ["agents", id] });
        if (event.type === "agent_activity") {
          void client.invalidateQueries({
            queryKey: ["agent-events", id, event.session_id],
          });
          if (event.delegation)
            void client.invalidateQueries({ queryKey: ["messages", id] });
        }
        if (["connected", "agent_stopped"].includes(event.type))
          void client.invalidateQueries({ queryKey: ["agent-events", id] });
        if (
          ["connected", "state_updated", "project_updated"].includes(event.type)
        )
          void client.invalidateQueries({ queryKey: ["projects"] });
        if (
          [
            "connected",
            "project_updated",
            "ir_updated",
            "task_spec_updated",
            "agent_started",
            "agent_stopping",
            "agent_stopped",
            "simulation_result",
            "delivery_ready",
            "execution_started",
            "execution_result",
            "hardware_preflight",
            "hardware_approval",
            "hardware_started",
            "hardware_result",
            "blocked",
          ].includes(event.type)
        )
          void client.invalidateQueries({ queryKey: ["task", id] });
        if (
          [
            "agent_message",
            "agent_progress",
            "agent_stopped",
            "review_completed",
            "state_updated",
            "blocked",
            "agent_question",
          ].includes(event.type)
        ) {
          void client.invalidateQueries({ queryKey: ["messages", id] });
          void client.invalidateQueries({ queryKey: ["questions", id] });
        }
        if (
          [
            "state_updated",
            "delivery_ready",
            "simulation_result",
            "execution_result",
            "hardware_preflight",
            "hardware_result",
          ].includes(event.type)
        )
          void client.invalidateQueries({ queryKey: ["artifacts", id] });
      };
      socket.onclose = () => {
        if (!closed) timer = window.setTimeout(connect, 2000);
      };
    }
    connect();
    return () => {
      closed = true;
      clearTimeout(timer);
      socket?.close();
    };
  }, [id, client, onEvent]);
}
