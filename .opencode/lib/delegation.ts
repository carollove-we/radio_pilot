// OpenCode task.task_id resumes a session; GNU Radio tools use artifact task IDs.
export function claimedArtifactTask(
  tool: string,
  args: any,
): string | undefined {
  return tool === "task" ? undefined : args?.task_id;
}

export function interruptedDelegate(message: any): string | undefined {
  if (message?.info?.finish !== "length") return undefined;
  return JSON.stringify({
    agent_interruption: {
      reason: "model_output_limit",
      session_id: message.info.sessionID,
      report_persisted: false,
      instruction:
        "Inspect persisted stage status. Do not query an absent report or " +
        "repeat the same delegation. Stop and report the interrupted stage unless " +
        "new authoritative evidence supports a different recovery step.",
    },
  });
}
