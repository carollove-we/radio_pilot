
from .current_workflow import submit_current

"""Workflow behavior using trusted records and real backend integration boundaries."""

import asyncio
import copy
import os
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from gnu_radio_artifacts import read_object
from gnu_radio_artifacts.attempts import attempt_status
from gnu_radio_flowgraph_ir.current import CURRENT_POINTERS, task_binding, write_pointer
from gnu_radio_review.designs import DesignStore
from gnu_radio_review.planner_stage import persisted_result, stage_context
from gnu_radio_review.task_spec import TaskSpecStore
from gnu_radio_review.workflow_control import resume
from gnu_radio_web.activity import ActivityEvidence
from gnu_radio_web.artifacts import Artifacts
from gnu_radio_web.errors import WebError
from gnu_radio_web.runtime import Runtime

from . import test_dsp_experiment as fixtures
from .test_simulation import _installed_grc


class RequirementTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = TaskSpecStore()
        self.session = "ses-requirements"
        self.conversation = Path(self.tmp.name) / self.store.task_id_for_session(self.session)
        self.messages = [{"message_id": "original", "text": "Design at 48 kHz"}]
        self.store.record(self.conversation, self.session, self.messages, capture_only=True)
        self.designs = DesignStore(self.conversation)
        design = self.designs.create(
            "Receiver", [self.requirement("original", "Design at 48 kHz")],
            summary="Receiver at 48 kHz.",
        )
        self.state = self.designs.state(design["design_id"])
        self.spec = design["task_spec"]
        for name in CURRENT_POINTERS:
            (self.state / name).write_text("preserved")

    @staticmethod
    def requirement(source, text):
        return {"id": "goal", "text": text,
                "sources": [{"source_kind": "user_message", "source_ref": source}]}

    def capture(self, text):
        identity = f"message-{len(self.messages)}"
        self.messages.append({"message_id": identity, "text": text})
        self.store.record(self.conversation, self.session, self.messages, capture_only=True)
        self.assertEqual(self.spec, self.store.load(self.state))
        return identity

    def test_queries_controls_negation_do_not_change_requirements_or_approvals(self):
        for text in (
            "为什么失败？",
            "继续",
            "环境已经修好了，继续",
            "不要修改采样率，只解释失败原因",
            "是的，现在重试",
        ):
            self.capture(text)
        self.assertTrue(
            all((self.state / n).read_text() == "preserved" for n in CURRENT_POINTERS)
        )
        self.assertEqual(
            self.messages,
            [
                {k: v for k, v in m.items() if k != "attachments"}
                for m in self.store.conversation(self.state)["messages"]
            ],
        )

    def test_explicit_structured_change_cas_and_idempotence(self):
        source = self.capture("继续，但把采样率改成 96 kHz")
        requirements = [self.requirement(source, "Design at 96 kHz")]
        updated = self.designs.requirements(
            self.state.name,
            self.spec["task_spec_id"],
            requirements,
            summary="Receiver at 96 kHz.", expected_epoch=1,
        )
        self.assertEqual(requirements, updated["requirements"])
        self.assertEqual(2, task_binding(self.state)["epoch"])
        self.assertNotEqual(self.spec["task_spec_id"], updated["task_spec_id"])
        retained = {"dsp-experiment.json", "dsp-experiment-review.json", "dsp-analysis.json"}
        for name in CURRENT_POINTERS:
            self.assertEqual(name in retained, (self.state / name).exists())
        self.assertEqual(
            updated,
            self.designs.requirements(
                self.state.name, updated["task_spec_id"], requirements,
                summary=updated["summary"], expected_epoch=2,
            ),
        )
        self.assertFalse((self.state / "task-specs").exists())
        self.assertEqual("original", self.store.conversation(self.state)["messages"][0]["message_id"])
        with self.assertRaisesRegex(ValueError, "stale"):
            self.designs.requirements(
                self.state.name, self.spec["task_spec_id"], requirements,
                summary=updated["summary"], expected_epoch=1,
            )

    def test_forged_and_cross_task_sources_rejected(self):
        other = Path(self.tmp.name) / self.store.task_id_for_session("other")
        self.store.record(
            other, "other", [{"message_id": "other-message", "text": "96 kHz"}]
        )
        for source in ("forged", "other-message"):
            with self.assertRaisesRegex(ValueError, "unknown trusted requirement source"):
                self.designs.requirements(
                    self.state.name, self.spec["task_spec_id"],
                    [self.requirement(source, "Design at 96 kHz")],
                    summary="Receiver at 96 kHz.", expected_epoch=1,
                )
        self.assertEqual(self.spec, self.store.load(self.state))

    def test_design_answer_requires_explicit_reference(self):
        answer = {
            "message_id": "question",
            "call_id": "call",
            "questions": [{"question": "Center frequency?"}],
            "answers": [["433 MHz"]],
        }
        self.store.record(self.conversation, self.session, self.messages, [answer], capture_only=True)
        self.assertEqual(self.spec, self.store.load(self.state))
        spec = self.designs.requirements(
            self.state.name, self.spec["task_spec_id"], [
                *self.spec["requirements"],
                {"id": "center_frequency", "text": "Center at 433 MHz", "sources": [
                    {"source_kind": "clarification_answer", "source_ref": "question:call:0"},
                ]},
            ], summary="Receiver at the selected center frequency.", expected_epoch=1,
        )
        self.assertIn("433 MHz", self.store.request_text(spec))
        sources = self.store.requirement_sources(self.state, spec)
        self.assertEqual(["433 MHz"], sources[1]["original"]["answers"])


