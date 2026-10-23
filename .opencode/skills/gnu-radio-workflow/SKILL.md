---
name: gnu-radio-workflow
description: Organize GNU Radio design, independent review, DSP experiments, explanations, requirement changes and blocked-task recovery inside this project's OpenCode host.
---

Use trusted TaskSpec for effective requirements and conversation for user intent.
Read `gnu-radio-workflow_status` or task context when current evidence is needed.
Status and recommended stages are advice; only backend checks grant permission.

## Interpret the current request

Use the full conversation, including question context and negation. Do not classify
intent by keywords. Explain a known report or progress directly; delegate a bounded
investigation when it needs Analyst or Reviewer expertise. "Why did it fail?" and
"Do not change the sample rate, just explain" require explanation without retry.

"Continue", "retry", and "the environment is fixed" are recovery/control requests.
Call `gnu-radio-workflow_resume` against the current block ID, inspect the actual
checks and stop if blocked. A resumable result allows delegation; it grants no
execution permission. Use retry=true only for the verified transient failure.

A change to goals, metrics, input, interfaces or design constraints requires
`gnu-radio-workflow_update_requirements` **before** redesign or execution. This
also applies to "continue, but change sample rate to 96 kHz". Read the current
TaskSpec ID and trusted conversation references; send expected_task_spec_id,
source_message_ids and/or source_answer_refs (message_id:call_id). Never copy or
invent user prose. Mark superseded_sources when an entire earlier requirement
source is retired; for a partial correction retain its other requirements and
apply the later correction. A clarification such as "center frequency is 433 MHz"
belongs to requirements if it answers a design question. "Yes, retry now" is
control information. Clarify ambiguous design changes before proceeding.

Conversation capture never changes requirements or approvals. The first request
initializes TaskSpec. Existing v1/v2 specs remain the migration baseline. Record
only material changes; identical trusted sources are idempotent.

## Default work and responsibilities

Planner authors the complete original IR → independent Reviewer reviews original
→ Analyst selects the exact core **and designs the complete experiment in the same
assignment** → independent Reviewer reviews complete experiment → Analyst executes,
attributes failures and records release → Planner delivers verified artifacts.
A separate core review is optional, chosen for complexity or cost.

Planner owns intent, questions, requirement updates and original design. Analyst
owns core selection, representative fixtures, boundary adapters, measurement code,
frozen predictions, execution and attribution. Reviewer independently challenges
the assigned evidence; Planner and Analyst never approve themselves.

Native `task` accepts a one-sentence goal for the suggested formal stage. To choose
another stage explicitly, encode prompt as `{"stage":"experiment_design","goal":"Design a complete experiment"}`.
Use subagent_type=simulation-analyst for design/execution, dsp-reviewer for review.
Supported formal stages: original_review, core_selection (optional), core_review
(optional), experiment_design, experiment_review, experiment_execution. For an
investigation use `{"stage":"diagnostic","goal":"Explain the recorded compiler failure"}`.
Diagnostic children are read-only, may return conclusions and never advance state.
The host generates task IDs, contexts and immutable references. Child prose is not
a formal artifact. A formal child without its persisted result is incomplete.

## Review, execution and delivery

Original review compares effective requirements, algorithms, parameters,
connections, interfaces and required environment/hardware bindings.
Complete experiment review covers core functional coverage, exact original
projection, internal edges and crossing boundaries; adapters, representative
input, measurement code and precommitted predictions/tolerances; what a passing
experiment supports and what remains unproven. Reuse established original-review
facts; investigate new contradictions. New experiments use dsp-experiment/v2 with
core_review_id=null unless an optional core review is explicitly referenced.

Backend checks current versions, exact projection, immutable artifacts/hashes,
independent full-evidence review and execution results. Core changes revoke the
experiment review. Unreviewed/stale experiments cannot run. Dispatch success,
resume success and readable historical reports do not authorize execution.

Analyst calls experiment_execute once, reads evidence and submits analysis. It
may omit automatically determined compile/simulation IDs; explicit IDs must match.
Release needs passing frozen predictions, current approvals, original compilation
and the Analyst's verified release. Offline DSP success proves no SDR reception,
GUI display or audible output. Actual hardware keeps its existing explicit
operator approval, preflight and runner; this skill never supplies that approval.

## Failures and recovery

Analyst first checks its projection, adapters, signal assumptions, measurement and
prediction derivation. Revise these through a new experiment/review; route proven
original faults to Planner with evidence. Never edit predictions to force retry.
Persist blocked with blockage.reason_code (execution_environment, evidence or
user_input), reason and conditions. Mechanical conditions use executable/file
(with optional sha256); external facts use user_fact and need trusted user evidence
plus independent review. Do not accept Analyst's assertion as proof of repair.

Resume checks the current blocker and requirement/IR/experiment identities, no
active execution, actual conditions and approval dependencies, preserving history.
Unchanged design/evidence can return to Analyst execution; changed dependencies
return to the earliest affected review. Old blockers without structured conditions
require fresh user evidence and re-review. An unresolved blocker ends the attempt;
never retry indefinitely. Report the exact missing condition and evidence needed.
