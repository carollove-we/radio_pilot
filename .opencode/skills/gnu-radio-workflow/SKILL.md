---
name: gnu-radio-workflow
description: Organize a conversation's GNU Radio design, current requirements, complete simulation experiments, review, execution and recovery in this OpenCode project.
---

Conversation history is separate from effective requirements. Ordinary questions,
explanations and control messages never create or expand TaskSpec.

Planner synthesizes a concise structured handoff from the conversation. On the
first flowgraph request, initialize its sole design with workflow_design_create.
Supply a title, a summary and the complete current requirements: each item has a stable id, summarized text and sources
(source_kind/source_ref). Summaries need not quote user wording. Reconcile later
corrections, distinguish confirmed requirements from unresolved matters, and leave
unrelated chat/questions and retired values out. Cite the trusted messages or
clarification answers supporting each item; do not invent requirements. Backend
checks structure and source membership; independent Reviewer checks the summary
against the cited originals as well as the IR.
Copy exact source objects from `available_requirement_sources` in the question
result or `context_read(scope=task)`. User sources use the original user message ID.
Clarification sources use `message_id:call_id:question_index`, with a zero-based
index (`:0` for the first question). Read `full_conversation_ref` for older sources.
For UNKNOWN_REQUIREMENT_SOURCE, use the returned reader call and correct the
identified reference; retain the intended requirements and current epoch checks.
Keep the handoff focused on engineering goals, signal/file specifications and
effective constraints. Do not repeat this skill's tool-routing instructions or
execution control commands ("run locally after delivery") as design requirements.

To revise the conversation's design, call workflow_design_requirements with the current
expected_task_spec_id, expected_epoch and the ENTIRE current handoff. Only the
latest snapshot is kept. Each task owns a persistent epoch, advanced by effective
requirement or original-IR edits, including a restore to earlier content. Read
current task_binding.epoch before editing; emit also requires expected_epoch.
Task context provides revision_basis and write_basis. For experiment findings
routed to Planner, copy revision_basis.lineage and put the applicable codes from
revision_basis.available_finding_codes in addressed_findings. IR implementation
edits use the current parent automatically; citing a review is optional and verified when
present. A requirements reset starts a new IR without the old lineage.
A stale request must reload the current epoch before retrying. Each conversation
keeps one design. Start a new conversation for an independent design.

Planner authors the complete original IR, then delegates the original review.
Analyst designs the offline experiment, including fixtures, cases, measurements
and predictions. Reviewer independently checks the method against the current
requirements and approved original. After that approval, Analyst executes the
experiment and records analysis. Planner routes revisions and reports verified
delivery. Only the current complete-experiment workflow is supported.

Use the installed block search and describe tools for catalog blocks (use batch
`queries` / `block_ids` to search or describe multiple blocks in one call). For
any catalog parameter whose `blocks_describe` entry has non-empty `options`
(`enum`/`raw`, such as `type`, `waveform`, `filter_source`), bind it with
`kind: "catalog_symbol"` and the exact option string rather than `kind: "literal"`.
Create an Embedded Python Block directly in the original IR with `block_id: epy_block`, a
node `description`, and the complete GNU Radio class in `embedded_python.source`.
When multiple `epy_block` nodes in the original IR share the same Python class,
declare `embedded_python` once on the first EPB node and set `original_epb` on
the remaining EPB nodes to that first node's ID (omitting `embedded_python` while
providing each node's own `parameters`).
Declare `embedded_python.inputs` and `outputs` with `id`, `domain`, `dtype`, `vlen`
and an optional `label`. Stream IDs are `"0"`, `"1"`, etc. Use the GRC dtype names
(for example `float` for NumPy float32). For PMT ports use the registered name,
`domain` and `dtype` both `message`, and `vlen: 1`. Bind public constructor
arguments of `class blk` through node `parameters` with typed literals, variable
references, or `asset_ref` for file paths. Record a file's direction, format and
delivery path in `assets`. For generated inputs use format `f32_le`, `cf32_le`
or `wav_pcm16`, or an array of these when the reader accepts alternatives.
Declare required sample_rate_hz and channels in asset metadata.
EPB readers must implement the declared file encoding. The constructor only stores the path. Read or write
files during `start()`, `work()` or `stop()`. Export finite-stream aggregates
from `stop()`, after the scheduler consumes the available samples. Use an integer
`vlen` or `{"parameter_ref": "fft_size"}` referencing a positive integer binding.
Use `parameters: {}` for source with fixed settings.
For example, a peak selector can take one power-spectrum vector and output a fixed
vector with a peak count and frequency/power pairs for a regular file sink.