@unittest.skipUnless(_installed_grc(), "requires GNU Radio GRC")
class TwoReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.workflow, self.document = fixtures.DspExperimentTests()._workflow(
            Path(self.tmp.name)
        )
        self.state = self.workflow.state_dir
        self.submitted = submit_current(self.workflow, self.document)

    def approve(self):
        fixtures._review_after_read(
            self.workflow,
            fixtures._review(self.document, self.submitted["experiment_id"]),
        )

    def blockage(self, value):
        return self.workflow.report(
            {
                "schema_version": "dsp-analysis/v1",
                "flowgraph_ir_id": self.document["flowgraph_ir_id"],
                "experiment_id": self.submitted["experiment_id"],
                "experiment_review_id": self.workflow.experiment_review_artifact()[
                    "review_id"
                ],
                "dsp_compile_report_id": None,
                "simulation_report_id": None,
                "original_compile_report_id": None,
                "route": "blocked",
                "stage": "dsp_compile",
                "summary": "Missing dependency",
                "evidence": ["compiler diagnostic"],
                "self_check": [],
                "remaining_uncertainty": [],
                "blockage": {
                    "reason_code": "execution_environment",
                    "reason": "Missing dependency",
                    "conditions": [{"kind": "file", "value": str(value)}],
                },
            }
        )

    def test_combined_design_and_review_include_complete_original_graph(self):
        from gnu_radio_review.reader import load_reader

        reviewer = load_reader(
            self.state,
            "experiment",
            self.workflow.block_index,
            self.workflow.environment,
            stage="experiment_review",
        )
        self.assertEqual(3, len(reviewer.content["original_ir"]["nodes"]))
        self.assertEqual(2, len(reviewer.content["original_ir"]["connections"]))
        (self.state / "dsp-experiment.json").unlink()
        designer = load_reader(
            self.state,
            "experiment",
            self.workflow.block_index,
            self.workflow.environment,
            stage="experiment_design",
        )
        self.assertEqual(3, len(designer.content["original_ir"]["nodes"]))
        self.assertIsNone(designer.content.get("core"))

    def test_two_reviews_execute_release_and_attempt_activity_without_duplicates(self):
        with self.assertRaisesRegex(ValueError, "independent review"):
            self.workflow.generate()
        self.approve()
        self.assertFalse((self.state / "dsp-core-review.json").exists())
        result = self.workflow.execute()  # Actual local GNU Radio compiler and DSP.
        self.assertEqual("awaiting_analysis", result["route"])
        analysis = self.workflow.report(
            {
                "schema_version": "dsp-analysis/v1",
                "flowgraph_ir_id": self.document["flowgraph_ir_id"],
                "experiment_id": self.submitted["experiment_id"],
                "experiment_review_id": self.workflow.experiment_review_artifact()[
                    "review_id"
                ],
                "dsp_compile_report_id": result["compilation"]["report_id"]
                if "compilation" in result
                else self.workflow.compile_get()["report_id"],
                "simulation_report_id": self.workflow.run_get()["report_id"],
                "original_compile_report_id": result["delivery"]["compile_report_id"],
                "route": "release",
                "stage": "delivery",
                "summary": "Verified DSP",
                "evidence": ["actual execution"],
                "self_check": [],
                "remaining_uncertainty": ["No hardware run"],
            }
        )
        self.assertEqual("release", analysis["route"])
        evidence = ActivityEvidence(Artifacts(SimpleNamespace(runs=self.state.parent)))
        first = evidence.collect(self.state.name)
        ids = [k for k, t in first]
        self.assertIn("artifact:" + self.workflow.run_get()["report_id"], ids)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(
            first, ActivityEvidence(evidence.artifacts).collect(self.state.name)
        )

    def test_blocked_restore_checks_actual_condition_and_preserves_history(self):
        self.approve()
        dependency = Path(self.tmp.name) / "dependency"
        blocked = self.blockage(dependency)
        handoff = persisted_result(
            self.state,
            "experiment_execution",
            index=self.workflow.block_index,
            environment=self.workflow.environment,
        )
        self.assertEqual("recorded", handoff["status"])
        self.assertEqual("blocked", handoff["route"])
        self.assertEqual(blocked["analysis_id"], handoff["artifact_refs"]["analysis_id"])
        self.assertEqual(
            {
                "stage": "dsp_compile",
                "reason_code": "execution_environment",
                "reason": "Missing dependency",
            },
            handoff["blockage"],
        )
        self.assertIn("gnu-radio-dsp-experiment_analysis_get", handoff["instruction"])
        self.assertNotIn("evidence", handoff)
        options = dict(
            index=self.workflow.block_index, environment=self.workflow.environment,
            expected_epoch=task_binding(self.state)["epoch"],
        )
        with self.assertRaisesRegex(ValueError, "stale expected_epoch"):
            resume(
                self.state,
                blocked["analysis_id"],
                **{**options, "expected_epoch": options["expected_epoch"] - 1},
            )
        self.assertFalse((self.state / "workflow-recovery.json").exists())
        self.assertEqual(
            "blocked", resume(self.state, blocked["analysis_id"], **options)["status"]
        )
        with self.assertRaisesRegex(ValueError, "blocked"):
            self.workflow.generate()
        dependency.write_text("restored")
        recovered = resume(self.state, blocked["analysis_id"], **options)
        self.assertEqual("resumable", recovered["status"])
        self.assertEqual(options["expected_epoch"], recovered["versions"]["epoch"])
        self.assertEqual("experiment_execution", stage_context(self.state)["phase"])
        self.workflow.generate()
        self.assertTrue(Path(blocked["artifact_path"]).exists())
        dependency.unlink()
        with self.assertRaisesRegex(ValueError, "blocked"):
            self.workflow.generate()

    def test_experiment_tamper_cannot_reuse_experiment_review(self):
        self.approve()
        pointer = self.state / "dsp-experiment.json"
        experiment = read_object(pointer)
        experiment["document"]["simulation_flowgraph"]["nodes"][0]["role"] = "tampered"
        write_pointer(pointer, experiment)
        with self.assertRaisesRegex(ValueError, "changed|modified"):
            self.workflow.generate()


    def test_experiment_replacement_revokes_review_and_removes_prior_evidence(self):
        self.approve()
        old = self.workflow.experiment_directory(self.workflow.experiment())
        changed = copy.deepcopy(self.document)
        changed["simulation_plan"]["cases"][0]["predictions"][0]["derivation"] += " Revised method."
        submit_current(self.workflow, changed)
        self.assertFalse((self.state / "dsp-experiment-review.json").exists())
        self.assertFalse(old.exists())
        with self.assertRaises((ValueError, OSError)):
            self.workflow.generate()


    def test_changed_actual_compiler_returns_to_experiment_review(self):
        self.approve()
        dependency = Path(self.tmp.name) / "dependency"
        dependency.write_text("restored")
        blocked = self.blockage(dependency)
        compiler = Path(self.tmp.name) / "bin" / "grcc"
        compiler.parent.mkdir()
        compiler.write_text(
            Path(shutil.which("grcc")).read_text() + "\n# changed dependency\n"
        )
        compiler.chmod(0o755)
        original = copy.deepcopy(
            self.workflow.experiment()["document"]["simulation_plan"]["cases"][0]["predictions"]
        )
        with patch.dict(
            os.environ, {"PATH": str(compiler.parent) + os.pathsep + os.environ["PATH"]}
        ):
            result = resume(
                self.state,
                blocked["analysis_id"],
                expected_epoch=task_binding(self.state)["epoch"],
                index=self.workflow.block_index,
                environment=self.workflow.environment,
            )
        self.assertEqual("needs_review", result["status"])
        self.assertEqual("experiment_review", result["resume_phase"])
        self.assertEqual(
            original,
            self.workflow.experiment()["document"]["simulation_plan"]["cases"][0]["predictions"],
        )

    def test_dependency_change_requires_new_experiment_and_review(self):
        self.approve()
        self.workflow.generate()
        compiled = self.workflow.compile()
        base = (
            self.workflow.experiment_directory(self.workflow.experiment())
            / "compilation"
        )
        old_report = base / "attempts" / compiled["attempt_id"] / "report.json"
        compiler = Path(self.tmp.name) / "changed-bin" / "grcc"
        compiler.parent.mkdir()
        compiler.write_text(
            Path(shutil.which("grcc")).read_text() + "\n# repaired runtime\n"
        )
        compiler.chmod(0o755)
        with patch.dict(
            os.environ, {"PATH": str(compiler.parent) + os.pathsep + os.environ["PATH"]}
        ):
            with self.assertRaisesRegex(ValueError, "dependencies changed"):
                self.workflow.compile_get()
            context = self.workflow.context()
            self.assertIsNone(context["experiment"])
            self.assertEqual(self.submitted["experiment_id"], context["retained_experiment_id"])
            replacement = self.workflow.submit(self.document,
                expected_epoch=task_binding(self.state)["epoch"], expected_experiment_id=self.submitted["experiment_id"])
            self.assertNotEqual(self.submitted["experiment_id"], replacement["experiment_id"])
            self.assertNotIn("execution_source", self.workflow.experiment()["artifact"])
            with self.assertRaisesRegex(ValueError, "independent review"):
                self.workflow.generate()
            fixtures._review_after_read(self.workflow, fixtures._review(self.document, replacement["experiment_id"]))
        self.assertFalse((base / "report.json").exists())
        self.assertFalse(old_report.exists())

    def test_user_fact_recovery_is_reviewed_from_trusted_messages_before_execution(
        self,
    ):
        self.approve()
        blocked = self.workflow.report(
            {
                "schema_version": "dsp-analysis/v1",
                "route": "blocked",
                "stage": "dsp_compile",
                "summary": "Need user evidence",
                "evidence": ["missing external fact"],
                "self_check": [],
                "remaining_uncertainty": [],
                "blockage": {
                    "reason_code": "user_input",
                    "reason": "External fixture requirements unknown",
                    "conditions": [
                        {
                            "kind": "user_fact",
                            "value": "Confirm external fixture assumptions",
                        }
                    ],
                },
            }
        )
        store = TaskSpecStore()
        conversation = store.conversation(self.state)
        spec = store.load(self.state)
        from gnu_radio_review.designs import conversation_state
        store.record(
            conversation_state(self.state),
            spec["source_session_id"],
            [
                *conversation["messages"],
                {
                    "message_id": "user-recovery-fact",
                    "text": "The stated external fixture assumptions are correct.",
                },
            ],
        )
        result = resume(
            self.state,
            blocked["analysis_id"],
            ["user-recovery-fact"],
            expected_epoch=task_binding(self.state)["epoch"],
            index=self.workflow.block_index,
            environment=self.workflow.environment,
        )
        self.assertEqual("needs_review", result["status"])
        with self.assertRaisesRegex(ValueError, "blocked"):
            self.workflow.generate()
        context = self.workflow.evidence_reader("experiment").content
        self.assertEqual(
            "user-recovery-fact",
            context["recovery_evidence"]["trusted_user_messages"][0]["message_id"],
        )
        fixtures._review_after_read(
            self.workflow,
            fixtures._review(self.document, self.submitted["experiment_id"]),
        )
        self.workflow.generate()
        self.assertEqual(spec["task_spec_id"], store.load(self.state)["task_spec_id"])
        self.assertTrue(Path(blocked["artifact_path"]).exists())

    def test_startup_exception_is_a_persisted_failed_attempt(self):
        self.approve()
        self.workflow.generate()
        with patch.object(
            fixtures.GrcCompiler,
            "command",
            side_effect=FileNotFoundError("missing compiler"),
        ):
            report = self.workflow.compile()
        self.assertEqual("compile_failed", report["outcome"])
        self.assertEqual("startup_failed", report["failure_kind"])
        from gnu_radio_dsp_experiment.failures import current_failure
        self.assertEqual(["blocked"], current_failure(self.workflow.state_dir)["allowed_routes"])
        base = (
            self.workflow.experiment_directory(self.workflow.experiment())
            / "compilation"
        )
        self.assertEqual(
            report,
            read_object(base / "attempts" / report["attempt_id"] / "report.json"),
        )
        self.assertIn("missing compiler", report["diagnostic_excerpt"])
        marker = base / "attempts" / f"{report['attempt_id']}.lifecycle.json"
        value = read_object(marker)
        value.update(status="started", pid=999999999, attempt_id="attempt-" + "f" * 32)
        write_pointer(marker, value)
        self.assertEqual("interrupted", attempt_status(marker)["status"])


class RuntimeReservationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tasks = SimpleNamespace(
            runtime_running=set(),
            final_running=set(),
            project=lambda _: {"session_id": "root"},
            bridge=SimpleNamespace(busy=AsyncMock(return_value=False)),
            artifacts=SimpleNamespace(state=lambda _: Path(self.tmp.name)),
            workflow=lambda *a, **k: SimpleNamespace(approved=lambda: None),
            events=SimpleNamespace(publish=lambda *a, **k: None),
            repository=SimpleNamespace(run=lambda *a: None),
            refresh=AsyncMock(),
            snapshot=lambda _: {},
        )
        self.runtime = Runtime(self.tasks)
        self.request = SimpleNamespace(
            expected_epoch=None,
            base_ir_id="ir",
            experiment_id="experiment",
            review_id="review",
            action="simulate",
            retry=False,
        )

    async def test_simultaneous_starts_only_one_accepted_and_owner_releases(self):
        results = await asyncio.gather(
            self.runtime.start("task", self.request),
            self.runtime.start("task", self.request),
            return_exceptions=True,
        )
        jobs = [x for x in results if not isinstance(x, Exception)]
        self.assertEqual(1, len(jobs))
        self.assertTrue(any(isinstance(x, WebError) for x in results))
        self.runtime.release("task", "wrong-owner")
        self.assertIn("task", self.tasks.runtime_running)
        with patch.object(self.runtime, "execute", return_value={"outcome": "passed"}):
            await jobs[0]
        self.assertFalse(self.tasks.runtime_running)

    async def test_validation_and_cleanup_failures_release_reservation(self):
        self.tasks.workflow = lambda *a, **k: SimpleNamespace(
            approved=lambda: (_ for _ in ()).throw(ValueError("invalid"))
        )
        with self.assertRaises(ValueError):
            await self.runtime.start("task", self.request)
        self.assertFalse(self.tasks.runtime_running)
        self.tasks.workflow = lambda *a, **k: SimpleNamespace(approved=lambda: None)
        job = await self.runtime.start("task", self.request)
        self.tasks.refresh.side_effect = RuntimeError("cleanup")
        with patch.object(self.runtime, "execute", side_effect=ValueError("run")):
            with self.assertRaisesRegex(RuntimeError, "cleanup"):
                await job
        self.assertFalse(self.tasks.runtime_running)

    async def test_cancelled_background_keeps_reservation_until_thread_exits(self):
        started, finish = threading.Event(), threading.Event()

        def execute(*_):
            started.set()
            finish.wait(3)
            return {"outcome": "passed"}

        with patch.object(self.runtime, "execute", side_effect=execute):
            runner = asyncio.create_task(await self.runtime.start("task", self.request))
            await asyncio.to_thread(started.wait, 2)
            runner.cancel()
            await asyncio.sleep(0)
            self.assertIn("task", self.tasks.runtime_running)
            finish.set()
            with self.assertRaises(asyncio.CancelledError):
                await runner
        self.assertFalse(self.tasks.runtime_running)

    async def test_cancelled_log_wait_does_not_stop_the_graph(self):
        self.runtime._execution_logs = lambda _task, _mode, report: report
        finished = threading.Event()

        def execute():
            finished.wait(6)
            return {"outcome": "executed"}

        token = await self.runtime.reserve("task", final=True)
        run = self.runtime._start_graph(
            "task", token, "software", SimpleNamespace(stop=finished.set),
            execute,
            asyncio.create_task,
        )
        waiter = asyncio.create_task(self.runtime.wait_with_logs("task", run))
        try:
            await asyncio.sleep(0)
            waiter.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await waiter
            self.assertIn("task", self.tasks.runtime_running)
            self.assertFalse(run.job.done())
            self.assertFalse(finished.is_set())
        finally:
            finished.set()
            result = await self.runtime.wait_with_logs("task", run)
        self.assertEqual("executed", result["outcome"])
        self.assertFalse(self.tasks.runtime_running)


class AttemptCancellationTests(unittest.TestCase):
    def test_real_supervisor_marks_the_interrupted_attempt_as_cancelled(self):
        import subprocess
        import sys

        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            code = "from pathlib import Path; from gnu_radio_artifacts.attempts import new_attempt; import sys,time; new_attempt(Path(sys.argv[2])/'simulation'); print('ready',flush=True); time.sleep(30)"
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "gnu_radio_web.agent_process",
                    "--",
                    sys.executable,
                    "-c",
                    code,
                    "--state-dir",
                    str(state),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                self.assertEqual("ready", process.stdout.readline().strip())
                process.terminate()
                process.communicate(timeout=8)
                self.assertEqual(130, process.returncode)
                marker = next(state.glob("simulation/attempts/*.lifecycle.json"))
                self.assertEqual("cancelled", read_object(marker)["status"])
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()
