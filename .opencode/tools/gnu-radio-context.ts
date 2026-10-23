import { jsonTool } from "../lib/json-schema";
import { readContext } from "../lib/context-reader";

export const read = jsonTool("gnu-radio-context_read", {
  description:
    "Use task_id + the host handoff context_id; omit scope because that ID already binds the stage. Without an ID, supply scope to read the current compact context. Required large immutable artifacts are listed with IDs/hashes; " +
    "read each with context_id and artifact_id. Only oversized artifacts return next_cursor chunks. " +
    "A known context_id reuses evidence only within the same host session. Approval requires complete=true and this Reviewer's evidence_receipt.",

  execute(args, context) {
    return readContext(
      args.task_id,
      args.scope,
      context,
      args.context_id,
      args.cursor,
      args.artifact_id,
      args.reread,
    );
  },
});
