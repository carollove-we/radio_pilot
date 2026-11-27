"""Bind a Planner execution request to a fresh native OpenCode question answer."""

from dataclasses import dataclass
import time
from uuid import uuid4

from gnu_radio_flowgraph_ir.current import task_state_lock
from gnu_radio_execution.lifecycle import waiting_policy
from gnu_radio_review.designs import DesignStore, conversation_state
from gnu_radio_review.planner_stage import stage_context

from .errors import WebError
from .models import FinalExecute, HardwareApproval, HardwareRun
from .runtime import GraphRun

PLANNER = "gnu-radio-block-planner"
CONFIRMATION_TTL = 24 * 60 * 60


@dataclass(frozen=True)
class PendingRun:
    task_id: str
    turn_id: str
    confirmation_id: str
    target: FinalExecute
    expires_at: float
    questions: list[dict]
    preflight_id: str | None
    plan: dict
    preflight_expires_at: float | None = None
    wait_policy: str = "auto"


@dataclass(frozen=True)
class WaitingRun:
    run: GraphRun
    duration_seconds: float | None


def _question(header, text, approval, description):
    return {
        "header": header,
        "question": text,
        "options": [
            {"label": approval, "description": description},
            {"label": "Cancel", "description": "Keep the flowgraph stopped."},
        ],
    }