Use the original Reviewer's recorded `experiment_action` after an IR revision.
`reuse` rebuilds delivery from verified retained evidence. `rerun_method` lets the
host re-execute the approved method and returns to experiment design with
diagnostics if it fails. `revalidate` routes to Analyst for a new experiment.
A test-only revision retains the current original review and goes through
independent experiment review again. Persisted approvals and passing evidence
govern delivery. Hardware execution needs a separate Runner preflight and
operator approval.

Original review, compilation and the offline experiment read the frozen environment
snapshot and verify that the block catalog matches the current IR. Validate the
static hardware binding, configuration and scanned IIO `rf_capabilities`
(`frequency_available` and mode-aware `sample_rate_ranges` for `Off`/`Auto`/`Design`)
as part of planning and original review: `flowgraph-ir_emit` rejects deterministic
hardware range/configuration violations upfront before recording the IR, while
valid `Auto` rates down to the 4x FIR floor pass with `hardware_advisories`
reporting the expected hardware FIR taps and group delay. Prefer `>= 2.084 MSPS`
with `filter_source='Off'` when resampling freely, and use `filter_source='Auto'`
within `sample_rate_ranges.auto` when lower sample rates are requested. For hardware designs or explicit environment checks the Original Reviewer calls
compare_environment with the assigned context. Temporary observations explain
current availability. The IR retains its frozen snapshot. Use environment
discovery to plan new bindings and revise the IR explicitly to adopt them.

After any design or revision reaches `release`, report the review decision
(`reuse` / `rerun_method` / full offline validation), verification outcome,
delivered artifacts and remaining uncertainty first and end the turn. Do NOT
call `runner_run` in the same design/delivery turn; wait for the user's
follow-up message requesting execution.
To launch a delivered design on that follow-up direct request, select it and
call runner_run with action=preflight. Set duration_seconds when the user gives
a time limit.
Omit it for runs until completion, window close or Stop. A changed duration
requires a new preflight and approval. If awaiting_confirmation, pass question_args
unchanged to the native question tool. After the operator explicitly approves
every choice, call runner_run with action=run and the confirmation_id. TX also
requires separate RF transmission approval. Auto waiting returns the final logs for
finite graphs and timed runs. Background calls wait for successful startup and
return the run_id, or return the final report if the run ends first.
Choose wait_policy during preflight. Use background when the operator wants to
send more messages while the graph runs.
completion_policy controls EOF versus keeping a Qt window open. A time limit is
independent of waiting. Unknown/custom graph completion uses background by default.
Use runner_get to discover the active/latest run or query its current run_id;
query completed results instead of rerunning. No output files is a valid result.
Preflight lists inputs, destinations, lifecycle and project Python. Report blocked
preflight or declined approval and stop. On an explicit stop request use runner_stop
with task_id and run_id; it waits for cleanup and returns that run's logs. Stopping
the latest finished run returns its stored result. After a new run starts, old IDs
return RUN_EXPIRED. Outputs are written directly to the IR paths using the graph’s
overwrite/append settings; starting replaces this task’s previous logs/report.
Partial files are kept on failure.
Declare output asset metadata.allow_empty=true when an empty result is valid;
expected_bytes or expected_frames can express a known finite output length.
Check output_status, missing_outputs and incomplete_outputs separately from the
process outcome. Report the final result to the user from the Runner tools.
A startup timeout includes the input validation, graph construction and device
readback states. Use the Runner report for requested hardware acceptance criteria.

For native task, use the suggested stage or prompt JSON with stage and a short goal.
Formal stages are original_review, experiment_design, experiment_review and
experiment_execution. Diagnostic assignments are read-only and cannot advance state.
Children use the host's task_id/context_id and return concise persisted artifact refs
and `next_stage`. The host injects `context_id` into `task` delegations automatically;
Planner must not call `context_read(scope="original"|"experiment")` or `workflow_status`
between normal stage transitions, nor call `compile_get`/`run_get`/`analysis_get`
after a `release` result that already returns verified `delivery`.

Route experiment or measurement faults back to Analyst for revision and review.
A demonstrated fault in the original IR requires Planner revision and original
review. Use persisted results and diagnostics when deciding the next stage.

For a blocked Analyst result, return the failed step, short error and evidence
reference to Planner. Planner reads the recorded analysis and relevant
diagnostics, then reports the cause, impact and recovery options in a normal
final chat reply. Any recovery choice goes in that reply for the user's next
message.

Each design keeps its current requirements, original graph and experiment, plus
the source evidence referenced by an approved reuse. Other superseded proposal
directories are pruned. Design edits retain the latest experiment as evidence,
not as current authorization; original review must decide its applicability.
Chat records or incidental context caches are not an archive of rejected proposals.

Explain known failures without retrying. Explicit recovery uses workflow_resume
against the current blocker and expected_epoch. Resume verifies conditions and
permits reassignment. Use retry=true only after a verified transient repair.
Missing evidence or unresolved conditions stop the attempt; report what is missing.
