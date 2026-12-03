import asyncio
import copy
import json

from gnu_radio_artifacts.attempts import attempt_directory
from gnu_radio_dsp_experiment import DspExperimentWorkflow
from gnu_radio_flowgraph_ir import FlowgraphIrRecorder
from gnu_radio_flowgraph_ir.current import read_active_ir, task_state_lock
from gnu_radio_flowgraph_ir.embedded import EPB_ID
from gnu_radio_review.context import ReviewContextBuilder
from gnu_radio_review.designs import DesignStore, conversation_state
from gnu_radio_review.hardware import classify_hardware_issues, hardware_review_issues
from gnu_radio_review.stages import release_ready
from gnu_radio_review.store import ReviewArtifactStore
from gnu_radio_review.task_spec import TaskSpecStore
from gnu_radio_validation import validated

from .activity import ActivityEvidence, message_activity
from .errors import WebError
from .presentation import PresentationCache
from .recorded import results as recorded_results

TEMPLATES = [
    {
        "id": "blank",
        "title": "New conversation",
        "description": "Ask a question or explore an idea",
        "prompt": "",
    },
    {
        "id": "tone",
        "title": "Tone amplitude",
        "description": "Finite cosine → gain → file capture",
        "prompt": "Design an offline finite float32 cosine source at 48 kHz, 1 kHz frequency, amplitude 0.5, multiply by gain 2, and capture float32 output. Validate 4096 samples with a generated real cosine fixture. The original may use an analog signal source plus head to bound samples. No hardware or GUI. Use a known-input core experiment and deliver full GRC/Python.",
    },
    {
        "id": "iq",
        "title": "IQ magnitude",
        "description": "Complex samples → magnitude → file",
        "prompt": "Design a finite offline complex exponential at 48 kHz, 1 kHz, amplitude 0.5, convert complex to magnitude and capture float32. Validate 4096 samples with a generated complex exponential fixture. No hardware or GUI. Obtain independent original-design and complete-experiment reviews and deliver GRC/Python.",
    },
    {
        "id": "sdr",
        "title": "SDR design",
        "description": "Use the environment scan to select an SDR",
        "prompt": "Check the latest environment scan for a compatible SDR. If available, ask for missing RF signal requirements and design a receive flowgraph. If no device is present, report blocked; do not substitute offline simulation for the hardware gate.",
    },
]
STAGES = [
    "task_spec",
    "original_ir",
    "original_review",
    "experiment",
    "experiment_review",
    "simulation",
    "delivery",
]
# Evidence left behind when current pointers are invalidated. Empty fixture or
# attempt directories do not establish that a stage ever produced a result.
STAGE_EVIDENCE = {
    "original_review": ("reviews/dsp-review-*.json",),
    "experiment": ("experiment-epoch.json",),
    "experiment_review": ("dsp-experiments/*/reviews/dsp-experiment-review-*.json",),
    "simulation": (
        "dsp-experiments/*/simulation/report.json",
        "dsp-experiments/*/simulation/attempts/*/report.json",
    ),
    "delivery": ("dsp-experiments/*/delivery.json",),
}


