import { afterEach, expect, it, vi } from "vitest";
import { TrustedTaskSpec } from "../../.opencode/plugins/trusted-task-spec";
import { taskIDForSession } from "../../.opencode/lib/task-state";

afterEach(() => vi.unstubAllGlobals());

it("publishes per-question source references using the host's assistant message ID", async () => {
  const root = { id: "ses_question", directory: "/project" };
  const answers = [["20 kHz"], [], ["S03.json"]];
  const client = { session: {
    get: vi.fn(async () => ({ data: root })),
    messages: vi.fn(async () => ({ data: [
      { info: { id: "msg_other", role: "assistant" }, parts: [
        { type: "tool", tool: "question", callID: "other-call" },
      ] },
      { info: { id: "msg_actual", role: "assistant" }, parts: [
        { type: "tool", tool: "question", callID: "call-q", state: { status: "running" } },
      ] },
    ] })),
  } };
  const hooks = await TrustedTaskSpec({ client, worktree: "/project" } as any);
  const output = { title: "Question answered", output: "User selected the bandwidth and file.", metadata: { answers } };
  await hooks["tool.execute.after"]!(
    { tool: "question", sessionID: root.id, callID: "call-q", args: {} }, output,
  );
  const appended = JSON.parse(output.output.split("\n\n").at(-1)!);
  expect(appended.available_requirement_sources).toEqual([
    { source_kind: "clarification_answer", source_ref: "msg_actual:call-q:0" },
    { source_kind: "clarification_answer", source_ref: "msg_actual:call-q:2" },
  ]);
  expect(output.metadata.answers).toBe(answers);
  expect(output.output).toMatch(/^User selected the bandwidth and file\./);
});

it("keeps child-session questions out of the root conversation's requirement sources", async () => {
  const root = { id: "ses_question_root", directory: "/project" };
  const client = { session: {
    get: vi.fn(async ({ path }: any) => ({ data: path.id === root.id
      ? root : { id: path.id, parentID: root.id, directory: "/project" } })),
    messages: vi.fn(),
  } };
  const hooks = await TrustedTaskSpec({ client, worktree: "/project" } as any);
  const output = { title: "", output: "Child answer", metadata: { answers: [["20 kHz"]] } };
  await hooks["tool.execute.after"]!(
    { tool: "question", sessionID: "ses_question_child", callID: "q", args: {} }, output,
  );
  expect(output.output).toBe("Child answer");
  expect(client.session.messages).not.toHaveBeenCalled();
});

it("preserves a successful answer and directs the Planner to the reader if source lookup fails", async () => {
  const root = { id: "ses_lookup_failure", directory: "/project" };
  const client = { session: {
    get: vi.fn(async () => ({ data: root })),
    messages: vi.fn(async () => { throw new Error("Temporary host lookup failure"); }),
  } };
  const hooks = await TrustedTaskSpec({ client, worktree: "/project" } as any);
  const output = { title: "", output: "User chose 20 kHz.", metadata: { answers: [["20 kHz"]] } };
  await hooks["tool.execute.after"]!(
    { tool: "question", sessionID: root.id, callID: "q", args: {} }, output,
  );
  const appended = JSON.parse(output.output.split("\n\n").at(-1)!);
  expect(appended.available_requirement_sources).toEqual([]);
  expect(appended.instruction).toContain("gnu-radio-context_read");
  expect(output.metadata.answers).toEqual([["20 kHz"]]);
});

it("exposes the verified task ID before the Planner has created an IR", async () => {
  const root = { id: "ses_initial", directory: "/project" };
  const client = {
    session: { get: vi.fn(async () => ({ data: root })) },
  };
  vi.stubGlobal("Bun", {
    file: () => ({ exists: async () => true }),
    spawn: () => ({
      stdout: new Response(JSON.stringify({ instruction: "Start planning" })).body,
      stderr: new Response("").body,
      exited: Promise.resolve(0),
    }),
  });
  const hooks = await TrustedTaskSpec({ client, worktree: "/project" } as any);
  const output = { system: [] as string[] };
  await hooks["experimental.chat.system.transform"]!(
    { sessionID: root.id, model: {} as any },
    output,
  );
  expect(output.system.join("\n")).toContain(
    `Verified artifact_task_id=${taskIDForSession(root.id)}`,
  );
});

