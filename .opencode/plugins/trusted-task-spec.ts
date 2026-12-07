import { createHash } from "node:crypto";
import path from "node:path";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import type { Plugin } from "@opencode-ai/plugin";
import {
  taskIDForSession,
  stateForSession,
  bindSessionState,
  type TaskState,
  activeState,
  stateForTaskID,
} from "../lib/task-state";
import {
  claimedArtifactTask,
  checkResume,
  goalSentence,
  incompleteAnalystDiagnostic,
  interruptedDelegate,
  requireAnalystStage,
  type Assignment,
} from "../lib/delegation";
import { publishContract, jsonTool } from "../lib/json-schema";
import { readContext } from "../lib/context-reader";
import { failureAttempt } from "../lib/failure-progress";
import { applyOutputBudget } from "../lib/output-budget";
import { collectUsage, declaredLimit, usageHeader } from "../lib/llm-usage";

const guardedTools = new Set([
  "gnu-radio-flowgraph-ir_emit",
  "gnu-radio-context_read",
  "gnu-radio-runner_run",
  "gnu-radio-runner_stop",
  "gnu-radio-dsp-review_compare_environment",
  "gnu-radio-dsp-review_submit",
]);

export const TrustedTaskSpec: Plugin = async ({ client, worktree }) => {
  // Tool traffic does not change user requirements. Refresh only on user
  // messages / completed clarification answers, plus the first use after restart.
  const captured = new Map<string, TaskState>();
  const roots = new Map<string, any>();
  const llmUsage = collectUsage(worktree);
  const observedProviders = new Set<string>();
  const callHeaders = new WeakMap<object, Map<string, string>>();
  const plannerPhases = new Map<string, { taskID: string; phase?: string }>();
  const usageAssignments = new Map<string, { state: TaskState; assignment: Assignment }>();
  const pending = new Map<
    string,
    {
      state: TaskState;
      parentSession: string;
      role: string;
      assignment: Assignment;
      before: any;
      attempt: ReturnType<typeof failureAttempt>;
    }
  >();
  const analysts = new Map<string, string>();
  const diagnosticSessions = new Set<string>();

  const bindingPath = (state: TaskState, session: string) =>
    path.join(
      state.stateDir,
      "review-evidence",
      "delegations",
      createHash("sha256").update(session).digest("hex") + ".json",
    );
  const conversationBindings = (root: string, session: string) =>
    path.join(
      worktree,
      ".cache/gnu-radio-agent/runs",
      taskIDForSession(root),
      "design-bindings",
      session + ".json",
    );
  async function binding(state: TaskState, session: string) {
    try {
      return JSON.parse(await readFile(bindingPath(state, session), "utf8"));
    } catch {
      throw new Error(
        "Cannot verify this child session's role and task binding",
      );
    }
  }
  async function plannerStage(
    state: TaskState,
    tool?: string,
    subagent?: string,
    extra: string[] = [],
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
    args.push(...extra);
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
    return JSON.parse(stdout) as {
      instruction: string;
      phase?: string;
      handoff?: Assignment;
      assignment?: { role: string; reader_scope: string; submit_tool: string };
    };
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
    if (roots.has(sessionID)) return roots.get(sessionID);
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
        roots.set(sessionID, session);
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
    const state = activeState(worktree, root.id);
    if (sessionID !== root.id) {
      try {
        const pinned = JSON.parse(
          await readFile(conversationBindings(root.id, sessionID), "utf8"),
        );
        if (pinned.taskID !== state.taskID)
          throw new Error("This assignment belongs to a historical design outside the current workflow");
      } catch (error) {
        if ((error as any).code !== "ENOENT") throw error;
      }
    }
    if (claimedTaskID && claimedTaskID !== state.taskID) {
      throw new Error(
        `tool task_id is not the verified root session's task (active task_id=${state.taskID})`,
      );
    }
    if (!current && captured.has(root.id)) {
      bindSessionState(sessionID, state);
      return state;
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

    const conversation = stateForTaskID(worktree, taskIDForSession(root.id));
    const child = Bun.spawn(
      [
        path.join(worktree, ".venv/bin/python"),
        "-m",
        "gnu_radio_review.task_spec",
        "--state-dir",
        conversation.stateDir,
        "--source-session-id",
        root.id,
        "--capture-only",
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
    captured.set(root.id, state);
    bindSessionState(sessionID, state);
    return state;
  }

  async function callAttribution(sessionID: string, role: string) {
    const root = await rootSession(sessionID);
    const conversation = stateForTaskID(worktree, taskIDForSession(root.id));
    const isRoot = sessionID === root.id;
    let state = conversation;
    let phase = "unknown";
    if (isRoot) {
      const active = activeState(worktree, root.id);
      state = role === "title" ? conversation : active;
      const stage = plannerPhases.get(sessionID);
      phase = (stage?.taskID === state.taskID ? stage.phase : undefined)
        ?? (state.taskID === conversation.taskID ? "conversation" : "planning");
    } else {
      const assigned = usageAssignments.get(sessionID);
      if (assigned) {
        state = assigned.state;
        phase = assigned.assignment.stage;
      } else {
        const pendingForRole = [...pending.values()].filter(
          (call) => call.parentSession === root.id && call.role === role,
        );
        const pinned = await readFile(conversationBindings(root.id, sessionID), "utf8")
          .then(JSON.parse, () => null);
        if (pendingForRole.length === 1 && (!pinned?.taskID || pinned.taskID === pendingForRole[0].state.taskID)) {
          state = pendingForRole[0].state;
          phase = pendingForRole[0].assignment.stage;
        } else if (pinned?.taskID) {
          state = stateForTaskID(worktree, pinned.taskID);
          const handoff = await binding(state, sessionID).catch(() => null);
          phase = handoff?.assignment?.stage ?? "unknown";
        }
      }
    }
    const [metadata, epoch] = await Promise.all(
      ["design.json", "task-epoch.json"].map((name) =>
        readFile(path.join(state.stateDir, name), "utf8").then(JSON.parse, () => null),
      ),
    );
    if (!isRoot && metadata && metadata.conversation_id !== conversation.taskID)
      throw new Error("LLM call belongs to another conversation");
    return {
      root_session_id: root.id,
      session_id: sessionID,
      conversation_id: conversation.taskID,
      task_id: state.taskID,
      task_name: metadata?.title ?? root.title ?? state.taskID,
      epoch: epoch?.task_id === state.taskID && epoch.session_id === root.id
        && Number.isSafeInteger(epoch.epoch) ? epoch.epoch : null,
      stage: ["title", "compaction", "summary"].includes(role) ? role : phase,
    };
  }

  return {
    config: async (config) => {
      for (const [id, provider] of Object.entries(config.provider ?? {})) {
        if (provider.npm !== "@ai-sdk/openai-compatible") continue;
        const options = provider.options ??= {};
        const customFetch = typeof options.fetch === "function" ? options.fetch as typeof fetch : fetch;
        options.fetch = llmUsage.fetchFor(customFetch);
        observedProviders.add(id);
      }
    },
    event: async ({ event }) => {
      if (event.type === "session.status") {
        const { sessionID, status } = event.properties;
        if (status.type === "retry") llmUsage.retry(sessionID, status);
        if (status.type === "idle") llmUsage.idle(sessionID);
        return;
      }
      if (event.type === "session.idle") {
        llmUsage.idle(event.properties.sessionID);
        return;
      }
      if (event.type !== "session.created") return;
      const info = event.properties.info;
      const calls = [...pending.values()].filter(
        (p) => p.parentSession === info.parentID,
      );
      if (calls.length === 1 && info.parentID) {
        usageAssignments.set(info.id, calls[0]);
        const file = conversationBindings(info.parentID, info.id);
        await mkdir(path.dirname(file), { recursive: true });
        await writeFile(file, JSON.stringify(calls[0].state));
        bindSessionState(info.id, calls[0].state);
      }
      if (calls.some((p) => p.assignment.stage === "diagnostic")) {
        diagnosticSessions.add(info.id);
        const call = calls.find((p) => p.assignment.stage === "diagnostic")!;
        const file = bindingPath(call.state, info.id);
        await mkdir(path.dirname(file), { recursive: true });
        await writeFile(
          file,
          JSON.stringify({ role: call.role, assignment: call.assignment }),
        );
      }
    },
    tool: {
      webfetch: jsonTool("webfetch", {
        description:
          "Fetch an exact URL as complete immutable evidence. Reuses saved bytes across stages; each session must read them independently. HTML is document evidence, never implementation source. Large responses use context_read artifact_id chunks. refresh explicitly fetches a new version; reread resends saved content.",
        async execute(args, context) {
          const state = await capture(context.sessionID);
          await context.ask({
            permission: "webfetch",
            patterns: [args.url],
            always: ["*"],
            metadata: { url: args.url },
          });
          return readContext(
            state.taskID,
            undefined,
            context,
            undefined,
            undefined,
            undefined,
            args.reread,
            [
              "--source-url",
              args.url,
              "--timeout",
              String(args.timeout ?? 30),
              ...(args.refresh ? ["--refresh"] : []),
            ],
          );
        },
      }),
    },
    "tool.definition": async (input, output) => {
      publishContract(input.toolID, output);
    },
    "chat.params": async (input, output) => {
      applyOutputBudget(
        input.model,
        output,
        process.env.OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX,
      );
      if (!observedProviders.has(input.model.providerID)) return;
      try {
        const context = await callAttribution(input.sessionID, input.agent);
        const id = llmUsage.begin({
          ...context,
          role: input.agent,
          model: input.model.id,
          provider: input.model.providerID,
          user_message_id: input.message.id,
          context_limit: declaredLimit(input.model.limit.context),
          output_limit: declaredLimit(output.maxOutputTokens),
        });
        const key = input.sessionID + "/" + input.agent;
        const headers = callHeaders.get(input.message) ?? new Map<string, string>();
        headers.set(key, id);
        callHeaders.set(input.message, headers);
      } catch {
        llmUsage.warn();
      }
    },
    "chat.headers": async (input, output) => {
      const calls = callHeaders.get(input.message);
      const key = input.sessionID + "/" + input.agent;
      const id = calls?.get(key);
      if (id) {
        calls?.delete(key);
        output.headers[usageHeader] = id;
      }
    },
    "experimental.chat.system.transform": async (input, output) => {
      if (!input.sessionID) return;
      const root = await rootSession(input.sessionID);
      if (root.id !== input.sessionID) return;
      const state = activeState(worktree, root.id);
      bindSessionState(root.id, state);
      const stage = await plannerStage(state);
      plannerPhases.set(input.sessionID, { taskID: state.taskID, phase: stage.phase });
      output.system.push(
        `Verified artifact_task_id=${state.taskID}. Use this task ID for workflow and context tools. Respond to the user's current intent; ordinary conversation does not require a flowgraph or workflow execution. Load skill gnu-radio-workflow when organizing design, review, recovery or execution. Host status is advisory: ${stage.instruction}`,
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
        !input.tool.startsWith("gnu-radio-workflow_") &&
        !input.tool.startsWith("gnu-radio-blocks_") &&
        !input.tool.startsWith("gnu-radio-dsp-experiment_") &&
        !input.tool.startsWith("gnu-radio-compile_") &&
        !delegation
      )
        return;
      const root = await rootSession(input.sessionID);
      const state = await capture(
        input.sessionID,
        undefined,
        claimedArtifactTask(input.tool, output.args),
      );
      if (root.id !== input.sessionID) {
        const assigned = usageAssignments.get(input.sessionID)
          ?? await binding(state, input.sessionID).catch(() => undefined);
        if (assigned) {
          const role = "role" in assigned ? assigned.role
            : ["original_review", "experiment_review"].includes(assigned.assignment.stage)
              ? "dsp-reviewer" : "simulation-analyst";
          requireAnalystStage(role, assigned.assignment, input.tool);
        }
        let diagnostic =
          diagnosticSessions.has(input.sessionID) ||
          [...pending.values()].some(
            (p) =>
              p.parentSession === root.id &&
              p.assignment.stage === "diagnostic",
          );
        if (!diagnostic) {
          try {
            diagnostic =
              (await binding(state, input.sessionID)).assignment.stage ===
              "diagnostic";
          } catch {
            /* normal new formal child */
          }
        }
        const readOnly =
          input.tool === "gnu-radio-context_read" ||
          /_(get|search|describe|status)$/.test(input.tool);
        if (diagnostic && !readOnly)
          throw new Error(
            "Diagnostic delegation is read-only; submit formal work in a separate assignment",
          );
      }
      const preflight = failureAttempt(input.tool, output.args, {
        worktree,
        sessionID: input.sessionID,
      });
      preflight.check();
      try {
        if (input.tool.startsWith("gnu-radio-runner_")) {
          if (root.id !== input.sessionID)
            throw new Error("Only the root Planner can request final execution");
          return;
        }
        if (input.tool === "gnu-radio-dsp-review_compare_environment") {
          if (root.id === input.sessionID)
            throw new Error("An assigned Original Reviewer is required");
          const assigned = usageAssignments.get(input.sessionID)?.assignment
            ?? (await binding(state, input.sessionID)).assignment;
          let validContext = assigned.context_id === output.args?.context_id;
          if (!validContext && output.args?.context_id) {
            const current = await readFile(
              path.join(
                state.stateDir,
                "review-evidence",
                "contexts",
                "current-original_review.json",
              ),
              "utf8",
            ).then(JSON.parse, () => null);
            validContext = current?.context_id === output.args.context_id;
          }
          if (
            assigned.stage !== "original_review" ||
            assigned.artifact_task_id !== state.taskID ||
            !validContext
          )
            throw new Error("Environment comparison requires this session's assigned Original Review context");
          return;
        }
        if (input.tool.startsWith("gnu-radio-workflow_design_")) {
          if (root.id !== input.sessionID)
            throw new Error("Only Planner manages designs and requirements");
          return;
        }
        if (
          input.tool === "gnu-radio-context_read" ||
          input.tool.startsWith("gnu-radio-blocks_")
        )
          return;
        const stage = await plannerStage(
          state,
          input.tool,
          subagent,
          delegation
            ? [
                "--goal",
                goalSentence(
                  (() => {
                    try {
                      return JSON.parse(output.args.prompt).goal;
                    } catch {
                      return output.args.prompt;
                    }
                  })() ??
                    output.args.description ??
                    "",
                ),
                ...(() => {
                  try {
                    const chosen = JSON.parse(output.args.prompt);
                    return chosen.stage
                      ? ["--stage", String(chosen.stage)]
                      : [];
                  } catch {
                    return [];
                  }
                })(),
              ]
            : [],
        );
        if (delegation) {
          if (!stage.handoff || stage.assignment?.role !== subagent) {
            throw new Error(
              `Current phase ${stage.phase} requires ${stage.assignment?.role ?? "Planner action"}; it does not delegate to ${subagent}`,
            );
          }
          const resume =
            output.args.task_id ??
            (subagent === "simulation-analyst" &&
            stage.handoff.stage !== "diagnostic"
              ? analysts.get(state.taskID)
              : undefined);
          let refs = stage.handoff.artifact_refs;
          if (resume) {
            const resumedRoot = await rootSession(resume);
            if (resumedRoot.id !== root.id)
              throw new Error(
                "Cannot resume a subagent from another GNU Radio task",
              );
            const prior = await binding(state, resume);
            checkResume(prior, subagent, stage.handoff);
            refs = Object.fromEntries(
              Object.entries(refs).filter(
                ([k, v]) => prior.assignment.artifact_refs[k] !== v,
              ),
            );
            usageAssignments.set(resume, { state, assignment: stage.handoff });
            output.args.task_id = resume; // OpenCode resume SID, never the artifact task ID.
          }
          const attempt = failureAttempt(
            "task",
            {
              stage: stage.handoff.stage,
              context_id: stage.handoff.context_id,
              role: subagent,
            },
            { worktree, sessionID: input.sessionID },
          );
          attempt.check();
          pending.set(input.callID, {
            state,
            parentSession: input.sessionID,
            role: subagent,
            assignment: stage.handoff,
            before: stage.handoff.artifact_refs,
            attempt,
          });
          output.args.prompt = JSON.stringify({
            ...stage.handoff,
            artifact_refs: refs,
          });
        }
      } catch (error) {
        // A stage guard has already stopped this call; retain its counter.
        if (
          error instanceof Error &&
          error.message.includes('"status":"blocked"')
        )
          throw error;
        return preflight.fail(error);
      }
    },
    "tool.execute.after": async (input, output) => {
      if (input.tool.startsWith("gnu-radio-workflow_design_")) {
        const root = await rootSession(input.sessionID);
        const state = activeState(worktree, root.id);
        captured.set(root.id, state);
        bindSessionState(input.sessionID, state);
        return;
      }
      if (input.tool === "question") {
        const root = await rootSession(input.sessionID);
        captured.delete(root.id);
        if (root.id !== input.sessionID || !Array.isArray(output.metadata?.answers)) return;
        const response = await client.session.messages({
          path: { id: input.sessionID }, query: { limit: 10000 },
        }).catch(() => ({ data: undefined }));
        const message = response.data?.find((item) =>
          item.info.role === "assistant" && item.parts.some((part) =>
            part.type === "tool" && part.tool === "question" && part.callID === input.callID,
          ),
        );
        const sources = message ? output.metadata.answers.flatMap((answers: string[], index: number) =>
          Array.isArray(answers) && answers.some((answer) => typeof answer === "string" && answer.trim()) ? [{
            source_kind: "clarification_answer",
            source_ref: `${message.info.id}:${input.callID}:${index}`,
          }] : [],
        ) : [];
        output.output += "\n\n" + JSON.stringify({
          available_requirement_sources: sources,
          instruction: "For design handoffs copy these exact source objects. The final number is the zero-based question index. Read gnu-radio-context_read with scope=task for other sources or if this list is empty.",
        });
        return;
      }
      const delegated = pending.get(input.callID);
      if (input.tool !== "task" || !delegated) return;
      pending.delete(input.callID);
      const session = output.metadata?.sessionId;
      if (!session) {
        delegated.attempt.noteFailure();
        output.output = JSON.stringify({
          stage: delegated.assignment.stage,
          status: "incomplete",
          artifact_refs: {},
          route: "blocked",
          error: "Child session did not start",
        });
        return;
      }
      const file = bindingPath(delegated.state, session);
      const pin = conversationBindings(delegated.parentSession, session);
      await mkdir(path.dirname(pin), { recursive: true });
      await writeFile(pin, JSON.stringify(delegated.state));
      await mkdir(path.dirname(file), { recursive: true });
      await writeFile(
        file,
        JSON.stringify({
          role: delegated.role,
          assignment: delegated.assignment,
        }),
      );
      usageAssignments.delete(session);
      if (
        delegated.role === "simulation-analyst" &&
        delegated.assignment.stage !== "diagnostic"
      )
        analysts.set(delegated.state.taskID, session);
      if (delegated.assignment.stage === "diagnostic") {
        output.output = JSON.stringify({
          stage: "diagnostic",
          status: "diagnostic_only",
          route: "report",
          conclusion: output.output,
          authorization: false,
        });
        return;
      }
      let result: any = await plannerStage(
        delegated.state,
        undefined,
        undefined,
        [
          "--result-stage",
          delegated.assignment.stage,
          "--reviewer-session",
          session,
        ],
      );
      // Only the stage's primary artifact establishes a new Analyst result.
      const primary = (
        {
          experiment_design: "experiment_id",
          experiment_execution: "analysis_id",
        } as Record<string, string>
      )[delegated.assignment.stage];
      if (
        primary &&
        result.status === "recorded" &&
        result.artifact_refs[primary] &&
        delegated.before[primary] === result.artifact_refs[primary]
      ) {
        result = {
          stage: delegated.assignment.stage,
          status: "incomplete",
          artifact_refs: {},
          route: "blocked",
          error: "No new persisted stage result",
        };
      }
      if (result.status === "recorded") delegated.attempt.success();
      else if (delegated.attempt.noteFailure()) {
        result.status = "blocked";
        result.error = JSON.parse(delegated.attempt.blocked()).error;
      }
      if (result.status !== "recorded") {
        const messages = await client.session.messages({
          path: { id: session },
          query: { limit: 1 },
        });
        const latest = [...(messages.data ?? [])]
          .reverse()
          .find((message) => message.info.role === "assistant");
        const interruption = interruptedDelegate(latest);
        if (interruption) {
          result.error =
            "Model output limit reached before persisting stage result";
          Object.assign(result, JSON.parse(interruption));
        } else if (
          delegated.role === "simulation-analyst" &&
          latest?.info.role === "assistant"
        ) {
          result.child_diagnostic = incompleteAnalystDiagnostic({
            info: latest.info,
            parts: latest.parts,
          });
        }
      }
      output.output = JSON.stringify(result);
    },
  };
};
