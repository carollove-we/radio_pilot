import { createHash } from "node:crypto";
import path from "node:path";
import type { Plugin } from "@opencode-ai/plugin";
import {
  taskIDForSession,
  stateForSession,
  type TaskState,
} from "../lib/task-state";
import { claimedArtifactTask, interruptedDelegate } from "../lib/delegation";

const guardedTools = new Set([
  "gnu-radio-flowgraph-ir_emit",
  "gnu-radio-dsp-review_context",
  "gnu-radio-dsp-review_status",
  "gnu-radio-dsp-review_get",
  "gnu-radio-dsp-review_resolve",
  "gnu-radio-dsp-review_submit",
]);

export const TrustedTaskSpec: Plugin = async ({ client, worktree }) => {
  async function plannerStage(
    state: TaskState,
    tool?: string,
    subagent?: string,
  ) {
    const args = [
      path.join(worktree, ".venv/bin/python"),
      "-m",
      "gnu_radio_review.planner_stage",
      "--state-dir",
      state.stateDir,
    ];
    if (tool) args.push("--tool", tool);
    if (subagent) args.push("--subagent", subagent);
    const child = Bun.spawn(args, {
      cwd: worktree,
      env: { ...process.env, PYTHONPATH: path.join(worktree, "src") },
      stdout: "pipe",
      stderr: "pipe",
    });
    const [stdout, stderr, exitCode] = await Promise.all([
      new Response(child.stdout).text(),
      new Response(child.stderr).text(),
      child.exited,
    ]);
    if (exitCode !== 0) {
      throw new Error(
        stderr.trim() || `Planner stage check exited with ${exitCode}`,
      );
    }
    return JSON.parse(stdout) as { instruction: string };
  }

  function semanticPart(part: any): unknown {
    if (Array.isArray(part)) return part.map(semanticPart);
    if (part && typeof part === "object") {
      return Object.fromEntries(
        Object.keys(part)
          .filter(
            (key) =>
              !["id", "sessionID", "messageID", "time", "metadata"].includes(
                key,
              ),
          )
          .sort()
          .map((key) => [key, semanticPart(part[key])]),
      );
    }
    return part;
  }

  function descriptorHash(part: any): string {
    return createHash("sha256")
      .update(JSON.stringify(semanticPart(part)))
      .digest("hex");
  }

  async function rootSession(sessionID: string) {
    let currentID = sessionID;
    for (let depth = 0; depth < 16; depth += 1) {
      const response = await client.session.get({ path: { id: currentID } });
      if (response.error || !response.data) {
        throw new Error(`cannot verify OpenCode session ${currentID}`);
      }
      const session = response.data;
      if (!session.parentID) {
        if (path.resolve(session.directory) !== path.resolve(worktree)) {
          throw new Error("OpenCode root session is not in this worktree");
        }
        return session;
      }
      currentID = session.parentID;
    }
    throw new Error("OpenCode session parent chain is too deep");
  }

  function userMessage(item: { info: any; parts: any[] }) {
    if (item.info.role !== "user") return null;
    const text: string[] = [];
    const attachments: Array<Record<string, string>> = [];
    for (const part of item.parts) {
      if (part.type === "text") {
        if (!part.synthetic && !part.ignored && part.text.trim())
          text.push(part.text);
      } else if (part.type === "file") {
        attachments.push({
          kind: "file",
          filename: part.filename ?? "",
          mime: part.mime,
          descriptor_sha256: descriptorHash({
            type: "file",
            filename: part.filename ?? "",
            mime: part.mime,
            url: part.url,
          }),
        });
      } else if (part.type !== "compaction") {
        // Non-text user parts remain visible to Reviewer as opaque attachments;
        // silently dropping a modality would change the task being reviewed.
        attachments.push({
          kind: part.type,
          descriptor_sha256: descriptorHash(part),
        });
      }
    }
    if (!text.length && !attachments.length) return null;
    return {
      message_id: item.info.id,
      text: text.join("\n"),
      attachments,
    };
  }

  function questionClarifications(item: { info: any; parts: any[] }) {
    if (item.info.role !== "assistant") return [];
    const clarifications: Array<{
      message_id: string;
      call_id: string;
      questions: any[];
      answers: string[][];
    }> = [];
    for (const part of item.parts) {
      if (
        part.type !== "tool" ||
        part.tool !== "question" ||
        part.state?.status !== "completed"
      )
        continue;
      const questions = part.state.input?.questions;
      const answers = part.state.metadata?.answers;
      if (
        !item.info.id ||
        !part.callID ||
        !Array.isArray(questions) ||
        !questions.length ||
        !Array.isArray(answers) ||
        answers.length !== questions.length ||
        questions.some(
          (question) =>
            !question ||
            typeof question.question !== "string" ||
            !question.question.trim(),
        ) ||
        answers.some(
          (answer) =>
            !Array.isArray(answer) ||
            answer.some((value) => typeof value !== "string"),
        )
      ) {
        throw new Error(
          "completed OpenCode question has malformed prompts or answers",
        );
      }
      clarifications.push({
        message_id: item.info.id,
        call_id: part.callID,
        questions,
        answers,
      });
    }
    return clarifications;
  }

  async function capture(
    sessionID: string,
    current?: { info: any; parts: any[] },
    claimedTaskID?: string,
  ) {
    const root = await rootSession(sessionID);
    const taskID = taskIDForSession(root.id);
    if (claimedTaskID && claimedTaskID !== taskID) {
      throw new Error("tool task_id is not the verified root session's task");
    }
    const response = await client.session.messages({
      path: { id: root.id },
      query: { limit: 10000 },
    });
    if (response.error || !response.data) {
      throw new Error("cannot read root OpenCode session messages");
    }
    const records = [...response.data];
    if (current?.info.id) {
      const position = records.findIndex(
        (item) => item.info.id === current.info.id,
      );
      if (position >= 0) records[position] = current;
      else records.push(current);
    }
    const messages: Array<NonNullable<ReturnType<typeof userMessage>>> = [];
    const clarifications: ReturnType<typeof questionClarifications> = [];
    const event_order: Array<
      | { kind: "user_message"; message_id: string }
      | { kind: "question_answer"; message_id: string; call_id: string }
    > = [];
    for (const item of records) {
      const message = userMessage(item);
      if (message) {
        messages.push(message);
        event_order.push({
          kind: "user_message",
          message_id: message.message_id,
        });
      }
      for (const clarification of questionClarifications(item)) {
        clarifications.push(clarification);
        event_order.push({
          kind: "question_answer",
          message_id: clarification.message_id,
          call_id: clarification.call_id,
        });
      }
    }
    if (!messages.length)
      throw new Error("no user-authored Planner request is available");

    const state = stateForSession(worktree, root.id);
    const child = Bun.spawn(
      [
        path.join(worktree, ".venv/bin/python"),
        "-m",
        "gnu_radio_review.task_spec",
        "--state-dir",
        state.stateDir,
        "--source-session-id",
        root.id,
      ],
      {
        cwd: worktree,
        env: { ...process.env, PYTHONPATH: path.join(worktree, "src") },
        stdin: "pipe",
        stdout: "pipe",
        stderr: "pipe",
      },
    );
    child.stdin.write(
      JSON.stringify({ messages, clarifications, event_order }),
    );
    child.stdin.end();
    const [, stderr, exitCode] = await Promise.all([
      new Response(child.stdout).text(),
      new Response(child.stderr).text(),
      child.exited,
    ]);
    if (exitCode !== 0) {
      throw new Error(
        stderr.trim() || `trusted TaskSpec capture exited with ${exitCode}`,
      );
    }
    return state;
  }

  return {
    "experimental.chat.system.transform": async (input, output) => {
      if (!input.sessionID) return;
      const root = await rootSession(input.sessionID);
      const state = stateForSession(worktree, root.id);
      if (
        !(await Bun.file(path.join(state.stateDir, "task-spec.json")).exists())
      )
        return;
      const stage = await plannerStage(state);
      output.system.push(
        `GNU Radio host-observed workflow stage: ${stage.instruction}`,
      );
    },
    "chat.message": async (input, output) => {
      const root = await rootSession(input.sessionID);
      if (root.id !== input.sessionID) return;
      await capture(input.sessionID, {
        info: { ...output.message, id: output.message.id || input.messageID },
        parts: output.parts,
      });
    },
    "tool.execute.before": async (input, output) => {
      const subagent =
        input.tool === "task" ? output.args?.subagent_type : undefined;
      const delegation = ["dsp-reviewer", "simulation-analyst"].includes(
        subagent,
      );
      if (
        !guardedTools.has(input.tool) &&
        !input.tool.startsWith("gnu-radio-dsp-experiment_") &&
        !input.tool.startsWith("gnu-radio-compile_") &&
        !input.tool.startsWith("gnu-radio-simulation_") &&
        !input.tool.startsWith("gnu-radio-grc_") &&
        !delegation
      )
        return;
      if (delegation && output.args?.task_id) {
        const [sourceRoot, resumedRoot] = await Promise.all([
          rootSession(input.sessionID),
          rootSession(output.args.task_id),
        ]);
        if (sourceRoot.id !== resumedRoot.id) {
          throw new Error(
            "cannot resume a subagent from another GNU Radio task",
          );
        }
      }
      const state = await capture(
        input.sessionID,
        undefined,
        claimedArtifactTask(input.tool, output.args),
      );
      await plannerStage(state, input.tool, subagent);
    },
    "tool.execute.after": async (input, output) => {
      if (input.tool !== "task" || !output.metadata?.sessionId) return;
      const response = await client.session.messages({
        path: { id: output.metadata.sessionId },
        query: { limit: 5 },
      });
      if (response.error || !response.data) return;
      const last = response.data
        .filter((item) => item.info.role === "assistant")
        .at(-1);
      const interruption = interruptedDelegate(last);
      if (interruption) output.output += `\n${interruption}`;
    },
  };
};
