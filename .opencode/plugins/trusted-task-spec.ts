import { createHash } from "node:crypto"
import path from "node:path"
import type { Plugin } from "@opencode-ai/plugin"
import { taskIDForSession, stateForSession } from "../lib/task-state"

const guardedTools = new Set([
  "gnu-radio-flowgraph-ir_emit",
  "gnu-radio-dsp-review_context",
  "gnu-radio-dsp-review_status",
  "gnu-radio-dsp-review_get",
  "gnu-radio-dsp-review_resolve",
  "gnu-radio-dsp-review_submit",
])

export const TrustedTaskSpec: Plugin = async ({ client, worktree }) => {
  function semanticPart(part: any): unknown {
    if (Array.isArray(part)) return part.map(semanticPart)
    if (part && typeof part === "object") {
      return Object.fromEntries(
        Object.keys(part)
          .filter((key) => !["id", "sessionID", "messageID", "time", "metadata"].includes(key))
          .sort()
          .map((key) => [key, semanticPart(part[key])]),
      )
    }
    return part
  }

  function descriptorHash(part: any): string {
    return createHash("sha256").update(JSON.stringify(semanticPart(part))).digest("hex")
  }

  async function rootSession(sessionID: string) {
    let currentID = sessionID
    for (let depth = 0; depth < 16; depth += 1) {
      const response = await client.session.get({ path: { id: currentID } })
      if (response.error || !response.data) {
        throw new Error(`cannot verify OpenCode session ${currentID}`)
      }
      const session = response.data
      if (!session.parentID) {
        if (path.resolve(session.directory) !== path.resolve(worktree)) {
          throw new Error("OpenCode root session is not in this worktree")
        }
        return session
      }
      currentID = session.parentID
    }
    throw new Error("OpenCode session parent chain is too deep")
  }

  function userMessage(item: { info: any; parts: any[] }) {
    if (item.info.role !== "user") return null
    const text: string[] = []
    const attachments: Array<Record<string, string>> = []
    for (const part of item.parts) {
      if (part.type === "text") {
        if (!part.synthetic && !part.ignored && part.text.trim()) text.push(part.text)
      } else if (part.type === "file") {
        attachments.push({
          kind: "file",
          filename: part.filename ?? "",
          mime: part.mime,
          descriptor_sha256: descriptorHash({
            type: "file", filename: part.filename ?? "", mime: part.mime, url: part.url,
          }),
        })
      } else if (part.type !== "compaction") {
        // Non-text user parts remain visible to Reviewer as opaque attachments;
        // silently dropping a modality would change the task being reviewed.
        attachments.push({
          kind: part.type,
          descriptor_sha256: descriptorHash(part),
        })
      }
    }
    if (!text.length && !attachments.length) return null
    return {
      message_id: item.info.id,
      text: text.join("\n"),
      attachments,
    }
  }

  async function capture(
    sessionID: string,
    current?: { info: any; parts: any[] },
    claimedTaskID?: string,
  ) {
    const root = await rootSession(sessionID)
    const taskID = taskIDForSession(root.id)
    if (claimedTaskID && claimedTaskID !== taskID) {
      throw new Error("tool task_id is not the verified root session's task")
    }
    const response = await client.session.messages({
      path: { id: root.id },
      query: { limit: 10000 },
    })
    if (response.error || !response.data) {
      throw new Error("cannot read root OpenCode session messages")
    }
    const records = response.data.filter((item) => item.info.role === "user")
    if (current?.info.id) {
      const position = records.findIndex((item) => item.info.id === current.info.id)
      if (position >= 0) records[position] = current
      else records.push(current)
    }
    const messages = records.map(userMessage).filter((item) => item !== null)
    if (!messages.length) throw new Error("no user-authored Planner request is available")

    const state = stateForSession(worktree, root.id)
    const child = Bun.spawn(
      [
        "/usr/bin/python3", "-m", "gnu_radio_review.task_spec",
        "--state-dir", state.stateDir,
        "--source-session-id", root.id,
      ],
      {
        cwd: worktree,
        env: { ...process.env, PYTHONPATH: path.join(worktree, "src") },
        stdin: "pipe",
        stdout: "pipe",
        stderr: "pipe",
      },
    )
    child.stdin.write(JSON.stringify(messages))
    child.stdin.end()
    const [, stderr, exitCode] = await Promise.all([
      new Response(child.stdout).text(),
      new Response(child.stderr).text(),
      child.exited,
    ])
    if (exitCode !== 0) {
      throw new Error(stderr.trim() || `trusted TaskSpec capture exited with ${exitCode}`)
    }
  }

  return {
    "chat.message": async (input, output) => {
      const root = await rootSession(input.sessionID)
      if (root.id !== input.sessionID) return
      await capture(input.sessionID, {
        info: { ...output.message, id: output.message.id || input.messageID },
        parts: output.parts,
      })
    },
    "tool.execute.before": async (input, output) => {
      if (!guardedTools.has(input.tool) &&
          !input.tool.startsWith("gnu-radio-dsp-experiment_") &&
          !input.tool.startsWith("gnu-radio-compile_") &&
          !input.tool.startsWith("gnu-radio-simulation_")) return
      await capture(input.sessionID, undefined, output.args?.task_id)
    },
  }
}
