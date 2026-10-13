import asyncio
import json

from gnu_radio_dsp_experiment import DspExperimentWorkflow
from gnu_radio_flowgraph_ir import FlowgraphIrRecorder
from gnu_radio_flowgraph_ir.current import read_active_ir, task_state_lock
from gnu_radio_review.context import ReviewContextBuilder
from gnu_radio_review.hardware import hardware_review_issues
from gnu_radio_review.store import ReviewArtifactStore
from gnu_radio_review.task_spec import TaskSpecStore

from .errors import WebError

TEMPLATES = [
    {
        "id": "blank",
        "title": "New Flowgraph",
        "description": "Describe your signal processing requirement",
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
        "prompt": "Design a finite offline complex exponential at 48 kHz, 1 kHz, amplitude 0.5, convert complex to magnitude and capture float32. Validate 4096 samples with a generated complex exponential fixture. No hardware or GUI. Obtain all three independent reviews and deliver GRC/Python.",
    },
    {
        "id": "sdr",
        "title": "SDR design",
        "description": "Start with a hardware availability check",
        "prompt": "Check the latest environment scan for a compatible SDR. If available, ask for missing RF signal requirements and design a receive flowgraph. If no device is present, report blocked; do not substitute offline simulation for the hardware gate.",
    },
]
STAGES = [
    "task_spec",
    "original_ir",
    "original_review",
    "dsp_core",
    "core_review",
    "experiment",
    "experiment_review",
    "simulation",
    "delivery",
]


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
        self.runtime_running = set()
        self.final_running = set()
        self.locks = {}

    def project(self, task_id):
        self.artifacts.state(task_id)
        project = self.repository.get(task_id)
        if project is None:
            raise WebError("PROJECT_MISSING", "Project not found", 404)
        return project

    def discover(self):
        if not self.settings.runs.exists():
            return
        for state in self.settings.runs.glob("task-*"):
            if (
                state.is_symlink()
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
                )
            except (OSError, ValueError, WebError):
                continue

    async def create(self, request):
        if request.template and request.template not in {t["id"] for t in TEMPLATES}:
            raise WebError("UNKNOWN_TEMPLATE", "Unknown template")
        if not request.prompt.strip():
            raise WebError("EMPTY_PROMPT", "Enter a requirement")
        session = await self.bridge.create(request.title)
        task_id = TaskSpecStore.task_id_for_session(session["id"])
        self.repository.register(task_id, session["id"], request.title)
        await self.bridge.capture(session["id"], request.prompt)
        # Never manufacture a TaskSpec from browser-supplied IDs. Host plugin must capture it.
        TaskSpecStore().load(self.artifacts.state(task_id))
        await self.bridge.continue_task(task_id, session["id"])
        return {"task_id": task_id}

    async def message(self, task_id, text):
        async with self.locks.setdefault(task_id, asyncio.Lock()):
            project = self.project(task_id)
            if (
                await self.bridge.busy(task_id, project["session_id"])
                or task_id in self.runtime_running
            ):
                raise WebError(
                    "TASK_BUSY", "Wait for this task's current execution to finish", 409
                )
            await self.bridge.capture(project["session_id"], text)
            TaskSpecStore().load(self.artifacts.state(task_id))
            self.events.publish(task_id, "task_spec_updated", invalidated=True)
            await self.bridge.continue_task(task_id, project["session_id"])

    async def continue_task(self, task_id, *, review_only=False):
        async with self.locks.setdefault(task_id, asyncio.Lock()):
            project = self.project(task_id)
            if task_id in self.runtime_running:
                raise WebError("TASK_BUSY", "Task execution is running", 409)
            await self.bridge.continue_task(
                task_id, project["session_id"], review_only=review_only
            )

    async def stop_agent(self, task_id):
        async with self.locks.setdefault(task_id, asyncio.Lock()):
            project = self.project(task_id)
            return await self.bridge.stop(task_id, project["session_id"])

    def workflow(self, task_id, **kwargs):
        return DspExperimentWorkflow(
            self.artifacts.state(task_id),
            task_id,
            self.settings.index,
            self.settings.environment,
            **kwargs,
        )

    def snapshot(self, task_id):
        project = self.project(task_id)
        state = self.artifacts.state(task_id)
        with task_state_lock(state):
            active = read_active_ir(state)
            ir = self.artifacts.optional(task_id, "flowgraph-ir.json")
            spec = (
                TaskSpecStore().load(state)
                if (state / "task-spec.json").exists()
                else None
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
                index, environment = self.graph.facts()
                if (
                    validation["schema"] != "passed"
                    or validation["semantic"] != "passed"
                ):
                    integrity = "; ".join(e["message"] for e in validation["errors"])
                known = {b["id"] for b in index["blocks"]}
                if all(n["block_id"] in known for n in ir["nodes"]):
                    issues = hardware_review_issues(ir, index, environment)
                changed = bool(active and active["epoch"] > 1) or (
                    not (state / "dsp-review.json").exists()
                    and any((state / "reviews").glob("*.json"))
                )
                for s in STAGES[2:]:
                    if changed:
                        stages[s]["status"] = "invalidated"
                pointers = [
                    ("original_review", "dsp-review.json", "artifact", "review_id"),
                    ("dsp_core", "dsp-core.json", "artifact", "core_id"),
                    ("core_review", "dsp-core-review.json", None, "core_review_id"),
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
                        workflow = self.workflow(task_id)
                        context = workflow.context()
                        experiment = context.get("experiment")
                        if experiment:
                            base = experiment_path(
                                experiment["artifact"]["experiment_id"]
                            )
                            if (state / base / "simulation/report.json").exists():
                                simulation = workflow.run_get()
                                simulation_log = self.artifacts.read(
                                    task_id, str(base / "simulation/runtime.log")
                                )["content"]
                                stages["simulation"] = {
                                    "status": "passed"
                                    if simulation["outcome"] == "passed"
                                    else "failed",
                                    "artifact_id": simulation["report_id"],
                                }
                            if (state / base / "delivery.json").exists():
                                if simulation is None:
                                    raise ValueError(
                                        "Delivery has no current simulation report"
                                    )
                                # Read and verify existing evidence without writing artifacts.
                                workflow.run_get()
                                from gnu_radio_compile import GrcCompiler

                                compiled = GrcCompiler(
                                    state,
                                    task_id,
                                    self.settings.index,
                                    self.settings.environment,
                                ).get()
                                delivery = self.artifacts.object(
                                    task_id, str(base / "delivery.json")
                                )
                                if (
                                    delivery["flowgraph_ir_id"]
                                    != active["flowgraph_ir_id"]
                                    or delivery["compile_report_id"]
                                    != compiled["report_id"]
                                    or delivery["simulation_report_id"]
                                    != simulation["report_id"]
                                    or any(
                                        delivery.get(key) != compiled.get(key)
                                        for key in (
                                            "grc_path",
                                            "grc_sha256",
                                            "python_path",
                                            "python_sha256",
                                        )
                                    )
                                    or delivery.get("compile_outcome") != "compiled"
                                    or delivery.get("route") != "release"
                                    or delivery.get("task_id") != task_id
                                    or delivery.get("experiment_id")
                                    != experiment["artifact"]["experiment_id"]
                                    or delivery.get("experiment_review_id")
                                    != context["review"]["review_id"]
                                ):
                                    raise ValueError(
                                        "Delivery does not match verified current evidence"
                                    )
                                stages["delivery"] = {
                                    "status": "passed",
                                    "artifact_id": compiled["report_id"],
                                }
                        if (state / "dsp-analysis.json").exists():
                            analysis = workflow.analysis_get()
                    except (ValueError, OSError, KeyError) as error:
                        integrity = str(error)
                if issues:
                    stages["simulation"]["status"] = "blocked"
            if task_id in self.runtime_running and task_id not in self.final_running:
                stages["simulation"]["status"] = "running"
            for tool in (
                getattr(self.bridge, "active_tools", {}).get(task_id, {}).values()
            ):
                if "experiment_run" in tool:
                    stages["simulation"]["status"] = "running"
                if "experiment_finalize" in tool:
                    stages["delivery"]["status"] = "running"
            statuses = {stage["status"] for stage in stages.values()}
            agent_status = self.bridge.statuses.get(task_id, "idle")
            status = (
                "completed"
                if delivery and not integrity
                else "blocked"
                if issues
                or integrity
                or "blocked" in statuses
                or self.bridge.errors.get(task_id)
                or (analysis and analysis["document"]["route"] == "blocked")
                or (not ir and spec and self.bridge.statuses.get(task_id) == "idle")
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
                "active_ir": active,
                "ir": ir,
                "task_spec": spec,
                "stages": stages,
                "validation": validation,
                "hardware": {
                    "status": "blocked" if issues else "passed" if ir else "pending",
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
            snapshot = await asyncio.to_thread(self.snapshot, task_id)
            signature = json.dumps(
                {
                    k: snapshot[k]
                    for k in (
                        "active_ir",
                        "stages",
                        "status",
                        "agent_running",
                        "agent_status",
                        "runtime_running",
                        "integrity_error",
                    )
                },
                sort_keys=True,
            )
            if self.signatures.get(task_id) != signature:
                self.signatures[task_id] = signature
                self.repository.update(task_id)
                self.events.publish(task_id, "state_updated", state=snapshot)
                if snapshot["active_ir"]:
                    self.events.publish(
                        task_id, "ir_updated", active_ir=snapshot["active_ir"]
                    )
                for stage, event in [
                    ("dsp_core", "core_generated"),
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