class PlannerRun:
    def __init__(self, runtime, spawn):
        self.runtime, self.spawn = runtime, spawn
        self.pending: dict[str, PendingRun] = {}

    def present_questions(self, session, questions):
        pending = self.pending.get(session)
        if pending is None:
            return questions
        # OpenCode's native question wire omits the choice-only flag.
        return [
            {
                **request,
                "questions": [
                    {**question, "custom": False} for question in pending.questions
                ],
            }
            if request["questions"] == pending.questions
            else request
            for request in questions
        ]

    async def handle(self, task_id, request):
        tasks = self.runtime.tasks
        project = tasks.project(task_id)
        session = request.session_id
        if project["session_id"] != session:
            raise WebError(
                "RUN_SESSION_MISMATCH",
                "Run must belong to the Planner's conversation",
                403,
            )
        state = tasks.artifacts.state(task_id)
        catalog = DesignStore(conversation_state(state)).catalog()
        if request.action in {"preflight", "run"} and task_id != (
            catalog["active_design_id"] or catalog["conversation_id"]
        ):
            raise ValueError("Select the design before asking to run it")
        if request.action in {"preflight", "run"}:
            await self.runtime.hardware_idle(task_id, from_planner=True)
        if not await tasks.bridge.busy(catalog["conversation_id"], session):
            raise WebError(
                "PLANNER_IDLE", "Run requests require an active Planner turn", 409
            )
        messages = await tasks.bridge.messages(session)
        users = [item["info"] for item in messages if item["info"]["role"] == "user"]
        turn = max(
            users, key=lambda info: (info["time"]["created"], info["id"]), default={}
        )
        if turn.get("agent") != PLANNER:
            raise WebError(
                "PLANNER_REQUIRED", "Run requests require a Planner turn", 403
            )

        if request.action in {"stop", "get"}:
            if {
                "confirmation_id",
                "duration_seconds",
                "wait_policy",
                "completion_policy",
            } & request.model_fields_set:
                raise ValueError("Query/Stop only accepts task, session and run ID")
            if request.action == "get":
                return await self.runtime.get_run(task_id, request.run_id)
            if request.run_id is None:
                raise ValueError("Stop requires the run_id returned by Run or Get")
            return await self.runtime.stop_with_logs(task_id, request.run_id)

        if request.run_id is not None:
            raise ValueError("Run IDs are assigned by Runner")
        if request.action == "preflight":
            if request.confirmation_id is not None:
                raise ValueError("Preflight generates a new confirmation ID")
            now = time.time()
            self.pending = {
                key: run
                for key, run in self.pending.items()
                if run.expires_at > now and key != session
            }
            return await self.prepare(
                task_id,
                session,
                turn["id"],
                project["title"],
                state,
                request.duration_seconds,
                request.wait_policy,
                request.completion_policy,
            )
        if {
            "duration_seconds",
            "wait_policy",
            "completion_policy",
        } & request.model_fields_set:
            raise ValueError(
                "Set duration and lifecycle policies during preflight and confirm that preflight"
            )
        return await self.start(
            task_id, session, turn["id"], request.confirmation_id, messages
        )

    async def prepare(
        self,
        task_id,
        session,
        turn_id,
        title,
        state,
        duration_seconds,
        wait_policy="auto",
        completion_policy="auto",
    ):
        def check_delivery():
            with task_state_lock(state):
                stage = stage_context(state)
                refs = stage["artifact_refs"]
                if not all(
                    refs.get(key)
                    for key in (
                        "flowgraph_ir_id",
                        "experiment_id",
                        "experiment_review_id",
                    )
                ):
                    raise ValueError(
                        "Run requires a delivered design and its approved experiment"
                    )
                target = FinalExecute(
                    expected_epoch=(stage["task_binding"] or {}).get("epoch"),
                    base_ir_id=refs["flowgraph_ir_id"],
                    experiment_id=refs["experiment_id"],
                    review_id=refs["experiment_review_id"],
                    duration_seconds=duration_seconds,
                    completion_policy=completion_policy,
                )
                executor = self.runtime.final_executor(task_id, target)
                context = executor.prepare_delivery()
                return target, context["hardware"], executor.run_plan(context)

        target, hardware, plan = await self.runtime.validate(check_delivery)
        wait_policy = waiting_policy(plan, duration_seconds, wait_policy)
        scope = {
            "task_id": task_id,
            "epoch": target.expected_epoch,
            "flowgraph_ir_id": target.base_ir_id,
            "experiment_id": target.experiment_id,
            **plan,
        }
        preflight_id, transmit = None, False
        expires_at = time.time() + CONFIRMATION_TTL
        preflight_expires_at = None
        mode = "hardware" if hardware else "software"
        if hardware:
            report = await self.runtime.preflight(task_id, target, from_planner=True)
            preflight_id = report["preflight_id"]
            if not report["passed"]:
                return {
                    "status": "blocked",
                    "mode": mode,
                    "preflight_id": preflight_id,
                    "duration_seconds": duration_seconds,
                    "preflight": scope,
                    "failed_checks": [
                        check["name"]
                        for check in report["checks"]
                        if check["status"] != "passed"
                    ],
                }
            transmit, preflight_expires_at = report["contains_tx"], report["expires_at"]
        confirmation_id = "run-" + uuid4().hex
        subject = f"“{title}” ({task_id}, IR {target.base_ir_id})"
        limit = (
            f"for up to {duration_seconds} seconds"
            if duration_seconds is not None
            else "until completion, window close or Stop"
        )
        output_notice = (
            "; ".join(
                item["path"]
                + " ("
                + (
                    ", ".join(writer["mode"] for writer in item["writers"])
                    or "graph_defined"
                )
                + ")"
                for item in plan.get("outputs", [])
            )
            or "no file outputs"
        )
        questions = [
            _question(
                "Run flowgraph",
                f"Start the {mode} flowgraph {subject} {limit}? Waiting: {wait_policy}; completion: {plan['completion_policy']}. Outputs written directly: {output_notice}. The previous run logs/report will be replaced. Confirmation {confirmation_id}.",
                "Approve run",
                f"Launch this {mode} flowgraph on the host.",
            )
        ]
        if transmit:
            questions.append(
                _question(
                    "RF transmission",
                    f"Authorize RF transmission from {subject} {limit}? Confirmation {confirmation_id}.",
                    "Approve RF transmit",
                    "Allow transmission using the configuration in this preflight.",
                )
            )
        self.pending[session] = PendingRun(
            task_id,
            turn_id,
            confirmation_id,
            target,
            expires_at,
            questions,
            preflight_id,
            plan,
            preflight_expires_at,
            wait_policy,
        )
        return {
            "status": "awaiting_confirmation",
            "wait_policy": wait_policy,
            "lifecycle": plan["lifecycle"],
            "completion_policy": plan["completion_policy"],
            "mode": mode,
            "preflight_id": preflight_id,
            "duration_seconds": duration_seconds,
            "preflight": scope,
            "confirmation_id": confirmation_id,
            "confirmation_expires_at": expires_at,
            "preflight_expires_at": preflight_expires_at,
            "question_args": {"questions": questions},
        }

    async def start(self, task_id, session, turn_id, confirmation_id, messages):
        pending = self.pending.get(session)
        if (
            pending is None
            or pending.task_id != task_id
            or pending.turn_id != turn_id
            or pending.confirmation_id != confirmation_id
            or time.time() >= pending.expires_at
        ):
            raise ValueError(
                "Run confirmation is absent, expired or stale; request a new preflight"
            )
        question_states = [
            part["state"]
            for item in messages
            if item["info"]["role"] == "assistant"
            and item["info"].get("agent") == PLANNER
            and item["info"].get("parentID") == turn_id
            for part in item["parts"]
            if part.get("type") == "tool"
            and part.get("tool") == "question"
            and part["state"].get("input", {}).get("questions") == pending.questions
        ]
        if len(question_states) != 1 or question_states[0]["status"] not in {
            "completed",
            "error",
        }:
            raise ValueError(
                "Ask the exact preflight question and wait for the operator's reply"
            )
        self.pending.pop(session)
        expected = [[question["options"][0]["label"]] for question in pending.questions]
        if (
            question_states[0]["status"] != "completed"
            or question_states[0].get("metadata", {}).get("answers") != expected
        ):
            raise WebError("RUN_DECLINED", "The operator did not approve this run", 409)

        if pending.preflight_id:
            preflight_id = pending.preflight_id
            if (
                pending.preflight_expires_at is not None
                and time.time() >= pending.preflight_expires_at
            ):

                def check_plan():
                    executor = self.runtime.final_executor(task_id, pending.target)
                    with task_state_lock(executor.state):
                        if (
                            executor.run_plan(executor.prepare_delivery())
                            != pending.plan
                        ):
                            raise ValueError(
                                "runtime files or delivery changed after confirmation"
                            )

                await self.runtime.validate(check_plan)
                fresh = await self.runtime.preflight(
                    task_id, pending.target, from_planner=True
                )
                if not fresh["passed"] or fresh["contains_tx"] != (len(expected) == 2):
                    raise ValueError(
                        "hardware preflight changed or failed after confirmation; request a new preflight"
                    )
                preflight_id = fresh["preflight_id"]
            target = pending.target.model_dump()
            approval = await self.runtime.approve_hardware(
                task_id,
                HardwareApproval(
                    **target,
                    preflight_id=preflight_id,
                    confirmed=True,
                    transmit_confirmed=len(expected) == 2,
                ),
                from_planner=True,
            )
            run = await self.runtime.start_hardware(
                task_id,
                HardwareRun(
                    **target,
                    preflight_id=preflight_id,
                    approval_id=approval["approval_id"],
                ),
                spawn=self.spawn,
                from_planner=True,
            )
        else:
            run = await self.runtime.start_final(
                task_id,
                pending.target,
                spawn=self.spawn,
                from_planner=True,
                expected_plan=pending.plan,
            )
        duration = pending.target.duration_seconds
        if pending.wait_policy == "wait":
            return WaitingRun(run, duration)
        return {
            "wait_policy": "background",
            **await self.runtime.get_run(task_id, run.run_id),
        }