it("sends only a host-authored assignment and refreshes user history only when facts change", async () => {
  const root = { id: "ses_root", directory: "/project" };
  const task_id = taskIDForSession(root.id);
  const assignment = {
    artifact_task_id: task_id,
    stage: "original_review",
    context_id: "a".repeat(64),
    goal: "Review original",
    artifact_refs: { flowgraph_ir_id: "flowgraph-ir-1234567890abcdef" },
  };
  const client = {
    session: {
      get: vi.fn(async () => ({ data: root })),
      messages: vi.fn(async () => ({
        data: [
          {
            info: { id: "msg_original", role: "user" },
            parts: [{ type: "text", text: "Receive audio" }],
          },
        ],
      })),
    },
  };
  const spawn = vi.fn((args: string[]) => ({
    stdout: new Response(
      args.includes("gnu_radio_review.planner_stage")
        ? JSON.stringify({
            phase: assignment.stage,
            handoff: assignment,
            assignment: { role: "dsp-reviewer", reader_scope: "original" },
          })
        : "",
    ).body,
    stderr: new Response("").body,
    exited: Promise.resolve(0),
    stdin: { write: vi.fn(), end: vi.fn() },
  }));
  vi.stubGlobal("Bun", { spawn });
  const hooks = await TrustedTaskSpec({ client, worktree: "/project" } as any);
  const before = hooks["tool.execute.before"]!;
  const output = {
    args: {
      subagent_type: "dsp-reviewer",
      description: "Review original",
      prompt: "REPEATED LONG MODEL PROSE",
    },
  };
  await before({ tool: "task", sessionID: root.id, callID: "1" }, output);
  expect(Object.keys(JSON.parse(output.args.prompt))).toEqual([
    "artifact_task_id",
    "stage",
    "context_id",
    "goal",
    "artifact_refs",
  ]);
  expect(JSON.parse(output.args.prompt)).toEqual(assignment);
  expect(output.args.prompt).not.toContain("following pages");
  await before(
    { tool: "gnu-radio-context_read", sessionID: root.id, callID: "2" },
    { args: { task_id, scope: "original" } },
  );
  expect(client.session.messages).toHaveBeenCalledTimes(1);
  await hooks["tool.execute.after"]!(
    { tool: "question", sessionID: root.id, callID: "q", args: {} },
    { title: "", output: "", metadata: {} },
  );
  await before(
    { tool: "gnu-radio-context_read", sessionID: root.id, callID: "3" },
    { args: { task_id, scope: "original" } },
  );
  expect(client.session.messages).toHaveBeenCalledTimes(2);
  const definition: { description: string; parameters: any; jsonSchema?: any } =
    { description: "test", parameters: {} };
  await hooks["tool.definition"]!(
    { toolID: "gnu-radio-context_read" },
    definition,
  );
  expect(definition.jsonSchema).toHaveProperty("properties.task_id");
});

