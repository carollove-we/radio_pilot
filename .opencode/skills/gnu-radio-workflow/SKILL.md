---
name: gnu-radio-workflow
description: Organize independent GNU Radio designs, current requirements, complete simulation experiments, review, execution and recovery in this OpenCode project.
---

Conversation history is separate from effective requirements. Ordinary questions,
explanations and control messages never create or expand TaskSpec.

Planner synthesizes a concise structured handoff from the conversation for the
requested design. Call workflow_design_create with title, summary and the complete
current requirements: each item has a stable id, summarized text and sources
(source_kind/source_ref). Summaries need not quote user wording. Reconcile later
corrections, distinguish confirmed requirements from unresolved matters, and leave
unrelated chat/questions and retired values out. Cite the trusted messages or
clarification answers supporting each item; do not invent requirements. Backend
checks structure and source membership; independent Reviewer checks the summary
against the cited originals as well as the IR.
Keep the handoff focused on engineering goals, signal/file specifications and
effective constraints. Do not repeat this skill's tool-routing instructions as
design requirements.

To revise the selected design, call workflow_design_requirements with the current
expected_task_spec_id, expected_epoch and the ENTIRE current handoff. Only the
latest snapshot is kept. Each task owns a persistent epoch, advanced by effective
requirement or original-IR edits, including a restore to earlier content. Read
current task_binding.epoch before editing; emit also requires expected_epoch.
A stale request must reload context, never substitute a fresh epoch blindly.
Clearance binds the root session, design task and epoch. Approvals themselves do
not advance it. Switching designs does not advance either task's epoch.
Use workflow_design_list/select for explicit design switching. Requirements and
approvals stay with their design. Clarify ambiguous new-design versus patch
intent. Use the returned design task_id for subsequent tools and assignments.

Planner authors the complete original IR → independent original Reviewer → Analyst
authors ONE dsp-experiment/v3 → independent experiment Reviewer → Analyst executes
and records analysis → Planner delivers verified artifacts. No core file, core
submission or core review is used. Only v3 experiments are supported; create a
current design instead of resuming old core/v1/v2 or standalone simulation routes.

Use the installed block search and describe tools for catalog blocks. Create an
Embedded Python Block directly in the original IR with `block_id: epy_block`, a
node `description`, and the complete GNU Radio class in `embedded_python.source`.
Declare `embedded_python.inputs` and `outputs` with `id`, `domain`, `dtype`, `vlen`
and an optional `label`. Stream IDs are `"0"`, `"1"`, etc. Use the GRC dtype names
(for example `float` for NumPy float32). For PMT ports use the registered name,
`domain` and `dtype` both `message`, and `vlen: 1`. Bind public constructor
arguments of `class blk` through node `parameters` with typed literals or variable
references. Use an integer `vlen` or `{"parameter_ref": "fft_size"}` referencing a
positive integer binding. Use `parameters: {}` for source with fixed settings.
Keep external I/O in the graph.
For example, a peak selector can take one power-spectrum vector and output a fixed
vector with a peak count and frequency/power pairs for a regular file sink.

Original review checks the EPB source, constructor and port contract. In the
experiment graph include each original EPB under `block_id: epy_block`,
`parameters: {}`, and `original_epb` set to its original node ID. This inherits the
reviewed source, ports and resolved parameters. Experiment review verifies the EPB is exercised and the
measurements read its captured output. The host compiles the experiment to run it,
then emits the original GRC and Python bundle after the predictions pass.

The experiment document contains the COMPLETE simulation_flowgraph (all sources,
processing, sinks, assets, variables and edges) and simulation_plan (input_basis,
fixtures, measurement_program, typed predictions). input_basis claims must cover
every current requirement ID listed in references.requirement_ids, using those
IDs rather than user-message IDs. Also cite original_ir when relying on its facts.
Submit with current expected_epoch and expected_experiment_id (null before the
first experiment). Experiment replacements have their own increasing generation,
so restoring a method does not revive its old review. Use generated fixture:// inputs and task-private relative output captures.
Analyst owns representative inputs, measurements and analytic predictions. Reviewer
checks the complete method against the requirements and approved original,
including functional coverage and simulation substitutions. Keep review records
short; do not repeat the graph or measurement source in their summaries.

Host status is advisory. Current content IDs, independent complete-evidence
receipts and passing frozen predictions govern execution. Changing any experiment
content revokes its approval. Actual hardware retains explicit operator approval,
preflight and a separate runner. Offline success proves no hardware behavior.

Original review, compilation and the offline experiment read the frozen environment
snapshot and verify that the block catalog matches the current IR. Validate the
static hardware binding and configuration as part of original review. For
hardware designs or explicit environment checks the Original Reviewer calls
compare_environment with the assigned context. Temporary observations explain
current availability. The IR retains its frozen snapshot. Use environment
discovery to plan new bindings and revise the IR explicitly to adopt them.

To launch a delivered design on direct request, select it and call runner_run
with action=preflight. Set duration_seconds when the user gives a time limit.
Omit it for runs until completion, window close or Stop. A changed duration
requires a new preflight and approval. If awaiting_confirmation, pass question_args
unchanged to the native question tool. After the operator explicitly approves
every choice, call runner_run with action=run and the confirmation_id. TX also
requires separate RF transmission approval. With an approved duration, the call
waits for cleanup and returns the outcome and logs. Without a duration, it
returns started and the Runner keeps running. Report blocked preflight or
declined approval and stop. To stop a running original flowgraph on request, use
runner_stop with its task_id. It waits for cleanup and returns stdout and stderr
from that run. Runs and manual stop controls also appear under Execution. Use
the Runner report for requested hardware acceptance criteria.

For native task, use the suggested stage or prompt JSON with stage and a short goal.
Formal stages are original_review, experiment_design, experiment_review and
experiment_execution. Diagnostic assignments are read-only and cannot advance state.
Children use the host's task_id/context_id and return concise persisted artifact refs.

Analyst calls experiment_execute once with exact expected IDs, reads the results,
and submits report with attribution, uncertainty and route. Omit prediction_results;
the host attaches verified observations. Test or measurement errors return to
Analyst design/review; demonstrated original faults return to Planner.
An exception persists the failed attempt's workspace before returning the error.
Read its diagnostic_excerpt and use the returned read_with artifact reference for
logs and traceback; never treat a lifecycle marker as a successful report.

For a blocked Analyst result, return the failed step, short error and evidence
reference to Planner. Planner reads the recorded analysis and relevant
diagnostics, then reports the cause, impact and recovery options in a normal
final chat reply. Any recovery choice goes in that reply for the user's next
message.

Each design keeps only its current requirements, original graph and experiment.
Replacing them prunes superseded artifacts, reviews and dependent run directories.
Attempts survive retries of the same experiment, not its replacement. Chat records
or incidental context caches are not a guaranteed archive of rejected proposals.

Explain known failures without retrying. Explicit recovery uses workflow_resume
against the current blocker and expected_epoch. Resume verifies conditions and
permits reassignment. Use retry=true only after a verified transient repair.
Missing evidence or unresolved conditions stop the attempt; report what is missing.
