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
      token_usage: message.info.tokens,
      instruction:
        "Inspect persisted stage status. Do not query an absent report or " +
        "repeat the same delegation with the same model budget. Stop and report " +
        "the interrupted stage; recovery requires an explicit budget/context " +
        "change or other new authoritative evidence.",
    },
  });
}

export function incompleteAnalystDiagnostic(
  message: {
    info: { finish?: string };
    parts: { type: string; text?: string; synthetic?: boolean }[];
  } | undefined,
): string | undefined {
  if (message?.info.finish !== "stop") return undefined;
  const lastText = message.parts
    .slice()
    .reverse()
    .find((part) => part.type === "text" && !part.synthetic && part.text?.trim());
  return lastText?.text?.trim().slice(0, 600);
}

export type Assignment = {
  artifact_task_id: string;
  stage: string;
  context_id: string;
  artifact_refs: Record<string, string>;
  goal: string;
};

export function requireAnalystStage(role: string, assignment: Assignment, tool: string) {
  if (role !== "simulation-analyst") return;
  const actions: Record<string, string> = {
    "gnu-radio-dsp-experiment_submit": "experiment_design",
    "gnu-radio-dsp-experiment_execute": "experiment_execution",
    "gnu-radio-dsp-experiment_generate": "experiment_execution",
    "gnu-radio-dsp-experiment_compile": "experiment_execution",
    "gnu-radio-dsp-experiment_run": "experiment_execution",
    "gnu-radio-dsp-experiment_finalize": "experiment_execution",
    "gnu-radio-dsp-experiment_report": "experiment_execution",
  };
  const stage = actions[tool];
  if (stage && stage !== assignment.stage)
    throw new Error(`${tool} requires a ${stage} assignment from Planner. Return the current result before starting another stage.`);
}

export function goalSentence(prompt: string): string {
  return (
    prompt.trim().split(/[\n。！？]|(?<=[.!?])\s/)[0] ||
    "Complete the assigned stage."
  ).slice(0, 240);
}

export function checkResume(
  prior: { role: string; assignment: Assignment },
  role: string,
  current: Assignment,
) {
  if (
    prior.role !== role ||
    prior.assignment.artifact_task_id !== current.artifact_task_id
  )
    throw new Error("Cannot resume a different role or artifact task");
  if (prior.assignment.stage === "diagnostic" && current.stage !== "diagnostic")
    throw new Error(
      "Formal work requires a new session after diagnostic delegation",
    );
  if (
    role === "dsp-reviewer" &&
    (prior.assignment.stage !== current.stage ||
      prior.assignment.context_id !== current.context_id)
  )
    throw new Error(
      "Independent Reviewer requires a new session for a different stage or evidence version",
    );
}