it("reuses an Analyst session, sends only changed refs and replaces child prose with verified results", async () => {
  const { mkdtemp, rm } = await import("node:fs/promises");
  const { tmpdir } = await import("node:os");
  const { join } = await import("node:path");
  const directory = await mkdtemp(join(tmpdir(), "gnu-handoff-"));
  try {
    const root = { id: "ses_root", directory };
    const task_id = taskIDForSession(root.id);
    let role = "simulation-analyst";
    let assignment = {
      artifact_task_id: task_id,
      stage: "experiment_design",
      context_id: "a".repeat(64),
      artifact_refs: { flowgraph_ir_id: "ir-current" } as Record<
        string,
        string
      >,
      goal: "Design experiment",
    };
    let result: any = {
      stage: "experiment_design",
      status: "recorded",
      artifact_refs: { experiment_id: "experiment-new" },
      route: "awaiting_experiment_review",
    };
    const client = {
      session: {
        get: vi.fn(async ({ path }: any) => ({
          data:
            path.id === root.id
              ? root
              : { id: path.id, parentID: root.id, directory },
        })),
        messages: vi.fn(async () => ({
          data: [
            {
              info: { id: "msg", role: "user" },
              parts: [{ type: "text", text: "Receive audio" }],
            },
          ],
        })),
      },
    };
    vi.stubGlobal("Bun", {
      spawn: vi.fn((args: string[]) => ({
        stdout: new Response(
          args.includes("--result-stage")
            ? JSON.stringify(result)
            : args.includes("gnu_radio_review.planner_stage")
              ? JSON.stringify({
                  phase: assignment.stage,
                  handoff: assignment,
                  assignment: { role },
                })
              : "",
        ).body,
        stderr: new Response("").body,
        exited: Promise.resolve(0),
        stdin: { write: vi.fn(), end: vi.fn() },
      })),
    });
    const hooks = await TrustedTaskSpec({ client, worktree: directory } as any);
    const first = { args: { subagent_type: role, prompt: "Design experiment" } };
    await hooks["tool.execute.before"]!(
      { tool: "task", sessionID: root.id, callID: "first" },
      first,
    );
    const returned = {
      output: "A huge copied report and reasoning",
      title: "",
      metadata: { sessionId: "ses_analyst" },
    };
    await hooks["tool.execute.after"]!(
      { tool: "task", sessionID: root.id, callID: "first", args: first.args },
      returned,
    );
    expect(JSON.parse(returned.output)).toEqual(result);
    expect(client.session.messages).toHaveBeenCalledTimes(1);
    assignment = {
      ...assignment,
      stage: "experiment_design",
      context_id: "b".repeat(64),
      artifact_refs: { ...assignment.artifact_refs, experiment_id: "experiment-new" },
      goal: "Design experiment",
    };
    const second: any = {
      args: { subagent_type: role, prompt: "Design experiment" },
    };
    await hooks["tool.execute.before"]!(
      { tool: "task", sessionID: root.id, callID: "second" },
      second,
    );
    expect(second.args.task_id).toBe("ses_analyst");
    expect(JSON.parse(second.args.prompt).artifact_refs).toEqual({
      experiment_id: "experiment-new",
    });
    // A reused old artifact cannot masquerade as a new revision.
    result = {
      stage: "experiment_design",
      status: "recorded",
      artifact_refs: { experiment_id: "experiment-old" },
      route: "awaiting_experiment_review",
    };
    assignment.artifact_refs.experiment_id = "experiment-old";
    const revision: any = {
      args: { subagent_type: role, prompt: "Fix experiment" },
    };
    await hooks["tool.execute.before"]!(
      { tool: "task", sessionID: root.id, callID: "revision" },
      revision,
    );
    await hooks["tool.execute.after"]!(
      {
        tool: "task",
        sessionID: root.id,
        callID: "revision",
        args: revision.args,
      },
      returned,
    );
    expect(JSON.parse(returned.output).status).toBe("incomplete");
    role = "dsp-reviewer";
    assignment = { ...assignment, stage: "experiment_review" };
    await expect(
      hooks["tool.execute.before"]!(
        { tool: "task", sessionID: root.id, callID: "wrong-role" },
        {
          args: {
            subagent_type: role,
            task_id: "ses_analyst",
            prompt: "Review",
          },
        },
      ),
    ).rejects.toThrow("different role");
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

it("stops repeated prerequisite failures before native tool execution", async () => {
  const root = { id: "ses_prerequisite_failures", directory: "/project" };
  const task_id = taskIDForSession(root.id);
  const client = {
    session: {
      get: vi.fn(async () => ({ data: root })),
      messages: vi.fn(async () => ({
        data: [
          {
            info: { id: "msg", role: "user" },
            parts: [{ type: "text", text: "synthetic test" }],
          },
        ],
      })),
    },
  };
  const spawn = vi.fn((args: string[]) => ({
    stdout: new Response("").body,
    stderr: new Response(
      args.includes("gnu_radio_review.planner_stage")
        ? "requires emit first"
        : "",
    ).body,
    exited: Promise.resolve(
      args.includes("gnu_radio_review.planner_stage") ? 2 : 0,
    ),
    stdin: { write: vi.fn(), end: vi.fn() },
  }));
  vi.stubGlobal("Bun", { spawn });
  const hooks = await TrustedTaskSpec({
    client,
    worktree: root.directory,
  } as any);
  const input = {
    tool: "gnu-radio-dsp-experiment_submit",
    sessionID: root.id,
    callID: "same",
  };
  const args = { task_id, document: {} };
  for (let n = 0; n < 2; n++)
    await expect(
      hooks["tool.execute.before"]!(input, { args }),
    ).rejects.toThrow("requires emit first");
  await expect(hooks["tool.execute.before"]!(input, { args })).rejects.toThrow(
    '"route":"blocked"',
  );
  await expect(hooks["tool.execute.before"]!(input, { args })).rejects.toThrow(
    '"route":"blocked"',
  );
  expect(
    spawn.mock.calls.filter(([command]) =>
      command.includes("gnu_radio_review.planner_stage"),
    ),
  ).toHaveLength(3);
});

it("keeps a chosen diagnostic assignment read-only and does not treat its prose as authorization", async () => {
  const root = { id: "ses_diagnostic", directory: "/project" };
  const task_id = taskIDForSession(root.id);
  const client = {session: {
    get: vi.fn(async ({path}: any) => ({data: path.id === root.id ? root : {id:path.id,parentID:root.id,directory:root.directory}})),
    messages: vi.fn(async () => ({data:[{info:{id:"msg",role:"user"},parts:[{type:"text",text:"为什么失败？"}]}]})),
  }};
  vi.stubGlobal("Bun", {spawn: vi.fn((args: string[]) => ({
    stdout: new Response(args.includes("gnu_radio_review.planner_stage") ? JSON.stringify({
      phase: "diagnostic", assignment: {role:"simulation-analyst",reader_scope:"task"},
      handoff:{artifact_task_id:task_id,stage:"diagnostic",context_id:"d".repeat(64),artifact_refs:{},goal:"Explain failure"},
    }) : "").body, stderr:new Response("").body, exited:Promise.resolve(0), stdin:{write:vi.fn(),end:vi.fn()},
  }))});
  const hooks = await TrustedTaskSpec({client,worktree:root.directory} as any);
  const out = {args:{subagent_type:"simulation-analyst",prompt:JSON.stringify({stage:"diagnostic",goal:"Explain failure"})}};
  await hooks["tool.execute.before"]!({tool:"task",sessionID:root.id,callID:"diagnostic"},out);
  expect(JSON.parse(out.args.prompt).stage).toBe("diagnostic");
  await expect(hooks["tool.execute.before"]!({tool:"gnu-radio-dsp-experiment_execute",sessionID:"ses_child",callID:"execute"},{args:{task_id}})).rejects.toThrow("read-only");
});