class Tasks:
    def __init__(self, settings, repository, artifacts, graph, bridge, events):
        (
            self.settings,
            self.repository,
            self.artifacts,
            self.graph,
            self.bridge,
            self.events,
        ) = settings, repository, artifacts, graph, bridge, events
        self.signatures = {}
        self.snapshots = {}
        self.presentation = PresentationCache(repository)
        self.runtime_running = set()
        self.final_running = set()
        self.locks = {}
        self.activity_evidence = ActivityEvidence(artifacts)
        self.repository.on_activity = lambda task, project: self.events.publish(
            task, "project_updated", project=project
        )

    def reconcile_artifacts(self, task_id):
        self.repository.reconcile_activity(
            task_id, self.activity_evidence.collect(task_id)
        )

    def project(self, task_id):
        self.artifacts.state(task_id)
        project = self.repository.get(task_id)
        metadata = self.artifacts.state(task_id) / "design.json"
        if project is None and metadata.exists():
            design = json.loads(metadata.read_text())
            owner = self.repository.get(design["conversation_id"])
            if owner:
                DesignStore(self.settings.runs / design["conversation_id"]).state(
                    task_id
                )
                project = {
                    **owner,
                    "task_id": task_id,
                    "title": design["title"],
                    "conversation_title": owner["title"],
                    "conversation_id": design["conversation_id"],
                }
                self.events.link_design(design["conversation_id"], task_id)
        if project is None:
            raise WebError("PROJECT_MISSING", "Project not found", 404)
        return project

    def discover(self):
        if not self.settings.runs.exists():
            return
        for state in self.settings.runs.glob("task-*"):
            if (
                state.is_symlink()
                or (state / "design.json").exists()
                or self.repository.get(state.name)
                or self.repository.hidden(state.name)
            ):
                continue
            try:
                spec = TaskSpecStore().load(state)
                self.repository.register(
                    state.name,
                    spec["source_session_id"],
                    spec["messages"][0]["text"][:80],
                    historical=True,
                )
                self.reconcile_artifacts(state.name)
            except (OSError, ValueError, WebError):
                continue

    async def create(self, request):
        if request.template and request.template not in {t["id"] for t in TEMPLATES}:
            raise WebError("UNKNOWN_TEMPLATE", "Unknown template")
        title = (request.title or "").strip() or None
        session = await self.bridge.create(title)
        task_id = TaskSpecStore.task_id_for_session(session["id"])
        self.repository.register(
            task_id,
            session["id"],
            title or "New conversation",
            auto_title=title is None,
        )
        if request.prompt.strip():
            await self.message(task_id, request.prompt)
        return {"task_id": task_id}

    async def message(self, task_id, text):
        if not text.strip():
            raise WebError("EMPTY_MESSAGE", "Enter a message")
        project = self.project(task_id)
        async with self.locks.setdefault(
            project.get("conversation_id", task_id), asyncio.Lock()
        ):
            if await self.bridge.busy(task_id, project["session_id"]) or (
                task_id in self.runtime_running and task_id not in self.final_running
            ):
                raise WebError(
                    "TASK_BUSY", "Wait for this task's current execution to finish", 409
                )
            if project.get("conversation_id"):
                store = DesignStore(self.settings.runs / project["conversation_id"])
                active = store.catalog()["active_design_id"]
                if active != task_id:
                    store.select(task_id, active)
            captured = await self.bridge.capture(project["session_id"], text)
            TaskSpecStore().conversation(self.artifacts.state(task_id))
            records = message_activity((captured or {}).get("info", {}))
            if records:
                self.repository.reconcile_activity(task_id, records)
            else:
                self.repository.activity(
                    task_id,
                    "user-message",
                    event_key=f"user-message:{TaskSpecStore().conversation(self.artifacts.state(task_id))['messages'][-1]['message_id']}",
                )
            self.events.publish(task_id, "conversation_updated", invalidated=False)
            await self.bridge.continue_task(
                task_id, project["session_id"], message_turn=True
            )

    async def continue_task(self, task_id, *, review_only=False):
        async with self.locks.setdefault(task_id, asyncio.Lock()):
            project = self.project(task_id)
            if task_id in self.runtime_running:
                raise WebError("TASK_BUSY", "Task execution is running", 409)
            await self.bridge.continue_task(
                task_id, project["session_id"], review_only=review_only
            )
            self.repository.activity(task_id, "agent-continued")

    async def stop_agent(self, task_id):
        async with self.locks.setdefault(task_id, asyncio.Lock()):
            project = self.project(task_id)
            result = await self.bridge.stop(task_id, project["session_id"])
            self.repository.activity(task_id, "agent-stopped")
            return result

    def workflow(self, task_id, **kwargs):
        return DspExperimentWorkflow(
            self.artifacts.state(task_id),
            task_id,
            self.settings.index,
            self.settings.environment,
            **kwargs,
        )

    def conversation_snapshot(self, conversation_id):
        """Use the selected design for the conversation's dashboard status."""
        catalog = DesignStore(self.artifacts.state(conversation_id)).catalog()
        design_id = catalog.get("active_design_id")
        if design_id is None:
            return self.snapshot(conversation_id)
        if not isinstance(design_id, str):
            raise ValueError("Invalid active design ID")
        if self.project(design_id).get("conversation_id") != conversation_id:
            raise ValueError("Active design does not belong to this conversation")
        return self.snapshot(design_id)

    def snapshot(self, task_id):
        """Presentation never waits for a compiler or simulation to release its lock.

        Cached views do not authorize anything; all mutations and execution
        requests retain their existing locked validation of current evidence.
        """
        project = self.project(task_id)
        try:
            with task_state_lock(self.artifacts.state(task_id), blocking=False):
                owner = project.get("conversation_id", task_id)
                live = {
                    "agent": {
                        key: self.bridge.statuses.get(key, "idle")
                        for key in {owner, task_id}
                    },
                    "error": self.bridge.errors.get(task_id)
                    or self.bridge.errors.get(owner),
                    "tools": getattr(self.bridge, "active_tools", {}).get(task_id, {}),
                    "stages": getattr(self.bridge, "active_stages", {}).get(
                        task_id, {}
                    ),
                    "running": task_id in self.runtime_running,
                    "final": task_id in self.final_running,
                }
                result = self.presentation.get(
                    task_id,
                    self.artifacts.state(task_id),
                    live,
                    lambda: self._snapshot_locked(task_id),
                )
                result["project"] = project
                result["layout"] = (
                    self.repository.layout(
                        task_id, result["active_ir"]["flowgraph_ir_id"]
                    )
                    if result["active_ir"]
                    else None
                )
                result["agent_available"] = getattr(self.bridge, "available", True)
                if result["agent_available"] is False:
                    result.update(agent_running=False, agent_status="offline")
                result["snapshot_loading"] = False
                result["designs"] = DesignStore(
                    conversation_state(self.artifacts.state(task_id))
                ).catalog()
                result["snapshot_stale"] = False
                self.snapshots[task_id] = copy.deepcopy(result)
                return result
        except BlockingIOError:
            result = copy.deepcopy(self.snapshots.get(task_id))
            if result is None:
                cached = self.presentation.last(task_id)
                result = copy.deepcopy(cached["snapshot"]) if cached else None
            if result is None:
                result = {
                    "snapshot_loading": True,
                    "project": project,
                    "active_ir": None,
                    "ir": None,
                    "task_spec": None,
                    "stages": {
                        s: {"status": "pending", "artifact_id": None} for s in STAGES
                    },
                    "validation": {
                        "schema": "pending",
                        "semantic": "pending",
                        "errors": [],
                    },
                    "hardware": {"status": "pending", "issues": []},
                    "integrity_error": None,
                    "agent_error": None,
                    "simulation": None,
                    "simulation_log": None,
                    "delivery": None,
                    "context": None,
                    "analysis": None,
                    "layout": None,
                    "runtime_mode": "host_direct",
                }
            result["designs"] = DesignStore(
                conversation_state(self.artifacts.state(task_id))
            ).catalog()
            agent = self.bridge.statuses.get(
                project.get("conversation_id", task_id),
                self.bridge.statuses.get(task_id, "idle"),
            )
            result.update(
                project=project,
                status="running",
                snapshot_stale=True,
                agent_available=getattr(self.bridge, "available", True),
                agent_status=agent,
                agent_running=agent in {"running", "stopping"},
                runtime_running=task_id in self.runtime_running,
                flowgraph_running=task_id in self.final_running,
            )
            return result

    @validated
    def _snapshot_locked(self, task_id):
        project = self.project(task_id)
        state = self.artifacts.state(task_id)
        active = read_active_ir(state)
        ir = self.artifacts.optional(task_id, "flowgraph-ir.json")
        spec = (
            TaskSpecStore().load(state) if (state / "task-spec.json").exists() else None
        )
        validation = (
            self.graph.validate(ir)
            if ir
            else {"schema": "pending", "semantic": "pending", "errors": []}
        )
        stages = {s: {"status": "pending", "artifact_id": None} for s in STAGES}
        stages["task_spec"] = {
            "status": "passed" if spec else "pending",
            "artifact_id": spec["task_spec_id"] if spec else None,
        }
        stages["original_ir"] = {
            "status": "passed" if ir else "pending",
            "artifact_id": active["flowgraph_ir_id"] if active else None,
        }
        owner = project.get("conversation_id")
        if (
            not ir
            and owner
            and DesignStore(self.artifacts.state(owner)).catalog()["active_design_id"]
            == task_id
        ):
            phase = self.bridge.statuses.get(
                owner, self.bridge.statuses.get(task_id, "idle")
            )
            stages["original_ir"]["status"] = (
                "blocked"
                if phase == "blocked"
                or self.bridge.errors.get(task_id)
                or self.bridge.errors.get(owner)
                else "running"
                if phase in {"running", "stopping"}
                else "stopped"
                if phase == "stopped"
                else "pending"
            )
        issues, integrity, simulation, delivery, context, analysis = (
            [],
            None,
            None,
            None,
            None,
            None,
        )
        simulation_log = None
        if ir:
            try:
                index, environment = self.graph.facts(ir)
            except (OSError, ValueError) as error:
                integrity = str(error)
                index, environment = {"blocks": []}, {}

            if validation["schema"] != "passed" or validation["semantic"] != "passed":
                integrity = "; ".join(e["message"] for e in validation["errors"])
            known = {b["id"] for b in index["blocks"]} | {EPB_ID}
            if environment and all(n["block_id"] in known for n in ir["nodes"]):
                issues = hardware_review_issues(ir, index, environment)
            # Current evidence below overrides this fallback. An IR edit alone
            # cannot invalidate a stage that has never produced any evidence.
            for stage, patterns in STAGE_EVIDENCE.items():
                if any(
                    path.is_file()
                    for pattern in patterns
                    for path in state.glob(pattern)
                ):
                    stages[stage]["status"] = "invalidated"
            pointers = [
                ("original_review", "dsp-review.json", "artifact", "review_id"),
                ("experiment", "dsp-experiment.json", "artifact", "experiment_id"),
                (
                    "experiment_review",
                    "dsp-experiment-review.json",
                    None,
                    "review_id",
                ),
            ]
            for stage, filename, wrapper, key in pointers:
                artifact = self.artifacts.optional(task_id, filename)
                if artifact:
                    content = artifact.get("document", artifact)
                    if stage in {"experiment", "experiment_review"} and content.get("flowgraph_ir_id") != active["flowgraph_ir_id"]:
                        stages[stage] = {"status": "retained", "artifact_id": artifact.get(wrapper, artifact).get(key) if wrapper else artifact.get(key)}
                        continue
                    verdict = content.get("verdict")
                    status = (
                        "approved"
                        if verdict in {"approved", "plausible"}
                        else "blocked"
                        if verdict == "blocked"
                        else "rejected"
                        if verdict
                        else "passed"
                    )
                    stages[stage] = {
                        "status": status,
                        "artifact_id": artifact.get(wrapper, artifact).get(key)
                        if wrapper
                        else artifact.get(key),
                    }
            retained = self.artifacts.optional(task_id, "dsp-experiment.json")
            if retained and retained.get("document", {}).get("flowgraph_ir_id", active["flowgraph_ir_id"]) != active["flowgraph_ir_id"] and stages["simulation"]["status"] == "invalidated":
                stages["simulation"]["status"] = "retained"
            current_review = self.artifacts.optional(task_id, "dsp-review.json")
            if current_review:
                try:
                    evidence = ReviewContextBuilder().build(
                        ir, index, environment, spec, active
                    )
                    verified = ReviewArtifactStore(
                        state / "dsp-review.json", state / "reviews"
                    ).find_for_state(
                        evidence["review_state_id"],
                        active["flowgraph_ir_id"],
                        index["snapshot_id"],
                        environment["snapshot_id"],
                    )
                    if verified is None or verified[0] != current_review:
                        raise ValueError(
                            "Original review is not bound to current task evidence"
                        )
                    identity = FlowgraphIrRecorder.content_id(
                        current_review, "dsp-review"
                    )
                    if (
                        self.artifacts.object(task_id, f"reviews/{identity}.json")
                        != current_review
                    ):
                        raise ValueError(
                            "Original review differs from immutable history"
                        )
                except (ValueError, OSError, KeyError, WebError) as error:
                    integrity = str(error)
                    stages["original_review"]["status"] = "blocked"
            if (state / "reviewer-clearance.json").exists():
                try:
                    recorded = recorded_results(self.workflow(task_id))
                    context = recorded["context"]
                    simulation, delivery, analysis = (
                        recorded[k] for k in ("simulation", "delivery", "analysis")
                    )
                    if simulation:
                        base = experiment_path(simulation["experiment_id"])
                        simulation_log = self.artifacts.read(
                            task_id,
                            str(
                                attempt_directory(
                                    state / base / "simulation", simulation
                                ).relative_to(state)
                                / "runtime.log"
                            ),
                        )["content"]
                        stages["simulation"] = {
                            "status": "passed"
                            if simulation["outcome"] == "passed"
                            else "failed",
                            "artifact_id": simulation["report_id"],
                        }
                    exp_artifact = (context.get("experiment") or {}).get("artifact", {}) if context else {}
                    approved_method = exp_artifact.get("approved_method")
                    execution_source = exp_artifact.get("execution_source")
                    if isinstance(approved_method, dict) and approved_method.get("mode") == "reuse":
                        for name in ("experiment", "experiment_review", "simulation"):
                            stages[name]["status"] = "reused"
                    elif isinstance(approved_method, dict) and approved_method.get("mode") == "rerun_method":
                        for name in ("experiment", "experiment_review"):
                            stages[name]["status"] = "reused"
                    elif context and context.get("retained_experiment_id"):
                        for name in ("experiment", "experiment_review", "simulation"):
                            if stages[name]["status"] != "pending":
                                stages[name]["status"] = "retained"
                    elif execution_source and simulation:
                        stages["simulation"]["status"] = "reused" if simulation["outcome"] == "passed" else "failed"
                    if delivery:
                        stages["delivery"] = {
                            "status": "passed"
                            if release_ready(delivery, analysis)
                            else "pending",
                            "artifact_id": delivery["compile_report_id"],
                        }
                except (ValueError, OSError, KeyError) as error:
                    integrity = str(error)
            if issues:
                stages["original_ir"]["status"] = (
                    "blocked"
                    if classify_hardware_issues(issues) == "blocked"
                    else "rejected"
                )
        if task_id in self.runtime_running and task_id not in self.final_running:
            stages["simulation"]["status"] = "running"
        for tool in getattr(self.bridge, "active_tools", {}).get(task_id, {}).values():
            if "experiment_run" in tool or "experiment_execute" in tool:
                stages["simulation"]["status"] = "running"
            if "experiment_finalize" in tool:
                stages["delivery"]["status"] = "running"
        if self.bridge.statuses.get(task_id) == "running":
            for stage in (
                getattr(self.bridge, "active_stages", {}).get(task_id, {}).values()
            ):
                key = {"experiment_design": "experiment"}.get(stage, stage)
                if key in stages:
                    stages[key]["status"] = "running"
        hardware_status = classify_hardware_issues(issues) if ir else "pending"
        statuses = {stage["status"] for stage in stages.values()}
        agent_status = self.bridge.statuses.get(
            project.get("conversation_id", task_id),
            self.bridge.statuses.get(task_id, "idle"),
        )
        hard_blocked = (
            hardware_status == "blocked"
            or integrity
            or "blocked" in statuses
            or self.bridge.errors.get(task_id)
            or (analysis and analysis["document"]["route"] == "blocked")
        )
        status = (
            "completed"
            if release_ready(delivery, analysis) and not integrity and not issues
            else "blocked"
            if hard_blocked
            else "running"
            if agent_status in {"running", "stopping"}
            or task_id in self.runtime_running
            else "stopped"
            if agent_status == "stopped"
            else "rejected"
            if "rejected" in statuses
            else "failed"
            if "failed" in statuses
            else "pending"
        )
        return {
            "project": project,
            "status": status,
            "agent_running": agent_status in {"running", "stopping"},
            "agent_status": agent_status,
            "runtime_running": task_id in self.runtime_running,
            "flowgraph_running": task_id in self.final_running,
            "active_ir": active,
            "ir": ir,
            "artifact_diagnostics": self.activity_evidence.diagnostics.get(task_id, []),
            "task_spec": spec,
            "stages": stages,
            "validation": validation,
            "hardware": {
                "status": hardware_status,
                "issues": issues,
            },
            "integrity_error": integrity,
            "agent_error": self.bridge.errors.get(task_id),
            "simulation": simulation,
            "simulation_log": simulation_log,
            "delivery": delivery,
            "context": context,
            "analysis": analysis,
            "layout": self.repository.layout(task_id, active["flowgraph_ir_id"])
            if active
            else None,
            "runtime_mode": "host_direct",
        }

    async def refresh(self, task_id):
        try:
            snapshot = await asyncio.to_thread(self.conversation_snapshot, task_id)
            signature = json.dumps(
                {
                    k: snapshot[k]
                    for k in (
                        "project",
                        "active_ir",
                        "stages",
                        "status",
                        "agent_running",
                        "agent_status",
                        "runtime_running",
                        "flowgraph_running",
                        "hardware",
                        "integrity_error",
                    )
                },
                sort_keys=True,
            )
            if self.signatures.get(task_id) != signature:
                self.signatures[task_id] = signature
                self.events.publish(task_id, "state_updated", state=snapshot)
                if snapshot["active_ir"]:
                    self.events.publish(
                        task_id, "ir_updated", active_ir=snapshot["active_ir"]
                    )
                for stage, event in [
                    ("experiment", "experiment_generated"),
                    ("simulation", "simulation_result"),
                    ("delivery", "delivery_ready"),
                ]:
                    if snapshot["stages"][stage]["status"] in {"passed", "failed"}:
                        self.events.publish(
                            task_id, event, stage=snapshot["stages"][stage]
                        )
        except (OSError, ValueError, WebError) as error:
            self.events.publish(task_id, "blocked", error=str(error))


def experiment_path(experiment_id):
    from pathlib import Path

    return Path("dsp-experiments") / experiment_id
